"""Prayer times: the official UAE table first, then AlAdhan, then a local calculation."""
import datetime as dt

from . import base as b


def local_times(day, cfg):
    from adhanpy.calculation import CalculationMethod
    from adhanpy.PrayerTimes import PrayerTimes
    p = cfg["place"]
    t = PrayerTimes((p["latitude"], p["longitude"]), dt.datetime(day.year, day.month, day.day),
                    CalculationMethod.DUBAI, time_zone=b.tz(cfg))
    return {n: getattr(t, n).replace(second=0, microsecond=0) for n in b.PRAYERS}


def aladhan_times(day, cfg):
    p = cfg["place"]
    r = b.c.requests.get(f"https://api.aladhan.com/v1/timings/{day:%d-%m-%Y}", timeout=30, headers=b.c.UA,
                         params={"latitude": p["latitude"], "longitude": p["longitude"],
                                 "method": cfg["prayer"]["aladhan_method"], "timezonestring": p["timezone"]})
    r.raise_for_status()
    d = r.json()["data"]
    if d["date"]["gregorian"]["date"] != f"{day:%d-%m-%Y}":
        raise ValueError("AlAdhan answered for another day")
    out = {}
    for n in b.PRAYERS:
        h, m = d["timings"][n.capitalize()].split(" ")[0].split(":")
        out[n] = dt.datetime(day.year, day.month, day.day, int(h), int(m), tzinfo=b.tz(cfg))
    return out


def in_order(t):
    v = [t[n] for n in b.PRAYERS]
    return all(x < y for x, y in zip(v, v[1:])) and v[0].date() == v[-1].date()


def official_times(day, cfg):
    """The UAE authority's own times for this day, or None when the table does not hold the day or the city."""
    name = cfg["prayer"].get("official_table")
    if not name or not (b.DATA / name).exists():
        return None
    table = b.c.load_json(name)
    row = table["times"].get(day.isoformat())
    if row is None or table["city"] != cfg["place"]["city"]:
        return None
    hm = [v.split(":") for v in row]
    return {n: dt.datetime(day.year, day.month, day.day, int(h), int(m), tzinfo=b.tz(cfg))
            for n, (h, m) in zip(table["order"], hm)}


def adjusted(times, cfg, source):
    """AlAdhan and the local calculation, moved by the minutes that bring them to the official times."""
    adj = cfg["prayer"]["adjust_minutes"].get(source, {})
    return {n: t + dt.timedelta(minutes=adj.get(n, 0)) for n, t in times.items()}


def times_for(day, cfg, online=True):
    """→ (times, where they came from). The local calculation checks the other two sources."""
    local, limit = adjusted(local_times(day, cfg), cfg, "local"), cfg["prayer"]["max_difference_minutes"]

    def fine(t):
        return in_order(t) and max(abs((t[n] - local[n]).total_seconds()) / 60 for n in b.PRAYERS) <= limit

    times, source = official_times(day, cfg), "official UAE table"
    if times is not None and not fine(times):
        print("the official table looks wrong for", day)
        times = None
    if times is None and online:
        try:
            times, source = adjusted(aladhan_times(day, cfg), cfg, "aladhan"), "AlAdhan"
            if not fine(times):
                print("AlAdhan is too far from the calculated times")
                times = None
        except Exception as e:  # any problem with the web source must not stop the day
            print("AlAdhan not available:", type(e).__name__, e)
            times = None
    if times is None:
        times, source = local, "local calculation"
    times = dict(times, midnight=dt.datetime(day.year, day.month, day.day, tzinfo=b.tz(cfg)) + dt.timedelta(days=1))
    return times, source
