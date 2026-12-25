"""Adhkar Stories. Run from the bot folder:  python -m adhkar <command>

  tick                              one round: plan today, hand Stories to Zernio, check them (posts only when live)
  dry-run --date 2027-06-21         plan a day and draw its Stories; posts nothing
  compare --from .. --to ..         prayer times: official table, AlAdhan, local calculation
  approve all | id id ...           mark texts as approved        (unapprove: the opposite)
  confirm-hijri 1448-09 2027-02-08  record the official first day of a Hijri month
  switch on | off                   start or stop the robot; off also cancels Stories already waiting in Zernio
  test-post <text id> --yes         post ONE real Story now
"""
import argparse
import datetime as dt
import os
import re
import sys

from . import base as b, hijri as hj, planner, prayer


def brain(cfg):
    if not cfg["ai_planner"]:
        return None
    try:
        import director
        return director.Brain()
    except (Exception, SystemExit) as e:
        print("AI planner not available:", e)
        return None


def dry_run(a):
    from . import daily, render
    cfg, day = b.config(), dt.date.fromisoformat(a.date)
    items = b.entries()
    if a.all_texts:      # only for looking: nothing is saved as approved
        items = [dict(e, approved=b.fingerprint(e)) for e in items]
    off = hj.official()
    if a.assume_calendar:
        off = {**off, **{hj.key(y, m): hj.start_of(y, m, off) for y in range(1447, 1452) for m in range(1, 13)}}
    plan = planner.make_plan(day, cfg, b.load_ledger(), items, brain(cfg) if a.ai else None, online=not a.offline, off=off)
    text = daily.plan_text(plan)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text + "\n")
    if a.no_pictures:
        return
    folder = b.c.WORK / "adhkar-dry-run" / a.date
    with render.studio() as page:
        for s in plan["stories"]:
            entry = next(e for e in items if e["id"] == s["entry"])
            path = render.make_safely(page, s, entry, cfg, folder, planner.LOOKS[planner.look_of(s["id"], cfg)])
            print("made", path)


def compare(a):
    cfg, day, end = b.config(), dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    print("Official UAE table / AlAdhan / local calculation (the last two with our corrections)")
    print("date       | " + " | ".join(f"{n:^21}" for n in b.PRAYERS))
    while day <= end:
        rows = [prayer.official_times(day, cfg), prayer.adjusted(prayer.aladhan_times(day, cfg), cfg, "aladhan"),
                prayer.adjusted(prayer.local_times(day, cfg), cfg, "local")]
        print(day, "| " + " | ".join(" / ".join(f"{r[n]:%H:%M}" if r else "  -  " for r in rows) for n in b.PRAYERS))
        day += dt.timedelta(days=a.step)


def approve(a, value=True):
    items, ids = b.entries(), set(a.ids)
    unknown = ids - {e["id"] for e in items} - {"all"}
    if unknown:
        raise SystemExit("No text with this id: " + ", ".join(sorted(unknown)))
    for e in items:
        if "all" in ids or e["id"] in ids:
            e["approved"] = b.fingerprint(e) if value else ""
            print("approved" if value else "not approved", e["id"])
    b.save_entries(items)


def confirm_hijri(a):
    try:
        y, m = (int(x) for x in a.month.split("-"))
        day = dt.date.fromisoformat(a.date)
        expected = hj.start_of(y, m, {})
    except ValueError as e:
        raise SystemExit(f"Write the month like 1448-09 and the date like 2027-02-08 ({e})")
    if abs((day - expected).days) > 2:
        raise SystemExit(f"{a.date} is too far from the expected date {expected}. Please check the month and the date.")
    data = b.c.load_json("hijri.json")
    data["month_starts"][hj.key(y, m)] = day.isoformat()
    data["month_starts"] = dict(sorted(data["month_starts"].items()))
    b.write_json(b.DATA / "hijri.json", data)
    print(f"1 {hj.MONTHS[m - 1]} {y} = {day:%A %d %B %Y}")


