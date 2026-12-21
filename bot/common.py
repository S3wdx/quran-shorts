"""Shared helpers: settings, saved state, Telegram, Zernio, Pexels and the Quran sources."""
import hashlib
import json
import os
import time
import uuid
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
STATE_FILE = ROOT / "state" / "state.json"
WORK = ROOT / "work"

UA = {"User-Agent": "quran-shorts-bot/1.0"}
ZERNIO = "https://api.zernio.com/v2"
MAX_SECONDS = float(os.environ.get("MAX_SECONDS", "100"))
PLATFORMS = [p.strip() for p in os.environ.get("POST_PLATFORMS", "instagram,tiktok").split(",") if p.strip()]


def env(name, required=True):
    v = os.environ.get(name, "").strip()
    if required and not v:
        raise SystemExit(f"Missing setting {name}: add it under Settings > Secrets and variables > Actions.")
    return v


def load_json(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


# ---------- state ----------
def load_state():
    if STATE_FILE.exists():
        s = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    else:
        s = {}
    s.setdefault("pending", None)
    s.setdefault("history", [])
    s.setdefault("tg_offset", 0)
    return s


def save_state(s):
    s["history"] = s["history"][-400:]
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def get(url, **kw):
    for attempt in range(4):
        try:
            r = requests.get(url, headers={**UA, **kw.pop("headers", {})}, timeout=60, **kw)
            if r.status_code < 500 and r.status_code != 429:
                return r
        except requests.RequestException:
            if attempt == 3:
                raise
        time.sleep(3 * (attempt + 1))
    return r


def download(url, path):
    r = get(url, stream=True)
    if r.status_code != 200:
        raise RuntimeError(f"download failed {r.status_code}: {url}")
    with open(path, "wb") as f:
        for chunk in r.iter_content(1 << 16):
            f.write(chunk)
    return path


# ---------- Quran ----------
BASMALA_WORDS = 4


def fetch_verses(s, a, b):
    """Return (surah_info, [{"n", "ar", "en"}]) from api.alquran.cloud (Uthmani text, Sahih International)."""
    url = f"https://api.alquran.cloud/v1/surah/{s}/editions/quran-uthmani,en.sahih?offset={a - 1}&limit={b - a + 1}"
    r = get(url)
    r.raise_for_status()
    ar_ed, en_ed = r.json()["data"]
    info = {"en": ar_ed["englishName"], "ar": ar_ed["name"], "meaning": ar_ed["englishNameTranslation"]}
    verses = []
    for x, y in zip(ar_ed["ayahs"], en_ed["ayahs"]):
        verses.append({"n": x["numberInSurah"], "ar": x["text"].replace("\ufeff", "").strip(), "en": y["text"].strip()})
    if len(verses) != b - a + 1:
        raise RuntimeError(f"expected {b - a + 1} verses for {s}:{a}-{b}, got {len(verses)}")
    return info, verses


def skeleton(word):
    """The letters of a word without vowel marks, so differently ordered marks still compare equal."""
    return "".join(ch for ch in word if not ("\u0610" <= ch <= "\u061A" or "\u064B" <= ch <= "\u065F"
                                              or ch == "\u0670" or "\u06D6" <= ch <= "\u06ED"))


BASMALA_SKELETON = ["بسم", "ٱلله", "ٱلرحمن", "ٱلرحيم"]


def strip_basmala(text):
    """The text source puts the Basmala inside verse 1 of most surahs; the audio does not."""
    words = text.split()
    if len(words) > BASMALA_WORDS and [skeleton(w) for w in words[:BASMALA_WORDS]] == BASMALA_SKELETON:
        return " ".join(words[BASMALA_WORDS:])
    return text


# ---------- stock footage (Pixabay or Pexels) ----------
PEOPLE_TAGS = {"people", "person", "man", "men", "woman", "women", "girl", "boy", "child", "children", "kid",
               "human", "lady", "guy", "couple", "family", "model", "portrait", "face", "hands", "hand", "selfie",
               "crowd", "tourist", "hiker", "dance", "dancing", "fashion", "bikini", "music", "party", "cross",
               "church", "christmas", "statue", "dog", "cat"}


def stock_pick(query, min_seconds, avoid_ids, rng):
    """Use Pixabay when its key is set, otherwise Pexels."""
    if os.environ.get("PIXABAY_API_KEY", "").strip():
        return pixabay_pick(query, min_seconds, avoid_ids, rng)
    if os.environ.get("PEXELS_API_KEY", "").strip():
        return pexels_pick(query, min_seconds, avoid_ids, rng)
    raise SystemExit("Missing setting PIXABAY_API_KEY: add it under Settings > Secrets and variables > Actions.")


def pixabay_candidates(query, min_seconds, avoid_ids):
    """Usable Pixabay clips for a search, most popular first (people-tagged, short and low-resolution ones removed)."""
    r = get("https://pixabay.com/api/videos/",
            params={"key": env("PIXABAY_API_KEY"), "q": query, "video_type": "film", "safesearch": "true",
                    "per_page": 100, "order": "popular"})
    if r.status_code != 200:
        raise RuntimeError(f"Pixabay search failed ({r.status_code}): {r.text[:200]}")
    good = []
    for h in r.json().get("hits", []):
        tags = {t.strip().lower() for t in h.get("tags", "").split(",")}
        if f"pb-{h['id']}" in avoid_ids or tags & PEOPLE_TAGS:
            continue
        sizes = [v for v in h.get("videos", {}).values() if v.get("url") and v.get("width")]
        if not sizes:
            continue
        # vertical crop of a landscape clip needs a big source to stay sharp
        best = max(sizes, key=lambda v: v["width"] * v["height"])
        if min(best["width"], best["height"]) < 1080:
            continue
        thumb = next((v["thumbnail"] for v in sorted(sizes, key=lambda v: v["width"]) if v.get("thumbnail")
                      and v["width"] >= 640), "") or next((v["thumbnail"] for v in sizes if v.get("thumbnail")), "")
        good.append({"id": f"pb-{h['id']}", "url": best["url"], "page": h["pageURL"], "duration": h["duration"],
                     "author": h.get("user", ""), "source": "Pixabay", "tags": h.get("tags", ""), "thumb": thumb})
    long_enough = [g for g in good if g["duration"] >= min_seconds]
    return long_enough or [g for g in good if g["duration"] >= 8]


def pixabay_pick(query, min_seconds, avoid_ids, rng):
    pool = pixabay_candidates(query, min_seconds, avoid_ids)
    return rng.choice(pool) if pool else None


def pexels_pick(query, min_seconds, avoid_ids, rng):
    key = env("PEXELS_API_KEY")
    r = get("https://api.pexels.com/videos/search",
            params={"query": query, "orientation": "portrait", "size": "medium", "per_page": 80},
            headers={"Authorization": key})
    if r.status_code != 200:
        raise RuntimeError(f"Pexels search failed ({r.status_code}): {r.text[:200]}")
    vids = [v for v in r.json().get("videos", []) if f"px-{v['id']}" not in avoid_ids and v["height"] > v["width"]]
    long_enough = [v for v in vids if v["duration"] >= min_seconds]
    pool = long_enough or [v for v in vids if v["duration"] >= 8]
    if not pool:
        return None
    v = rng.choice(pool)
    files = [f for f in v["video_files"] if f.get("file_type") == "video/mp4" and f.get("height") and f["height"] >= 1280]
    if not files:
        files = [f for f in v["video_files"] if f.get("file_type") == "video/mp4"]
    # closest to 1920 tall, without going huge
    f = min(files, key=lambda f: abs((f.get("height") or 0) - 1920))
    return {"id": f"px-{v['id']}", "url": f["link"], "page": v["url"], "duration": v["duration"],
            "author": v.get("user", {}).get("name", ""), "source": "Pexels"}


# ---------- Telegram ----------
def tg(method, files=None, **params):
    token = env("TELEGRAM_BOT_TOKEN")
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = {k: (json.dumps(v) if isinstance(v, (dict, list, bool)) else v) for k, v in params.items()}
    for attempt in range(3):
        try:
            if files:
                for f in files.values():
                    f.seek(0)
            r = requests.post(url, data=data, files=files, timeout=300)
            break
        except requests.ConnectionError:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))  # brief network drop: try again
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {j.get('description')}")
    return j["result"]


