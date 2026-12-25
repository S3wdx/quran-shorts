"""Plans one day: which Stories, at what time, with which approved text and design.

The AI may only suggest times. Code decides whether a suggestion is allowed; anything outside the limits,
or no answer at all, falls back to the default time from the config files.
"""
import datetime as dt
import json
import random
import re

from . import base as b, hijri as hj, prayer

EDGE = dt.timedelta(minutes=5)      # keep this far from the end of a time limit
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SCENES = ["dunes", "sea", "mount", "pattern", "mosque", "palms", "clouds", "arch"]
LOOKS = {   # which scenes and colour sets each look may use
    "morning": (SCENES, ["m1", "m2", "m3", "m4"]),
    "evening": ([s for s in SCENES if s != "clouds"], ["e1", "e2", "e3"]),
    "night": (SCENES, ["n1", "n2", "n3"]),
    "friday": (["pattern", "arch", "mosque", "dunes", "palms"], ["f1", "f2"]),
    "ramadan": (["lantern", "arch", "mosque"], ["n3", "n1"]),
    "hajj": (["mount", "arch", "dunes"], ["e3", "h1"]),
    "eid": (["eid"], ["f1", "h1"]),
}


# ---------- what belongs to this day ----------
def happens(when, day, h):
    if "weekday" in when and WEEKDAYS[day.weekday()] != when["weekday"]:
        return False
    if "hijri_month" in when and h["m"] != when["hijri_month"]:
        return False
    if h["m"] in when.get("not_months", []):
        return False
    return "hijri_days" not in when or h["d"] in when["hijri_days"]


def todays_items(day, cfg, off=None):
    """→ (items, skipped notes). Items still have no time, text or design."""
    off = hj.official() if off is None else off
    h, items, notes = hj.hijri(day, off), [], []
    for id, d in cfg["daily"].items():
        if d["on"]:
            items.append({"id": id, "label": "", "daily": True, **d})
    for o in b.c.load_json("occasions.json"):
        if not o["on"] or not happens(o["when"], day, h):
            continue
        if o.get("must_confirm") and not h["confirmed"]:
            notes.append({"id": o["id"], "why": "date_not_confirmed",
                          "text": f"the first day of {hj.MONTHS[h['m'] - 1]} {h['y']} is not confirmed"})
        elif o.get("fasting_tomorrow") and hj.no_fasting_reminder(day + dt.timedelta(days=1), off):
            notes.append({"id": o["id"], "why": "no_fasting", "text": "tomorrow is Ramadan or a day without fasting"})
        else:
            items.append({"daily": False, **o})
    return h, items, notes


# ---------- times ----------
def limits(item, times):
    return b.moment(item["window"][0], times), b.moment(item["window"][1], times)


def allowed(t, item, times):
    lo, hi = limits(item, times)
    return lo <= t <= hi - EDGE


