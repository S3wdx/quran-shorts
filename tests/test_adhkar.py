"""Checks for the adhkar Stories. Nothing here uses the internet, Zernio, Telegram or the AI.

Run:  python -m unittest discover tests
"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bot"))
from adhkar import base as b, daily, hijri as hj, planner, prayer, render, zernio  # noqa: E402

CFG = {**b.config(), "live": True}
TEXTS = [dict(e, approved=b.fingerprint(e)) for e in b.entries()]
D = dt.date
OFF = {hj.key(y, m): hj.start_of(y, m, {}) for y in (1448, 1449) for m in range(1, 13)}
MIN = dt.timedelta(minutes=1)


def empty():
    return {"posts": {}, "told": {}}


def plan(day, brain=None, ledger=None, texts=TEXTS, off=OFF, **kw):
    return planner.make_plan(day, CFG, ledger or empty(), texts, brain, online=False, off=off, **kw)


class FakeBrain:
    def __init__(self, answer):
        self.answer = answer

    def chat(self, messages, tools=None, max_tokens=0):
        if isinstance(self.answer, Exception):
            raise self.answer
        rows = [{"id": k, "time": v, "reason": "season"} for k, v in self.answer.items()]
        return {"tool_calls": [{"function": {"name": "plan", "arguments": json.dumps({"stories": rows})}}]}


class Planning(unittest.TestCase):
    def test_every_day_of_two_years_keeps_the_rules(self):
        led, day = empty(), D(2026, 12, 25)
        gaps = 0
        for _ in range(730):
            p = plan(day, ledger=led)
            ids = [s["id"] for s in p["stories"]]
            self.assertEqual(len(ids), len(set(ids)))
            self.assertLessEqual({"morning", "evening", "sleep"}, set(ids))
            at = [dt.datetime.fromisoformat(s["at"]) for s in p["stories"]]
            gaps += sum(y - x < 60 * MIN for x, y in zip(at, at[1:]))
            for s, t in zip(p["stories"], at):
                lo, hi = (dt.datetime.fromisoformat(x) for x in s["limits"])
                self.assertTrue(lo <= t <= hi - planner.EDGE, (day, s))
                old = led["posts"].get(f"{day - dt.timedelta(days=1)}-{s['id']}")
                if old and s["id"] in CFG["daily"]:
                    self.assertNotEqual(old["scene"], s["scene"], "same scene two days running")
                    self.assertNotEqual(old["entry"], s["entry"], "same text two days running")
                led["posts"][f"{day}-{s['id']}"] = {"entry": s["entry"], "scene": s["scene"],
                                                    "design": f"{s['scene']}-{s['colours']}"}
            scenes = [s["scene"] for s in p["stories"] if s["id"] in CFG["daily"]]
            self.assertEqual(len(scenes), len(set(scenes)))
            day += dt.timedelta(days=1)
        self.assertEqual(gaps, 0)

    def test_ai_times_are_checked(self):
        day = D(2027, 6, 21)
        p = plan(day, FakeBrain({"morning": "04:50", "evening": "19:14", "sleep": "03:00", "made_up": "10:00"}))
        s = {x["id"]: x for x in p["stories"]}
        self.assertEqual((s["morning"]["time"], s["morning"]["chosen_by"]), ("04:50", "AI"))
        self.assertEqual((s["evening"]["time"], s["evening"]["chosen_by"]), ("16:14", "default"))
        self.assertEqual((s["sleep"]["time"], s["sleep"]["chosen_by"]), ("22:12", "default"))
        self.assertNotIn("made_up", s)
        for bad in (RuntimeError("down"), {"morning": "soon"}, {"morning": "25:99"}, {}):
            s = {x["id"]: x["time"] for x in plan(day, FakeBrain(bad))["stories"]}
            self.assertEqual(s, {"morning": "04:29", "evening": "16:14", "sleep": "22:12"})

    def test_ai_answers_in_other_shapes(self):
        rows = [{"id": "morning", "time": "04:50", "reason": "x"}]
        for msg in ({"content": "Here: " + json.dumps({"stories": rows})},
                    {"tool_calls": [{"function": {"name": "plan", "arguments": {"stories": json.dumps(rows)}}}]}):
            self.assertEqual(planner.read_answer(msg), {"morning": ("04:50", "x")})
        for msg in ({}, {"content": None}, {"content": "{broken"}, {"content": "{}"}, {"tool_calls": [{}]},
                    {"content": '{"stories": ["a"]}'}):
            self.assertEqual(planner.read_answer(msg), {})

    def test_an_hour_between_stories_after_ai_moves(self):
        p = plan(D(2026, 12, 25), FakeBrain({"morning": "06:50", "friday_kahf": "07:00", "friday_salawat": "07:10"}))
        at = [dt.datetime.fromisoformat(s["at"]) for s in p["stories"]]
        self.assertTrue(all(y - x >= 60 * MIN for x, y in zip(at, at[1:])), [s["time"] for s in p["stories"]])

    def test_only_approved_texts(self):
        p = plan(D(2026, 12, 25), texts=[dict(e, approved="") for e in TEXTS])
        self.assertEqual(p["stories"], [])
        self.assertEqual({s["why"] for s in p["skipped"]}, {"nothing_approved"})
        edited = dict(TEXTS[0], text=TEXTS[0]["text"][:-1])
        self.assertFalse(b.approved(edited), "an edited text must lose its approval")

    def test_late_start_moves_or_skips(self):
        now = dt.datetime(2027, 6, 21, 17, 0, tzinfo=b.tz(CFG))
        p = plan(D(2027, 6, 21), now=now)
        self.assertEqual({s["id"]: s["time"] for s in p["stories"]}, {"evening": "17:00", "sleep": "22:12"})
        self.assertEqual([s["why"] for s in p["skipped"] if s["id"] == "morning"], ["too_late"])


class Dates(unittest.TestCase):
    def ids(self, day, off=OFF):
        return {i["id"] for i in planner.todays_items(day, CFG, off)[1]} - set(CFG["daily"])

    def test_occasions(self):
        self.assertIn("ramadan_start", self.ids(OFF["1448-09"]))
        self.assertIn("eid_fitr", self.ids(OFF["1448-10"]))
        self.assertEqual(self.ids(OFF["1448-12"] + 7 * dt.timedelta(days=1)) - {"friday_kahf", "friday_salawat"}, {"arafah_eve"})
        self.assertIn("arafah", self.ids(OFF["1448-12"] + 8 * dt.timedelta(days=1)))
        self.assertIn("eid_adha", self.ids(OFF["1448-12"] + 9 * dt.timedelta(days=1)))
        self.assertIn("ashura", self.ids(OFF["1449-01"] + 8 * dt.timedelta(days=1)))
        self.assertIn("white_days", self.ids(OFF["1448-07"] + 11 * dt.timedelta(days=1)))
        self.assertEqual(self.ids(D(2026, 12, 25)), {"friday_kahf", "friday_salawat"})

    def test_big_occasions_need_a_confirmed_date(self):
        _, items, notes = planner.todays_items(OFF["1448-09"], CFG, {})
        self.assertNotIn("ramadan_start", {i["id"] for i in items})
        self.assertIn(("ramadan_start", "date_not_confirmed"), {(n["id"], n["why"]) for n in notes})

    def test_no_fasting_reminder_before_forbidden_days(self):
        day = D(2026, 12, 25)
        for _ in range(720):
            for off in (OFF, {}):
                if self.ids(day, off) & {"fast_monday", "fast_thursday", "white_days"}:
                    h = hj.hijri(day + dt.timedelta(days=1), off)
                    self.assertFalse(h["m"] == 9 or (h["m"], h["d"]) == (10, 1) or (h["m"] == 12 and 10 <= h["d"] <= 13), (day, h))
            day += dt.timedelta(days=1)

    def test_official_date_wins(self):
        late = {"1448-09": OFF["1448-09"] + dt.timedelta(days=1)}
        self.assertEqual(hj.hijri(OFF["1448-09"], late)["m"], 8)
        self.assertEqual(hj.hijri(OFF["1448-09"], late)["d"], 30)
        early = {"1448-09": OFF["1448-09"] - dt.timedelta(days=1)}
        h = hj.hijri(OFF["1448-09"], early)
        self.assertEqual((h["m"], h["d"], h["confirmed"]), (9, 2, True))


class PrayerTimes(unittest.TestCase):
    def test_official_table_covers_every_day_and_is_used_first(self):
        table = b.c.load_json("prayer_times_dubai.json")["times"]
        day = D(2026, 12, 25)
        while day <= D(2027, 12, 31):
            self.assertIn(day.isoformat(), table)
            self.assertEqual(prayer.times_for(day, CFG, online=False)[1], "official UAE table", day)
            for n, t in prayer.adjusted(prayer.local_times(day, CFG), CFG, "local").items():
                self.assertLessEqual(abs(t - prayer.official_times(day, CFG)[n]), 1 * MIN, (day, n))
            day += dt.timedelta(days=1)

    def test_falls_back_when_the_source_is_down_or_wrong(self):
        day = D(2028, 6, 21)           # after the official table ends
        local = prayer.local_times(day, CFG)
        with mock.patch.object(prayer, "aladhan_times", side_effect=OSError("down")):
            t, src = prayer.times_for(day, CFG)
        self.assertEqual((t["fajr"], src), (local["fajr"], "local calculation"))
        wrong = {n: x + 60 * MIN for n, x in local.items()}
        with mock.patch.object(prayer, "aladhan_times", return_value=wrong):
            self.assertEqual(prayer.times_for(day, CFG)[0]["fajr"], local["fajr"])
        with mock.patch.object(prayer, "aladhan_times", return_value=local):
            self.assertEqual(prayer.times_for(day, CFG)[1], "AlAdhan")


class FakeZernio:
    """Remembers posts the way Zernio does, and can be told to fail."""

    def __init__(self):
        self.posts, self.created, self.deleted, self.retried, self.lose_answer, self.down = {}, [], [], [], False, False

    def request(self, method, url, headers=None, params=None, json=None, timeout=None):
        path = url.replace(b.c.ZERNIO, "")
        if self.down:
            raise b.c.requests.ConnectionError("down")
        if path == "/accounts":
            return self.answer(200, {"data": [{"id": "acc", "platform": "instagram", "username": "test"}]})
        if method == "GET" and path == "/posts":
            return self.answer(200, {"data": [p for p in self.posts.values() if p["externalId"] == params["externalId"]],
                                     "pagination": {"hasMore": False}})
        if method == "POST" and path == "/posts":
            assert headers["Idempotency-Key"]
            id = f"p{len(self.posts)}"
            self.created.append(json)
            self.posts[id] = {"id": id, "externalId": json["externalId"],
                              "platforms": [{"platform": "instagram", "status": "pending"}]}
            if self.lose_answer:
                self.lose_answer = False
                raise b.c.requests.ConnectionError("answer lost")
            return self.answer(201, self.posts[id])
        id = path.split("/")[2]
        if path.endswith("/retries"):
            self.retried.append(id)
            self.posts[id]["platforms"][0] = {"platform": "instagram", "status": "pending"}
            return self.answer(202, {})
        if id not in self.posts:
            return self.answer(404, {})
        if method == "DELETE":
            self.deleted.append(self.posts.pop(id)["externalId"])
            return self.answer(200, {"deleted": True})
        return self.answer(200, self.posts[id])

    @staticmethod
    def answer(code, body):
        r = mock.Mock(status_code=code, text=str(body))
        r.json.return_value = body
        return r

    def set(self, name, **leg):
        for p in self.posts.values():
            if p["externalId"].endswith(name):
                p["platforms"][0].update(leg)


class Rounds(unittest.TestCase):
    def setUp(self):
        self.z, self.told, tmp = FakeZernio(), [], tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.texts = [dict(e) for e in TEXTS]
        self.config = json.loads(json.dumps(CFG))
        studio = mock.MagicMock()
        for target, name, value in [
                (b, "config", lambda: self.config), (b, "entries", lambda: self.texts), (b, "LEDGER", root / "ledger.json"),
                (b, "PLANS", root / "plans"), (b.c.requests, "request", self.z.request), (b.c, "tg_safe", self.told.append),
                (zernio, "upload", lambda path, key: "https://media/" + key), (render, "studio", studio),
                (render, "make_safely", lambda page, s, e, *a: Path(f"{s['id']}.png")),
                (prayer, "aladhan_times", mock.Mock(side_effect=OSError("offline")))]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict("os.environ", {"ZERNIO_API_KEY": "x", "ADHKAR_IG_USERNAME": ""})
        p.start()
        self.addCleanup(p.stop)

    def tick(self, hhmm, day="2027-06-21"):
        now = dt.datetime.fromisoformat(f"{day}T{hhmm}:00+04:00").astimezone(b.tz(CFG))
        with mock.patch.object(daily, "dt", mock.Mock(wraps=dt)) as fake:
            fake.datetime = mock.Mock(wraps=dt.datetime)
            fake.datetime.now = lambda tz=None: now
            daily.tick()
        return b.load_ledger()["posts"]

    def names(self):
        return sorted(p["externalId"][18:] for p in self.z.created)

    def test_switched_off_does_nothing(self):
        self.config["live"] = False
        self.tick("00:10")
        self.assertEqual((self.z.created, b.PLANS.exists()), ([], False))

    def test_switching_off_cancels_what_is_waiting_and_on_brings_it_back(self):
        self.tick("00:10")
        self.z.set("morning", status="published")
        self.tick("04:40")
        self.config["live"] = False
        self.assertEqual(daily.cancel_waiting(), 0)          # the OFF button
        self.assertEqual(len(self.z.deleted), 2)
        posts = self.tick("05:00")                           # the next round writes it down
        self.assertEqual({k[11:]: p["status"] for k, p in posts.items()},
                         {"morning": "published", "evening": "cancelled", "sleep": "cancelled"})
        self.tick("06:00")
        self.assertEqual((len(self.z.posts), self.told), (1, []))
        self.config["live"] = True
        posts = self.tick("17:00")                           # on again: evening and sleep still have time
        self.assertEqual({k[11:]: p["status"] for k, p in posts.items()},
                         {"morning": "published", "evening": "scheduled", "sleep": "scheduled"})
        self.assertEqual(self.names().count("morning"), 1)

    def test_switching_off_while_zernio_is_down(self):
        self.tick("00:10")
        self.config["live"], self.z.down = False, True
        self.assertEqual(daily.cancel_waiting(), 3)
        self.tick("00:25")
        self.z.down = False
        self.tick("00:40")
        self.assertEqual(len(self.z.posts), 0)

    def test_never_twice_even_after_a_restart(self):
        self.tick("00:10")
        self.tick("00:25")
        b.LEDGER.unlink()          # the saved record is lost
        self.tick("00:40")
        for f in b.PLANS.iterdir():
            f.unlink()             # and the plan too
        b.LEDGER.unlink()
        self.tick("00:55")
        self.assertEqual(self.names(), ["evening", "morning", "sleep"])

    def test_story_request_is_what_the_docs_ask_for(self):
        self.tick("00:10")
        one = next(p for p in self.z.created if p["externalId"].endswith("morning"))
        self.assertEqual(one["platforms"], [{"platform": "instagram", "accountId": "acc", "platformOptions": {"contentType": "story"}}])
        self.assertEqual(one["scheduledFor"], "2027-06-21T04:29:00+04:00")
        self.assertEqual((one["mediaItems"][0]["type"], one["timezone"]), ("image", "Asia/Dubai"))

    def test_lost_answer_does_not_double(self):
        self.z.lose_answer = True
        self.tick("00:10")
        self.tick("00:25")
        self.assertEqual(self.names(), ["evening", "morning", "sleep"])

    def test_zernio_down_then_back(self):
        self.z.down = True
        self.tick("00:10")
        self.assertEqual(self.names(), [])
        self.z.down = False
        self.tick("04:35")
        self.assertEqual(self.names(), ["evening", "morning", "sleep"])

    def test_nothing_after_the_time_limit(self):
        self.z.down = True
        self.tick("00:10")
        self.z.down = False
        posts = self.tick("05:30")
        self.assertEqual(self.names(), ["evening", "sleep"])
        self.assertEqual(posts["2027-06-21-morning"]["status"], "missed")
        self.assertEqual(sum("morning" in t for t in self.told), 1)

    def test_failed_story_is_retried_then_reported_once(self):
        self.tick("00:10")
        for t in ("04:31", "04:40", "04:50"):
            self.z.set("morning", status="failed", error={"message": "temporary"})
            posts = self.tick(t)
        self.assertEqual(len(self.z.retried), 2)
        self.assertEqual(posts["2027-06-21-morning"]["status"], "failed")
        self.tick("05:00")
        self.assertEqual(sum("morning" in t for t in self.told), 1)

    def test_maybe_live_is_not_retried(self):
        self.tick("00:10")
        self.z.set("morning", status="failed", error={"message": "The post may already be live"})
        self.tick("04:40")
        self.assertEqual(self.z.retried, [])

    def test_late_story_is_stopped(self):
        self.tick("00:10")
        posts = self.tick("05:00")      # still waiting; sunrise is 05:26
        self.assertEqual(self.z.deleted, ["adhkar-2027-06-21-morning"])
        self.assertEqual(posts["2027-06-21-morning"]["status"], "failed")

    def test_published_is_recorded(self):
        self.tick("00:10")
        self.z.set("morning", status="published", platformPostUrl="https://instagram/x")
        posts = self.tick("04:40")
        self.assertEqual((posts["2027-06-21-morning"]["status"], posts["2027-06-21-morning"]["url"]), ("published", "https://instagram/x"))
        self.assertEqual(self.told, [])

    def test_sleep_story_is_followed_after_midnight(self):
        self.tick("00:10")
        self.z.set("sleep", status="published")
        self.assertEqual(self.tick("00:10", "2027-06-22")["2027-06-21-sleep"]["status"], "published")

    def test_confirming_a_date_adds_the_occasion(self):
        day = OFF["1448-10"].isoformat()
        self.tick("00:10", day)
        self.assertNotIn("eid_fitr", self.names())
        self.assertEqual(sum("not confirmed" in t for t in self.told), 1)
        with mock.patch.object(hj, "official", lambda: OFF):
            self.tick("00:25", day)
            self.tick("00:40", day)
        self.assertEqual(self.names().count("eid_fitr"), 1)

    def test_correcting_a_date_stops_the_occasion(self):
        day = OFF["1448-10"].isoformat()
        with mock.patch.object(hj, "official", lambda: OFF):
            self.tick("00:10", day)
        moved = {**OFF, "1448-10": OFF["1448-10"] + dt.timedelta(days=1)}
        with mock.patch.object(hj, "official", lambda: moved):
            self.tick("00:25", day)
        self.assertIn(f"adhkar-{day}-eid_fitr", self.z.deleted)

    def test_taking_back_an_approval_stops_the_story(self):
        posts = self.tick("00:10")
        used = posts["2027-06-21-evening"]["entry"]
        next(e for e in self.texts if e["id"] == used)["approved"] = ""
        self.tick("00:25")
        self.assertIn("adhkar-2027-06-21-evening", self.z.deleted)


class Files(unittest.TestCase):
    def test_every_story_has_a_text_and_every_text_a_source(self):
        ids = {e["id"] for e in b.entries()}
        self.assertEqual(len(ids), len(b.entries()))
        tags = {t for e in b.entries() for t in e["for"]}
        for id in [*CFG["daily"], *[o["id"] for o in b.c.load_json("occasions.json")]]:
            if id != "arafah":      # no agreed text yet: the robot skips it and says so
                self.assertIn(id, tags)
            planner.look_of(id, CFG)
        for e in b.entries():
            self.assertTrue(e["source"] and e["ref"] and (e.get("text") or e.get("verses")), e["id"])


if __name__ == "__main__":
    unittest.main()