def listener_url():
    """The Cloudflare listener's address, from LISTENER_URL or data/listener.json (empty when not set up)."""
    url = os.environ.get("LISTENER_URL", "").strip()
    if not url and (DATA / "listener.json").exists():
        url = json.loads((DATA / "listener.json").read_text()).get("url", "")
    return url.rstrip("/")


def shared_key(kind):
    """Keys shared with the listener, derived from the bot token that both sides hold."""
    return hashlib.sha256(f"quran-shorts:{kind}:{env('TELEGRAM_BOT_TOKEN')}".encode()).hexdigest()


def listener_updates(after):
    r = requests.get(f"{listener_url()}/updates", params={"after": after},
                     headers={"x-queue-key": shared_key("queue"), **UA}, timeout=60)
    j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or not j.get("ok"):
        raise RuntimeError(f"Listener /updates failed ({r.status_code}): {r.text[:200]}")
    return j["result"]


def tg_text(text, **kw):
    return tg("sendMessage", chat_id=env("TELEGRAM_CHAT_ID"), text=text[:4000], disable_web_page_preview=True, **kw)


def tg_safe(text):
    try:
        tg_text(text)
    except Exception as e:  # never hide the real error behind a Telegram error
        print("could not message Telegram:", e)


# ---------- Zernio ----------
def zh(extra=None):
    h = {"Authorization": f"Bearer {env('ZERNIO_API_KEY')}", **UA}
    h.update(extra or {})
    return h