def space_out(items, times, gap, busy=(), now=None):
    """Keep `gap` between Stories. Daily adhkar stay put; occasion posts move, only inside their limits."""
    # two daily posts can only clash after AI moves: then both go back to their defaults
    daily = sorted((i for i in items if i["daily"]), key=lambda i: i["time"])
    for x, y in zip(daily, daily[1:]):
        if y["time"] - x["time"] < gap and "AI" in (x["chosen_by"], y["chosen_by"]):
            for i in (x, y):
                i["time"], i["chosen_by"], i["reason"] = i["default_time"], "default", "default time (AI times were too close)"
    fixed = [i for i in items if i["daily"]] + [{"time": t} for t in busy]
    for it in sorted((i for i in items if not i["daily"]), key=lambda i: i["time"]):
        def room(t):
            return min((abs(t - f["time"]) for f in fixed), default=gap)
        if room(it["time"]) < gap:
            lo, hi = limits(it, times)
            lo = max(lo, now) if now else lo
            n = int((hi - EDGE - lo).total_seconds() // 60)
            options = [lo + dt.timedelta(minutes=m) for m in range(0, max(n, 0) + 1)]
            ok = [t for t in options if room(t) >= gap]
            new = min(ok, key=lambda t: abs(t - it["time"])) if ok else max(options, key=room)
            if new != it["time"]:
                it["time"] = new
                it["reason"] += "; moved to keep an hour between Stories" if ok else \
                    "; moved as far from the other Stories as its limits allow"
        fixed.append(it)
    return sorted(items, key=lambda i: i["time"])


def ask_ai(day, h, items, times, brain):
    """→ {id: (HH:MM, reason)}. Raises when the AI does not give a usable answer."""
    import director
    tool = director.tool("plan", "Give the posting time of every Story.", {
        "stories": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "time": {"type": "string", "description": "24-hour HH:MM"},
            "reason": {"type": "string", "description": "one short plain-English sentence"}},
            "required": ["id", "time", "reason"]}}}, ["stories"])
    rows = []
    for i in items:
        lo, hi = limits(i, times)
        rows.append({"id": i["id"], "earliest": f"{lo:%H:%M}", "latest": f"{hi - EDGE:%H:%M}",
                     "usual": f"{i['default_time']:%H:%M}"})
    facts = {"date": f"{day:%A %d %B %Y}", "hijri": hj.text(h),
             "prayer_times": {n: f"{t:%H:%M}" for n, t in times.items() if n != "midnight"}, "stories": rows}
    messages = [
        {"role": "system", "content":
         "You choose posting times for Islamic reminder Stories for people in the UAE. You only choose times: never "
         "write, quote or change religious text. Stay between earliest and latest. Keep at least 60 minutes between "
         "Stories. Keep the usual time unless the season, weekday or occasion gives a real reason to move it. "
         "Answer by calling the plan tool with every story."},
        {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}]
    for _ in range(2):
        # the model thinks before it answers, and its thinking counts towards max_tokens
        msg = brain.chat(messages, [tool], max_tokens=6000)
        got = read_answer(msg)
        if got:
            return got
        print("the AI answered without a plan:", str(msg)[:400])
        messages += [{"role": "assistant", "content": msg.get("content") or "(no answer)"},
                     {"role": "user", "content": "Please answer by calling the plan tool."}]
    raise RuntimeError("the AI gave no plan")


def read_answer(msg):
    """The plan from a tool call, or from JSON written as plain text. → {id: (HH:MM, reason)}"""
    import director
    found = [director.parse_args(call) for call in msg.get("tool_calls") or []]
    text = re.search(r"\{.*\}", str(msg.get("content") or ""), re.S)
    if text:
        try:
            found.append(json.loads(text[0]))
        except ValueError:
            pass
    for args in found:
        rows = args.get("stories") if isinstance(args, dict) else None
        if isinstance(rows, str):
            try:
                rows = json.loads(rows)
            except ValueError:
                continue
        out = {str(r["id"]): (str(r["time"]), " ".join(str(r.get("reason", "")).split())[:160])
               for r in rows or [] if isinstance(r, dict) and "id" in r and "time" in r}
        if out:
            return out
    return {}


def set_times(day, h, items, times, cfg, brain=None, planned=(), now=None):
    for i in items:
        t = b.moment(i["default"], times)
        lo, hi = limits(i, times)
        i["default_time"] = min(max(t, lo), hi - EDGE)
        i["time"], i["chosen_by"], i["reason"] = i["default_time"], "default", f"default time ({i['default']})"
    note = "AI not used"
    if brain and items:
        try:
            for id, (hhmm, why) in ask_ai(day, h, items, times, brain).items():
                it = next((i for i in items if i["id"] == id), None)
                if not it:
                    continue
                try:
                    hh, mm = (int(x) for x in hhmm.split(":"))
                    t = it["default_time"].replace(hour=hh, minute=mm)
                except ValueError:
                    it["reason"] = f"default time (the AI's time '{hhmm[:10]}' was not readable)"
                    continue
                if allowed(t, it, times):
                    it["time"], it["chosen_by"], it["reason"] = t, "AI", why or "no reason given"
                else:
                    it["reason"] = f"default time (the AI's time {hhmm[:5]} was outside the limits)"
            note = "AI plan checked by code"
        except Exception as e:  # the AI must never stop the day
            print("AI planner not available:", type(e).__name__, e)
            note = "AI not available: default times used"
    for i in items:
        if now and i["time"] < now:
            i["time"], i["reason"] = now, "as soon as possible: planned after its usual time"
    busy = [dt.datetime.fromisoformat(s["at"]) for s in planned]
    return space_out(items, times, dt.timedelta(minutes=cfg["min_gap_minutes"]), busy, now), note


