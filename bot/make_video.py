"""Pick a passage, reciter and scene, render the video, upload it to Zernio and ask for approval on Telegram.

Run: python bot/make_video.py [--force] [--local-background FILE] [--no-send]
"""
import argparse
import datetime as dt
import os
import random
import shutil
import subprocess
import sys
import traceback
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as c  # noqa: E402
import director  # noqa: E402
import render  # noqa: E402

BASMALA_AR = "بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ"
BASMALA_EN = "In the name of Allah, the Entirely Merciful, the Especially Merciful."


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def pick_passage(state, passages, rng):
    used = {h["passage"] for h in state["history"][-len(passages) + 1:]} if len(passages) > 1 else set()
    fresh = [p for p in passages if f"{p['s']}:{p['from']}-{p['to']}" not in used]
    return rng.choice(fresh or passages)


def reciter_order(state, reciters, rng):
    recent = [h["reciter"] for h in state["history"][-3:]]
    order = rng.sample(reciters, len(reciters))
    return [r for r in order if r["name"] not in recent] + [r for r in order if r["name"] in recent]


def hashtag(text):
    """Arabic hashtag: letters without vowel marks, words joined with _."""
    return "#" + "_".join(c.skeleton(w) for w in text.split())


def caption_for(job, segments):
    """Arabic caption: the verses themselves, the reference, the reciter and Arabic hashtags."""
    parts, size = [], 0
    for s in segments:
        piece = s["ar"] + (f" ﴿{render.ar_digits(s['n'])}﴾" if s["n"] else "")
        if size + len(piece) > 1600:  # Instagram and TikTok allow 2,200 characters
            parts.append("…")
            break
        parts.append(piece)
        size += len(piece) + 1
    first, last = job["passage"].split(":")[1].split("-")
    ayat = render.ar_digits(first) if first == last else f"{render.ar_digits(first)}-{render.ar_digits(last)}"
    word = "الآية" if first == last else "الآيات"
    lines = [" ".join(parts), "", f"[{job['title_ar']} - {word} {ayat}]", "", f"🎙 بصوت القارئ {job['reciter_ar']}", "",
             " ".join(["#القرآن_الكريم", "#قرآن", "#تلاوة", "#تلاوة_خاشعة", "#راحة_نفسية", "#اسلام",
                       hashtag(job["title_ar"]), hashtag(job["reciter_ar"]), "#Quran"])]
    return "\n".join(lines)