def zcheck(r, what):
    if r.status_code >= 300:
        try:
            msg = r.json()["error"]["message"]
        except Exception:
            msg = r.text[:300]
        raise RuntimeError(f"Zernio {what} failed ({r.status_code}): {msg}")
    return r.json()


def zernio_upload(path):
    size = os.path.getsize(path)
    j = zcheck(requests.post(f"{ZERNIO}/media/uploads", timeout=60,
                             headers=zh({"Idempotency-Key": str(uuid.uuid4())}),
                             json={"filename": Path(path).name, "contentType": "video/mp4", "size": size}),
               "start upload")
    with open(path, "rb") as f:
        put = requests.put(j["uploadUrl"], data=f, headers={"Content-Type": "video/mp4"}, timeout=600)
    if put.status_code >= 300:
        raise RuntimeError(f"Zernio file upload failed ({put.status_code}): {put.text[:200]}")
    done = zcheck(requests.post(f"{ZERNIO}/media/uploads/{j['id']}/complete", headers=zh(), timeout=60),
                  "finish upload")
    return done["url"]


def zernio_accounts():
    j = zcheck(requests.get(f"{ZERNIO}/accounts", headers=zh(), timeout=60,
                            params={"platforms": ",".join(PLATFORMS), "status": "connected"}), "list accounts")
    found = {}
    for a in j.get("data", []):
        found.setdefault(a["platform"], a)
    missing = [p for p in PLATFORMS if p not in found]
    if missing:
        raise RuntimeError(f"No connected Zernio account for: {', '.join(missing)}. Connect it on zernio.com.")
    return found


def zernio_post(video_url, caption, key, cover_ms=None):
    accounts = zernio_accounts()
    platforms = []
    for p in PLATFORMS:
        leg = {"platform": p, "accountId": accounts[p]["id"]}
        if p == "tiktok":
            leg["platformOptions"] = {"privacyLevel": os.environ.get("TIKTOK_PRIVACY", "PUBLIC_TO_EVERYONE"),
                                      "allowComment": True, "allowDuet": False, "allowStitch": False,
                                      "contentPreviewConfirmed": True, "expressConsentGiven": True}
            if cover_ms:
                leg["platformOptions"]["videoCoverTimestampMs"] = cover_ms
        if p == "instagram" and cover_ms:
            leg["platformOptions"] = {"thumbOffset": cover_ms}
        platforms.append(leg)
    body = {"content": caption, "mediaItems": [{"type": "video", "url": video_url}],
            "platforms": platforms, "publishNow": True}
    post = zcheck(requests.post(f"{ZERNIO}/posts", headers=zh({"Idempotency-Key": key}), json=body, timeout=120),
                  "create post")
    return post, accounts


def zernio_wait(post_id, minutes=6):
    end = time.time() + minutes * 60
    while True:
        p = zcheck(requests.get(f"{ZERNIO}/posts/{post_id}", headers=zh(), timeout=60), "read post")
        legs = p.get("platforms", [])
        if all(l.get("status") in ("published", "failed", "cancelled") for l in legs) or time.time() > end:
            return p
        time.sleep(20)
