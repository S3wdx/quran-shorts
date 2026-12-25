"""One round of the robot: plan today when needed, hand the Stories to Zernio, then follow each one to its end.

A round can run any number of times a day. The saved record of each Story, plus a fixed id that Zernio also
stores, make sure a reminder is never posted twice on one day.
"""
import datetime as dt
import os
from pathlib import Path

from . import base as b, hijri as hj, planner, zernio

SOON = dt.timedelta(minutes=5)       # earliest time a late Story can be given
NEXT_ROUND = dt.timedelta(minutes=30)   # GitHub timers can be late, so unsent posts are stopped this early
OPEN = ("planned", "scheduled")


def links():
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    return f"https://github.com/{repo}/actions/workflows/adhkar-tools.yml" if repo else "the 'Adhkar tools' form"


def when(rec, field):
    return dt.datetime.fromisoformat(rec[field])


def plan_text(plan):
    out = [f"# {plan['weekday']} {plan['date']}", "", f"Hijri date: {plan['hijri']}  ",
           f"Prayer times for {plan['city']} ({plan['prayer_source']}): "
           + ", ".join(f"{k} {v}" for k, v in plan["prayer_times"].items()) + "  ", f"Planner: {plan['planner']}", "",
           "| Time | Story | Allowed | Reason | Text | Design |", "|---|---|---|---|---|---|"]
    for s in plan["stories"]:
        lo, hi = (dt.datetime.fromisoformat(t) for t in s["limits"])
        out.append(f"| {s['time']} | {s['id']} | {lo:%H:%M}–{hi:%H:%M} | {s['reason'].replace('|', '/')} "
                   f"({s['chosen_by']}) | {s['entry']} | {s['scene']}, {s['colours']} |")
    out += [""] + [f"- Not posted: {s['id']}: {s['text']}" for s in plan["skipped"]]
    return "\n".join(out).rstrip() + "\n"


def save_plan(plan):
    b.write_json(b.PLANS / f"{plan['date']}.json", plan)
    (b.PLANS / f"{plan['date']}.md").write_text(plan_text(plan), encoding="utf-8")


# ---------- planning ----------
def plan_day(now, cfg, ledger, items, brain):
    """Make today's plan, or add Stories that became possible later (a confirmed date, a new approval)."""
    day = now.date()
    path = b.PLANS / f"{day}.json"
    old = b.read_json(path, None)
    done = {s["id"]: s for s in old["stories"]} if old else {}
    gone = {s["id"] for s in old["skipped"] if s["why"] == "too_late"} if old else set()
    if old:
        _, today, skipped = planner.todays_items(day, cfg)
        fresh = [i for i in today if i["id"] not in done and i["id"] not in gone
                 and planner.pick_text(i, items, ledger, day)]
        if not fresh and {s["id"] for s in skipped} <= {s["id"] for s in old["skipped"]}:
            return old
    plan = planner.make_plan(day, cfg, ledger, items, None if old else brain, keep=done, now=now + SOON)
    if old:
        plan["planner"] = old["planner"]
        plan["skipped"] += [s for s in old["skipped"] if s["why"] == "too_late"
                            and s["id"] not in {x["id"] for x in plan["skipped"]}]
    save_plan(plan)
    for s in plan["stories"]:
        key = f"{day}-{s['id']}"
        ledger["posts"].setdefault(key, {
            "status": "planned", "at": s["at"], "end": s["limits"][1], "entry": s["entry"], "scene": s["scene"],
            "design": f"{s['scene']}-{s['colours']}", "tries": 0, "retries": 0})
    return plan


def ask_and_warn(now, cfg, ledger, plan, send=True):
    day = now.date()
    for s in plan["skipped"]:
        if s["why"] == "nothing_approved":
            b.tell(ledger, f"approve-{s['id']}-{day}", f"🔔 Adhkar: '{s['id']}' was skipped today because no approved "
                   f"text exists for it.\nApprove texts here: {links()}", day, send)
    ask = {s["text"] for s in plan["skipped"] if s["why"] == "date_not_confirmed"}
    if now.hour >= 20:     # the evening the new month may be announced
        for i in planner.todays_items(day + dt.timedelta(days=1), cfg)[2]:
            if i["why"] == "date_not_confirmed":
                ask.add(i["text"])
    if ask:
        t = hj.hijri(day)
        b.tell(ledger, f"hijri-{day}", "🌙 Adhkar: an Islamic occasion is near, but " + "; ".join(sorted(ask)) +
               f".\nToday is {hj.text(t)}.\nWhen the UAE announces the first day of the month, enter it here and "
               f"the occasion will be posted: {links()}", day, send)


