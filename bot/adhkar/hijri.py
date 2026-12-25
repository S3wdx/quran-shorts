"""Hijri dates: official month starts from data/hijri.json, calculated ones for the rest."""
import datetime as dt

from hijridate import Gregorian, Hijri

from . import base as b

MONTHS = ["Muharram", "Safar", "Rabi al-Awwal", "Rabi al-Thani", "Jumada al-Ula", "Jumada al-Akhirah", "Rajab",
          "Shaban", "Ramadan", "Shawwal", "Dhul Qadah", "Dhul Hijjah"]


def official():
    return {k: dt.date.fromisoformat(v) for k, v in b.c.load_json("hijri.json")["month_starts"].items()}


def expected():
    return {k: dt.date.fromisoformat(v) for k, v in b.c.load_json("hijri.json").get("expected_starts", {}).items()}


def key(y, m):
    return f"{y}-{m:02d}"


def start_of(y, m, off):
    """The confirmed first day, or the forecast one kept 29 to 30 days away from official neighbours."""
    if key(y, m) in off:
        return off[key(y, m)]
    s, short, full = expected().get(key(y, m)) or Hijri(y, m, 1).to_gregorian(), dt.timedelta(days=29), dt.timedelta(days=30)
    before, after = off.get(key(*step(y, m, -1))), off.get(key(*step(y, m, 1)))
    if before:
        s = min(max(s, before + short), before + full)
    if after:
        s = min(max(s, after - full), after - short)
    return s


def step(y, m, n):
    k = y * 12 + (m - 1) + n
    return k // 12, k % 12 + 1


def hijri(day, off=None):
    """→ {"y","m","d","confirmed"}; confirmed means the month's first day is in data/hijri.json."""
    off = official() if off is None else off
    g = Gregorian(day.year, day.month, day.day).to_hijri()
    best = None
    for n in (-1, 0, 1):
        y, m = step(g.year, g.month, n)
        s = start_of(y, m, off)
        if s <= day and (best is None or s >= best[0]):
            best = (s, y, m)
    s, y, m = best
    return {"y": y, "m": m, "d": (day - s).days + 1, "confirmed": key(y, m) in off}


def text(h):
    return f"{h['d']} {MONTHS[h['m'] - 1]} {h['y']}" + ("" if h["confirmed"] else " (calculated)")


def no_fasting_reminder(day, off=None):
    """True when `day` is in Ramadan (already fasting) or a day when fasting is not allowed.
    Near an unconfirmed month start, the days on each side are treated the same way."""
    off = official() if off is None else off

    def blocked(d):
        h = hijri(d, off)
        return h["m"] == 9 or (h["m"], h["d"]) == (10, 1) or (h["m"] == 12 and 10 <= h["d"] <= 13)

    def unsure(d):
        return not hijri(d, off)["confirmed"]

    near = [day + dt.timedelta(days=n) for n in (-1, 1)]
    return blocked(day) or any(blocked(d) and (unsure(d) or unsure(day)) for d in near)
