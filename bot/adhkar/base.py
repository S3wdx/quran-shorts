"""Shared settings, dates and saved state for the adhkar Stories."""
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

BOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BOT))
import common as c  # noqa: E402  (the Quran bot's helpers: Telegram, Zernio login, downloads)

ROOT, DATA = c.ROOT, c.DATA
STATE = ROOT / "state" / "adhkar"
LEDGER = STATE / "ledger.json"
PLANS = STATE / "plans"
PRAYERS = ("fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha")


def config():
    return c.load_json("adhkar_config.json")


def tz(cfg):
    return ZoneInfo(cfg["place"]["timezone"])


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def load_ledger():
    s = read_json(LEDGER, {})
    s.setdefault("posts", {})    # one record per reminder per day, the guard against posting twice
    s.setdefault("told", {})     # which messages were already sent, so none repeats
    return s


def save_ledger(s):
    keep = (dt.date.today() - dt.timedelta(days=150)).isoformat()
    s["posts"] = {k: v for k, v in s["posts"].items() if k[:10] >= keep}
    s["told"] = {k: v for k, v in s["told"].items() if v >= keep}
    write_json(LEDGER, s)


# ---------- times such as "fajr+30" ----------
def moment(expr, times):
    """'asr+30' → a time of day. `times` maps prayer names (and midnight) to datetimes."""
    m = re.fullmatch(r"(\w+?)([+-]\d+)?", expr.replace(" ", ""))
    if not m or m[1] not in times:
        raise ValueError(f"unknown time '{expr}'")
    return times[m[1]] + dt.timedelta(minutes=int(m[2] or 0))


# ---------- approved texts ----------
def fingerprint(entry):
    """Changes when anything the viewer reads or hears changes, so an edited text needs approval again."""
    parts = [entry.get(k, "") for k in ("kind", "basmala", "text", "times", "source", "reciter")]
    parts += [f"{v['n']}:{v['ar']}" for v in entry.get("verses", [])]
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def approved(entry):
    return bool(entry.get("approved")) and entry["approved"] == fingerprint(entry)


def entries():
    return c.load_json("adhkar.json")


def save_entries(items):
    write_json(DATA / "adhkar.json", items)


def tell(ledger, key, text, day, send=True):
    """Send one Telegram message, once per key."""
    if key in ledger["told"]:
        return
    ledger["told"][key] = day.isoformat()
    print("message:", text)
    if send:
        c.tg_safe(text)