# ---------- text and design ----------
def last_used(ledger, field, value, before, slot=None):
    days = [k[:10] for k, p in ledger["posts"].items()
            if p.get(field) == value and k[:10] < before and (slot is None or k[11:] == slot)]
    return max(days, default="")


def pick_text(item, all_entries, ledger, day):
    """The approved entry that has rested the longest. None when nothing is approved."""
    tags = ([item["clip"]] if item.get("clip") else []) + [item["id"]]
    for tag in tags:   # a recitation clip first, then the picture version
        pool = [e for e in all_entries if tag in e["for"] and b.approved(e)]
        if pool:
            today = {p.get("entry") for k, p in ledger["posts"].items() if k[:10] == day.isoformat()}
            rng = random.Random(f"{day}-{item['id']}")
            rng.shuffle(pool)
            return min(pool, key=lambda e: (e["id"] in today, last_used(ledger, "entry", e["id"], day.isoformat())))
    return None


def pick_design(item, ledger, day, taken):
    """Not a scene used yesterday for this reminder, nor one already used today; the longest-rested one wins."""
    scenes, colours = LOOKS[item["look"]]
    iso, yesterday = day.isoformat(), (day - dt.timedelta(days=1)).isoformat()
    rng = random.Random(f"{day}-{item['id']}-design")
    recent = ledger["posts"].get(f"{yesterday}-{item['id']}", {}).get("scene")
    pool = [s for s in scenes if s != recent and s not in taken] or [s for s in scenes if s != recent] or scenes
    rng.shuffle(pool)
    scene = min(pool, key=lambda s: last_used(ledger, "scene", s, iso, item["id"]))
    colours = rng.sample(colours, len(colours))
    colour = min(colours, key=lambda k: last_used(ledger, "design", f"{scene}-{k}", iso))
    return scene, colour, rng.randrange(1, 10 ** 6)


def look_of(id, cfg):
    return next(i["look"] for i in [{"id": k, **v} for k, v in cfg["daily"].items()] + b.c.load_json("occasions.json")
                if i["id"] == id)


def make_plan(day, cfg, ledger, all_entries, brain=None, online=True, off=None, keep=None, now=None):
    """`keep` holds Stories already planned today (they stay as they are); `now` drops or moves times in the past."""
    keep = keep or {}
    times, source = prayer.times_for(day, cfg, online)
    h, items, skipped = todays_items(day, cfg, off)
    ready, taken = [], {s["scene"] for s in keep.values()}
    for i in items:
        if i["id"] in keep:
            continue
        if now and limits(i, times)[1] - EDGE <= now:
            skipped.append({"id": i["id"], "why": "too_late", "text": "its time limit had already ended"})
            continue
        e = pick_text(i, all_entries, ledger, day)
        if e is None:
            skipped.append({"id": i["id"], "why": "nothing_approved", "text": "no approved text for this Story"})
        else:
            i["entry"] = e["id"]
            ready.append(i)
    ready, ai_note = set_times(day, h, ready, times, cfg, brain, list(keep.values()), now)
    for i in ready:
        i["scene"], i["colours"], i["seed"] = pick_design(i, ledger, day, taken)
        taken.add(i["scene"])
    return {
        "date": day.isoformat(), "weekday": f"{day:%A}", "hijri": hj.text(h), "city": cfg["place"]["city"],
        "prayer_times": {n: f"{t:%H:%M}" for n, t in times.items() if n != "midnight"}, "prayer_source": source,
        "planner": ai_note,
        "stories": sorted(list(keep.values()) + [{"id": i["id"], "time": f"{i['time']:%H:%M}", "reason": i["reason"], "chosen_by": i["chosen_by"],
                     "limits": [t.isoformat() for t in limits(i, times)], "at": i["time"].isoformat(),
                     "title": i["title"], "label": i.get("label", ""), "entry": i["entry"],
                     "scene": i["scene"], "colours": i["colours"], "seed": i["seed"]} for i in ready],
                          key=lambda s: s["at"]),
        "skipped": skipped}