def switch(a):
    from . import daily
    path, on = b.DATA / "adhkar_config.json", a.to == "on"
    text = path.read_text(encoding="utf-8")
    new, n = re.subn(r'("live":\s*)(true|false)', lambda m: m[1] + ("true" if on else "false"), text, count=1)
    if n != 1:
        raise SystemExit('data/adhkar_config.json has no "live" setting')
    path.write_text(new, encoding="utf-8")
    if on:
        message = "🟢 Adhkar Stories are ON. The first ones are planned within about 15 to 30 minutes."
    else:
        left = daily.cancel_waiting()
        message = "🔴 Adhkar Stories are OFF." + (
            f" {left} waiting Stories could not be cancelled yet; the robot tries again within about 15 to 30 minutes, "
            "or delete them on zernio.com." if left else " Nothing is left waiting.")
    print(message)
    b.c.tg_safe(message)


def test_post(a):
    from . import render, zernio
    if not a.yes:
        raise SystemExit("This posts a real Story. Add --yes to go on.")
    cfg = b.config()
    entry = next((e for e in b.entries() if e["id"] == a.id), None)
    if entry is None or not b.approved(entry):
        raise SystemExit(f"'{a.id}' is not an approved text.")
    now = dt.datetime.now(b.tz(cfg)).replace(microsecond=0)
    slot = next((s for s in [*cfg["daily"], *[o["id"] for o in b.c.load_json("occasions.json")]] if s in entry["for"]),
                "friday_kahf")
    info = cfg["daily"].get(slot) or next(o for o in b.c.load_json("occasions.json") if o["id"] == slot)
    scene, colours, seed = planner.pick_design({"id": slot, **info}, b.load_ledger(), now.date(), set())
    story = {"id": slot, "title": info["title"], "label": info.get("label", ""), "scene": scene, "colours": colours, "seed": seed}
    ext = f"adhkar-test-{os.environ.get('GITHUB_RUN_ID') or format(now, '%Y%m%d%H%M')}"
    account_id = zernio.account()
    post = zernio.find(ext, account_id)
    if post is None:
        with render.studio() as page:
            path = render.make_safely(page, story, entry, cfg, b.c.WORK / "adhkar", planner.LOOKS[info["look"]])
        url = zernio.upload(path, f"{ext}-file")
        post = zernio.create(zernio.body(ext, account_id, url, path.suffix, now + dt.timedelta(minutes=3),
                                         cfg["place"]["timezone"]), ext)
    print("handed to Zernio, waiting for Instagram")
    leg = zernio.leg(b.c.zernio_wait(post["id"], minutes=12))
    if leg.get("status") == "published":
        print("published", leg.get("platformPostUrl") or "")
        b.c.tg_safe(f"✅ Adhkar test Story is on Instagram. {leg.get('platformPostUrl') or ''}")
        return
    stopped = zernio.delete(post["id"])
    b.c.tg_safe(f"⚠️ Adhkar test Story was not posted: {zernio.error_text(leg)}")
    raise SystemExit(f"not published ({leg.get('status')}): {zernio.error_text(leg)}; stopped: {stopped}")


def main():
    p = argparse.ArgumentParser(prog="adhkar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("tick")
    d = s.add_parser("dry-run")
    d.add_argument("--date", required=True)
    for flag, text in (("--ai", "let the AI suggest times"), ("--offline", "local prayer times only"),
                       ("--all-texts", "also use texts that are not approved yet"), ("--no-pictures", "only the plan"),
                       ("--assume-calendar", "treat calculated Hijri dates as confirmed")):
        d.add_argument(flag, action="store_true", help=text)
    c = s.add_parser("compare")
    c.add_argument("--from", dest="start", required=True)
    c.add_argument("--to", dest="end", required=True)
    c.add_argument("--step", type=int, default=1)
    for name in ("approve", "unapprove"):
        s.add_parser(name).add_argument("ids", nargs="+")
    h = s.add_parser("confirm-hijri")
    h.add_argument("month")
    h.add_argument("date")
    s.add_parser("switch").add_argument("to", choices=["on", "off"])
    t = s.add_parser("test-post")
    t.add_argument("id")
    t.add_argument("--yes", action="store_true")
    a = p.parse_args()
    if a.cmd == "tick":
        from . import daily
        cfg = b.config()
        daily.tick(brain=brain(cfg) if cfg["live"] else None)
    else:
        {"dry-run": dry_run, "compare": compare, "approve": approve, "unapprove": lambda x: approve(x, False),
         "confirm-hijri": confirm_hijri, "switch": switch, "test-post": test_post}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