# ---------- sending ----------
def send(key, rec, story, now, cfg, ledger, items, page, account_id):
    from . import render
    ext = f"adhkar-{key}"
    post = zernio.find(ext, account_id)
    if post is None:
        entry = next((e for e in items if e["id"] == rec["entry"]), None)
        if entry is None or not b.approved(entry):
            raise zernio.Refused("its text is no longer approved")
        looks = planner.LOOKS[planner.look_of(story["id"], cfg)]
        folder = b.c.WORK / "adhkar"
        try:
            path = render.make_safely(page(), story, entry, cfg, folder, looks)
        except Exception as e:
            if entry["kind"] != "clip":
                raise
            print("recitation clip failed, using a picture:", e)
            entry = planner.pick_text({"id": story["id"]}, items, ledger, now.date())
            if entry is None:
                raise
            rec["entry"] = entry["id"]
            path = render.make_safely(page(), story, entry, cfg, folder, looks)
        rec["scene"], rec["design"] = story["scene"], f"{story['scene']}-{story['colours']}"
        rec["tries"] += 1
        url = zernio.upload(path, f"{ext}-file-{now:%H%M%S}")
        at = max(when(rec, "at"), dt.datetime.now(now.tzinfo).replace(microsecond=0) + dt.timedelta(minutes=2))
        if at > when(rec, "end") - dt.timedelta(minutes=2):
            raise zernio.Refused("its time limit ended before it was ready")
        rec["at"] = at.isoformat()
        data = zernio.body(ext, account_id, url, Path(path).suffix, at, cfg["place"]["timezone"])
        try:
            post = zernio.create(data, f"{ext}-{rec['tries']}-{now:%H%M}")
        except zernio.Refused:
            raise
        except Exception:      # the answer was lost, or an earlier round got there first: look before trying again
            post = zernio.find(ext, account_id)
            if post is None:
                raise
    rec["post_id"], rec["status"] = post["id"], "scheduled"
    print(f"{key}: handed to Zernio for {rec['at']}")


def finish(key, rec, status, ledger, now, why="", notify=True):
    rec["status"], rec["why"], rec["closed"] = status, why, now.isoformat(timespec="seconds")
    print(f"{key}: {status} {why}")
    if notify and status != "published":
        b.tell(ledger, f"end-{key}", f"⚠️ Adhkar Story '{key}' was not posted: {why}", now.date())


def follow(key, rec, ledger, now, cfg, wanted):
    """Check one scheduled Story."""
    end, at = when(rec, "end"), when(rec, "at")
    post = zernio.read(rec["post_id"])
    if post is None:
        return finish(key, rec, "cancelled", ledger, now, "it was removed in Zernio", notify=False)
    leg = zernio.leg(post)
    status = leg.get("status")
    if status == "published":
        rec["url"] = leg.get("platformPostUrl") or ""
        return finish(key, rec, "published", ledger, now)
    if not wanted:
        if zernio.delete(rec["post_id"]):
            return finish(key, rec, "cancelled", ledger, now, "the date, the text or the settings changed", notify=False)
        return None
    late = now >= end or (now >= at + dt.timedelta(minutes=10) and now + NEXT_ROUND >= end
                          and status not in ("processing", "uploading"))
    if status == "failed" and not late:
        why = zernio.error_text(leg)
        if "already" in why.lower():       # it may be live: a retry could post it twice
            return finish(key, rec, "failed", ledger, now, f"{why} (please check Instagram)")
        if rec["retries"] < cfg["max_retries"]:
            rec["retries"] += 1
            zernio.retry(rec["post_id"], f"adhkar-{key}-retry-{rec['retries']}")
            print(f"{key}: retry {rec['retries']} after: {why}")
            return None
        return finish(key, rec, "failed", ledger, now, why)
    if late:
        why = zernio.error_text(leg) if leg.get("error") else "Instagram did not accept it in time"
        if zernio.delete(rec["post_id"]):      # also stops Zernio's own later attempts
            return finish(key, rec, "failed", ledger, now, f"{why}. Its time limit is over, so it was stopped")
    return None