def build(state, rng, workdir, local_bg=None):
    passages, reciters, scenes = c.load_json("passages.json"), c.load_json("reciters.json"), c.load_json("scenes.json")
    for attempt in range(6):
        p = pick_passage(state, passages, rng)
        ref = f"{p['s']}:{p['from']}" + (f"-{p['to']}" if p["to"] != p["from"] else "")
        info, verses = c.fetch_verses(p["s"], p["from"], p["to"])
        segments, ayah_ids = [], []
        if p["from"] == 1 and p["s"] not in (1, 9):
            segments.append({"n": 0, "ar": BASMALA_AR, "en": BASMALA_EN})
            ayah_ids.append("001001")
            verses[0]["ar"] = c.strip_basmala(verses[0]["ar"])
        for v in verses:
            segments.append(v)
            ayah_ids.append(f"{p['s']:03d}{v['n']:03d}")
        for rec in reciter_order(state, reciters, rng)[:4]:
            d = workdir / rec["folder"].replace("/", "_")
            d.mkdir(parents=True, exist_ok=True)
            try:
                mp3s = [c.download(f"https://everyayah.com/data/{rec['folder']}/{a}.mp3", d / f"{a}.mp3") for a in ayah_ids]
            except Exception as e:
                print(f"skip reciter {rec['name']}: {e}")
                continue
            times, total = render.build_audio(mp3s, workdir / "audio.wav")
            if total <= c.MAX_SECONDS:
                break
            print(f"{ref} by {rec['name']} is {total:.0f}s, over {c.MAX_SECONDS:.0f}s; trying another reciter")
        else:
            state["history"].append({"passage": f"{p['s']}:{p['from']}-{p['to']}", "reciter": "", "status": "too_long", "at": now()})
            continue
        break
    else:
        raise RuntimeError("could not find a passage and reciter under the length limit")

    job = {"id": uuid.uuid4().hex[:10], "passage": f"{p['s']}:{p['from']}-{p['to']}", "ref": ref,
           "theme": p["theme"], "title_ar": info["ar"], "title_en": f"Surah {info['en']}",
           "subtitle": f"Surah {info['en']} · {ref}", "reciter": rec["name"], "reciter_tag": rec["tag"], "reciter_ar": rec["ar"],
           "seconds": round(total, 1)}

    out, preview = workdir / f"quran_{job['id']}.mp4", workdir / f"preview_{job['id']}.mp4"
    if local_bg:
        bg, scene = Path(local_bg), {"id": 0, "page": "local file", "author": "", "source": "local"}
        job["scene"] = "local"
        job.update(render.render(job, segments, times, workdir / "audio.wav", total, bg, out, preview, workdir, rng))
    else:
        scene = None
        avoid = {h.get("pexels_id") for h in state["history"][-200:]}
        recent_scenes = [h.get("scene") for h in state["history"][-3:] if h.get("scene")]
        rejected = ""
        for attempt in range(2):  # the checker may reject the first render once
            scene, query, note = pick_background(job, segments, scenes, recent_scenes, avoid, total + 2, rng, rejected)
            job["scene"], job["director_note"] = query, note
            bg = c.download(scene["url"], workdir / f"background_{attempt}.mp4")
            job.update(render.render(job, segments, times, workdir / "audio.wav", total, bg, out, preview, workdir, rng))
            verdict = check_video(out, job, times, workdir)
            job["review"] = verdict
            if verdict["ok"] is not False or attempt == 1 or not job.get("director_ai"):
                break
            rejected = verdict["problem"] or "the checker found a problem"
            job["retried"] = rejected
            avoid.add(scene["id"])
            print("checker rejected the video, choosing another background:", rejected)
    job["pexels_id"], job["pexels_page"], job["source"] = scene["id"], scene["page"], scene["source"]
    job["caption"] = caption_for(job, segments)
    # cover: a moment when the first verse is fully on screen (not the start of the video);
    # after a Bismillah, the first real verse, which says more about the video
    first = 1 if segments[0]["n"] == 0 and len(segments) > 1 else 0
    first_start, first_end = times[first]
    job["cover_ms"] = int((first_start + min(1.5, (first_end - first_start) / 2)) * 1000)
    return job, out, preview


def pick_background(job, segments, scenes, recent_scenes, avoid, min_seconds, rng, rejected=""):
    """Ask the Creative Director agent; if the AI is not available, choose at random as before."""
    if os.environ.get("AI_DIRECTOR", "on").lower() != "off":
        try:
            clip, query, note = director.choose_background(job, segments, scenes, recent_scenes, avoid, min_seconds,
                                                           rng, rejected)
            job["director_ai"] = True
            return clip, query, note
        except Exception as e:  # never let the AI stop the video
            print("director unavailable, choosing at random:", e)
    job["director_ai"] = False
    for q in rng.sample([s for s in scenes if s not in recent_scenes], k=min(6, len(scenes))):
        clip = c.stock_pick(q, min_seconds, avoid, rng)
        if clip:
            return clip, q, ""
    raise RuntimeError("The stock video site returned no usable video for 6 different scenes")


def check_video(out, job, times, workdir):
    """Ask the AI checker to look at the finished video. ok is None when the check could not run."""
    if not job.get("director_ai"):
        return {"ok": None, "problem": "", "summary": ""}
    try:
        ok, problem, summary = director.review_render(out, job, times, workdir)
        return {"ok": ok, "problem": problem, "summary": summary}
    except Exception as e:
        print("checker unavailable:", e)
        return {"ok": None, "problem": "", "summary": ""}


def director_lines(job):
    """What the agent did, for the approval message."""
    if not job.get("director_ai"):
        return "\n🎲 Background chosen at random (AI director not available)"
    lines = [f"\n🎬 Director: {job.get('director_note') or 'chose this scene'}"]
    r = job.get("review") or {}
    if r.get("ok") is True:
        lines.append(f"🔍 Check passed: {r.get('summary') or 'looks good'}")
    elif r.get("ok") is False:
        lines.append(f"⚠️ Checker still worried: {r.get('problem')}")
    else:
        lines.append("🔍 Check skipped (AI not available)")
    if job.get("retried"):
        lines.append(f"♻️ First background was rejected: {job['retried']}")
    return "\n".join(lines)