# ---------- on and off ----------
OFF = "the robot was switched off"


def cancel_waiting():
    """Stop every Story still waiting in Zernio. → how many could not be stopped (the next round tries again)."""
    left = 0
    for key, rec in b.load_ledger()["posts"].items():
        if rec["status"] == "scheduled":
            try:
                zernio.delete(rec["post_id"])
            except Exception as e:
                left += 1
                print(f"{key}: could not be stopped yet: {e}")
    return left


def close_down(now):
    """A round while switched off: stop what is still open and write it down."""
    ledger = b.load_ledger()
    for key, rec in ledger["posts"].items():
        try:
            if rec["status"] == "planned":
                finish(key, rec, "cancelled", ledger, now, OFF, notify=False)
            elif rec["status"] == "scheduled":
                if zernio.delete(rec["post_id"]):
                    finish(key, rec, "cancelled", ledger, now, OFF, notify=False)
                else:
                    follow(key, rec, ledger, now, b.config(), True)
        except Exception as e:
            print(f"{key}: could not be stopped yet: {e}")
    b.save_ledger(ledger)


def reopen(ledger, now):
    """Switched on again on the same day: what was stopped and still has time is planned again."""
    for key, rec in ledger["posts"].items():
        if rec["status"] == "cancelled" and rec.get("why") == OFF and key[:10] == now.date().isoformat() \
                and now + SOON < when(rec, "end"):
            rec.update(status="planned", why="", retries=0)
            rec.pop("post_id", None)


# ---------- one round ----------
def tick(now=None, brain=None):
    from . import render
    cfg = b.config()
    if not cfg["live"]:
        print("The adhkar Stories are switched off (\"live\": false in data/adhkar_config.json).")
        if any(p["status"] in OPEN for p in b.load_ledger()["posts"].values()):
            close_down(now or dt.datetime.now(b.tz(cfg)).replace(microsecond=0))
        return
    now = now or dt.datetime.now(b.tz(cfg)).replace(microsecond=0)
    ledger, items = b.load_ledger(), b.entries()
    reopen(ledger, now)
    studio, opened = None, []

    def page():
        nonlocal studio
        if studio is None:
            studio = render.studio()
            opened.append(studio.__enter__())
        return opened[0]

    try:
        plan = plan_day(now, cfg, ledger, items, brain)
        b.save_ledger(ledger)
        ask_and_warn(now, cfg, ledger, plan)
        active = {i["id"] for i in planner.todays_items(now.date(), cfg)[1]}
        stories = {f"{plan['date']}-{s['id']}": s for s in plan["stories"]}
        account_id = None
        for key, rec in sorted(ledger["posts"].items(), key=lambda k: k[1]["at"]):
            if rec["status"] not in OPEN:
                continue
            entry = next((e for e in items if e["id"] == rec["entry"]), None)
            wanted = key not in stories or (key[11:] in active and entry is not None and b.approved(entry))
            try:
                if rec["status"] == "scheduled":
                    follow(key, rec, ledger, now, cfg, wanted)
                elif key not in stories or now + SOON >= when(rec, "end"):
                    finish(key, rec, "missed", ledger, now, rec.get("why") or "its time limit ended")
                elif not wanted:
                    finish(key, rec, "cancelled", ledger, now, "the date, the text or the settings changed", False)
                else:
                    account_id = account_id or zernio.account()
                    send(key, rec, stories[key], now, cfg, ledger, items, page, account_id)
            except zernio.Refused as e:
                rec["why"] = str(e)
                print(f"{key}: {e}")
                b.tell(ledger, f"refused-{key}", f"⚠️ Adhkar Story '{key}' has a problem: {e}", now.date())
            except Exception as e:     # a temporary problem: the next round tries again until the time limit
                rec["why"] = f"{type(e).__name__}: {str(e)[:200]}"
                print(f"{key}: problem, will try again: {rec['why']}")
            b.save_ledger(ledger)
    finally:
        if studio is not None:
            studio.__exit__(None, None, None)
        b.save_ledger(ledger)