def keyboard(job_id):
    return {"inline_keyboard": [[{"text": "✅ Post it", "callback_data": f"post:{job_id}"}],
                                [{"text": "🔄 Make another", "callback_data": f"new:{job_id}"},
                                 {"text": "❌ Skip", "callback_data": f"skip:{job_id}"}]]}


def ensure_tools():
    """The approval check skips installing ffmpeg; install it only when a video must be made."""
    if shutil.which("ffmpeg"):
        return
    subprocess.run("sudo apt-get update -qq && sudo apt-get install -y -qq ffmpeg libfribidi0 libharfbuzz0b",
                   shell=True, check=True)


def current_slot(now=None):
    """The latest posting time at or before now. SLOTS_UTC lists the times in UTC, e.g. "04:05,16:05"."""
    now = now or dt.datetime.now(dt.timezone.utc)
    times = []
    for t in os.environ.get("SLOTS_UTC", "04:05,16:05").split(","):
        h, m = (int(x) for x in t.strip().split(":"))
        for days_back in (0, 1):
            slot = (now - dt.timedelta(days=days_back)).replace(hour=h, minute=m, second=0, microsecond=0)
            if slot <= now:
                times.append(slot)
    return max(times)


def slot_is_due(state, now=None):
    """True when the latest posting time has passed (within 8 hours) and no video was made for it yet.
    GitHub sometimes skips scheduled runs, so every approval check also calls this to catch up."""
    now = now or dt.datetime.now(dt.timezone.utc)
    slot = current_slot(now)
    return state.get("last_slot") != slot.isoformat() and now - slot < dt.timedelta(hours=8)


def run(force=False, local_bg=None, send=True, seed=None, slot=None):
    state = c.load_state()
    if slot is not None:
        if state.get("last_slot") == slot.isoformat():
            print("a video was already made for", slot.isoformat())
            return None
        state["last_slot"] = slot.isoformat()  # marked first, so a failure is reported once, not every 10 minutes
        c.save_state(state)
    pending = state["pending"]
    if pending and not force:
        made = dt.datetime.fromisoformat(pending["made_at"])
        if dt.datetime.now(dt.timezone.utc) - made < dt.timedelta(hours=10):
            c.tg_safe(f"⏳ Still waiting for your answer on {pending['title_en']} {pending['ref']}. "
                      "Tap a button on that video (or send /new for a fresh one).")
            return None
    if pending:
        pending["status"] = "replaced" if force else "expired"
        state["history"].append(pending)
        state["pending"] = None

    ensure_tools()
    rng = random.Random(seed)
    work = c.WORK / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    work.mkdir(parents=True, exist_ok=True)
    job, out, preview = build(state, rng, work, local_bg)
    print("rendered", out, job["seconds"], "s")
    if not send:
        shutil.copy(out, c.ROOT / out.name)
        print("saved", c.ROOT / out.name)
        return job
    job["video_url"] = c.zernio_upload(out)
    job["made_at"] = now()
    job["status"] = "pending"
    caption_note = (f"🕌 New video ready for approval\n\n{job['title_en']} {job['ref']}: {job['theme']}\n"
                    f"🎙 {job['reciter']} · {job['seconds']:.0f}s\n🌲 {job['scene']} ({job['source']}) · look: {job['look']}"
                    + director_lines(job))[:1024]
    with open(preview, "rb") as f:
        msg = c.tg("sendVideo", files={"video": f}, chat_id=c.env("TELEGRAM_CHAT_ID"), caption=caption_note,
                   supports_streaming=True, width=720, height=1280, reply_markup=keyboard(job["id"]))
    c.tg_text("Caption that will be posted:\n\n" + job["caption"])
    job["tg_message_id"] = msg["message_id"]
    state["pending"] = job
    c.save_state(state)
    return job


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="make a new video even if one is waiting")
    ap.add_argument("--local-background", help="use this video file instead of Pexels (for testing)")
    ap.add_argument("--no-send", action="store_true", help="only render; do not upload or message")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--slot", action="store_true", help="scheduled run: make the video for the current posting time")
    a = ap.parse_args()
    try:
        run(force=a.force, local_bg=a.local_background, send=not a.no_send, seed=a.seed,
            slot=current_slot() if a.slot else None)
    except Exception as e:
        traceback.print_exc()
        if not a.no_send:
            c.tg_safe(f"⚠️ Making today's video failed:\n{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
