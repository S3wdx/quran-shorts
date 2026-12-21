"""The Creative Director: an AI agent that chooses the background for each video and checks the finished render.

The brain is a free vision model on Cloudflare Workers AI, reached through the listener's POST /ai.
The agent never touches the Quran text or the recitation: it only chooses and checks the background picture.

1. choose_background(): the agent reads what the verses mean, searches the stock video site itself,
   looks at the clips it found (as a numbered contact sheet), and picks one, or searches again.
2. review_render(): the agent looks at frames from the finished video and passes or rejects it
   (people, animals, other religions' symbols, unreadable text...). A rejected video is made again.

If the AI is unreachable or out of its daily allowance, the bot falls back to the old random choice.
"""
import base64
import io
import json
import os
import subprocess
import time

import requests
from PIL import Image, ImageDraw, ImageFont

import common as c

MODELS = [m.strip() for m in os.environ.get(
    "AI_MODELS", "@cf/google/gemma-4-26b-a4b-it,@cf/mistralai/mistral-small-3.1-24b-instruct").split(",") if m.strip()]
FONT = c.ROOT / "fonts" / "Amiri-Latin-Bold.ttf"

RULES = """Background rules (all must hold):
- No people at all: no faces, bodies, hands, silhouettes of people, crowds, hikers, riders.
- No animals or birds in view.
- No symbols or buildings of other religions: crosses, churches, temples, statues, idols, Christmas things.
- No music instruments, alcohol, parties, fashion, romance, logos or on-screen text.
- Calm, slow, beautiful, real footage: nature, sky, clouds, stars, sea, rain, rivers, mountains, deserts, forests,
  light, snow, plants and flowers. Mosques without people are also fine.
- The verses are shown in white text in the middle of the screen, so a calm middle without bright busy detail is best.
- The video is cut to a vertical 9:16 frame from the centre of the clip, so the main subject should be in the centre."""


class AIUnavailable(Exception):
    pass


class Brain:
    """Calls the listener's /ai endpoint, trying each model in turn."""

    def __init__(self):
        self.url = c.listener_url()
        if not self.url:
            raise AIUnavailable("the Cloudflare listener is not set up")
        self.key = os.environ.get("AI_KEY") or c.shared_key("ai")
        self.neurons = 0.0
        self.calls = 0

    def chat(self, messages, tools=None, max_tokens=1500):
        errors = []
        for model in MODELS:
            body = {"model": model, "input": {"messages": messages, "max_tokens": max_tokens, "temperature": 0.6}}
            if tools:
                body["input"]["tools"] = tools
            for attempt in range(2):
                try:
                    r = requests.post(f"{self.url}/ai", json=body, headers={"x-ai-key": self.key, **c.UA}, timeout=180)
                    j = r.json()
                except (requests.RequestException, ValueError) as e:
                    errors.append(f"{model}: {e}")
                    time.sleep(3)
                    continue
                if r.status_code == 403:
                    raise AIUnavailable("the listener refused the AI key (redeploy the listener with the AI binding)")
                if not j.get("ok"):
                    errors.append(f"{model}: {str(j.get('error'))[:200]}")
                    time.sleep(3)
                    continue
                res = j["result"]
                self.calls += 1
                self.neurons += float((res.get("usage") or {}).get("neurons") or 0)
                choice = (res.get("choices") or [{}])[0]
                msg = choice.get("message") or {"role": "assistant", "content": res.get("response", "")}
                msg.pop("reasoning_content", None)
                return msg
        raise AIUnavailable("; ".join(errors)[-600:] or "no model answered")


def tool(name, description, props, required):
    return {"type": "function", "function": {"name": name, "description": description,
                                             "parameters": {"type": "object", "properties": props, "required": required}}}


def parse_args(call):
    a = call.get("function", {}).get("arguments") or {}
    if isinstance(a, str):
        try:
            a = json.loads(a)
        except ValueError:
            a = {}
    return a


def image_part(img, quality=80):
    b = io.BytesIO()
    img.convert("RGB").save(b, "JPEG", quality=quality)
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()}}


def font(size):
    try:
        return ImageFont.truetype(str(FONT), size)
    except OSError:
        return ImageFont.load_default()


def contact_sheet(clips):
    """The clips' thumbnails in a numbered grid (3 across), as one picture."""
    tw, th, cols = 400, 225, 3
    rows = (len(clips) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw + (cols + 1) * 8, rows * th + (rows + 1) * 8), (20, 20, 20))
    d = ImageDraw.Draw(sheet)
    for i, clip in enumerate(clips):
        try:
            im = Image.open(io.BytesIO(c.get(clip["thumb"]).content)).convert("RGB")
        except Exception:
            im = Image.new("RGB", (tw, th), (60, 60, 60))
        # crop to 16:9 so all cells line up
        w, h = im.size
        if w / h > 16 / 9:
            nw = int(h * 16 / 9)
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        else:
            nh = int(w * 9 / 16)
            im = im.crop((0, (h - nh) // 2, w, (h - nh) // 2 + nh))
        im = im.resize((tw, th))
        x, y = 8 + (i % cols) * (tw + 8), 8 + (i // cols) * (th + 8)
        sheet.paste(im, (x, y))
        d.rectangle((x, y, x + 54, y + 54), fill=(255, 215, 0))
        d.text((x + 27, y + 27), str(i + 1), fill=(0, 0, 0), font=font(40), anchor="mm")
    return sheet


DIRECTOR_TOOLS = [
    tool("search_videos", "Search the stock video library. You will then see up to 6 matching clips as a numbered picture.",
         {"query": {"type": "string", "description": "2 to 4 English words, e.g. 'rain forest mist' or 'starry night sky'"}},
         ["query"]),
    tool("choose_video", "Choose one clip from the LAST picture you were shown. This is your final decision.",
         {"number": {"type": "integer", "description": "the clip's number in the last picture"},
          "reason": {"type": "string", "description": "one short sentence: why this scene fits these verses"}},
         ["number", "reason"]),
]


def choose_background(job, segments, ideas, recent_scenes, avoid_ids, min_seconds, rng, rejected_note="", max_turns=8):
    """Run the director agent. Returns (clip, query, note). Raises AIUnavailable when the AI can't be used."""
    if not os.environ.get("PIXABAY_API_KEY", "").strip():
        raise AIUnavailable("the director needs PIXABAY_API_KEY")
    brain = Brain()
    meaning = "\n".join(f"({s['n']}) {s['en']}" if s["n"] else f"(Basmala) {s['en']}" for s in segments)
    system = ("You are the creative director of a channel of short Quran recitation videos. For each video you choose "
              "a real stock footage background whose mood and imagery match the meaning of the verses, then the bot "
              "puts the verse text over it. You work with tools: search, look at the results, and search again with "
              "different words if nothing fits well. Choose only a clip you have actually seen. Answer only by calling tools.\n\n"
              + RULES)
    user = (f"Video: {job['title_en']} {job['ref']} (theme: {job['theme']}), recited by {job['reciter']}, "
            f"{job['seconds']:.0f} seconds.\n\nMeaning of the verses (Sahih International translation):\n{meaning}\n\n"
            f"Recent videos used these scenes, so choose something different: {', '.join(recent_scenes) or 'none'}.\n"
            f"Search ideas that usually give good results (you may use others): {', '.join(rng.sample(ideas, min(8, len(ideas))))}.")
    if rejected_note:
        user += f"\n\nYour previous choice was rejected after the video was made: {rejected_note}. Choose a different clip."
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    shown, seen_ids, searches, nudges = [], set(avoid_ids), [], 0
    for turn in range(max_turns):
        msg = brain.chat(messages, DIRECTOR_TOOLS)
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls} if calls
                        else {"role": "assistant", "content": msg.get("content") or ""})
        if not calls:
            nudges += 1
            if nudges > 2:
                break
            messages.append({"role": "user", "content": "Please answer by calling search_videos or choose_video."})
            continue
        picture = None
        for call in calls[:1]:  # one action per turn keeps the conversation simple
            name, args = call.get("function", {}).get("name"), parse_args(call)
            cid = call.get("id") or f"call_{turn}"
            if name == "choose_video":
                n = args.get("number")
                if isinstance(n, str) and n.strip().isdigit():
                    n = int(n)
                if shown and isinstance(n, int) and 1 <= n <= len(shown):
                    clip = shown[n - 1]
                    note = str(args.get("reason") or "").strip()[:300]
                    print(f"director: chose {clip['id']} from '{searches[-1]}' ({brain.calls} AI calls, {brain.neurons:.0f} units): {note}")
                    return clip, searches[-1], note
                result = "That number is not in the last picture. Search first, then choose a number you saw."
            elif name == "search_videos":
                q = " ".join(str(args.get("query") or "").split()[:5]).strip()
                pool = [x for x in c.pixabay_candidates(q, min_seconds, seen_ids)] if q else []
                if not pool:
                    result = f"No usable clips for '{q}'. Try other words."
                else:
                    top = pool[:18]
                    shown = rng.sample(top, min(6, len(top)))
                    searches.append(q)
                    lines = [f"{i + 1}: {x['duration']}s, tags: {x['tags']}" for i, x in enumerate(shown)]
                    result = f"Found {len(pool)} clips for '{q}'. Showing {len(shown)} in the next picture:\n" + "\n".join(lines)
                    picture = contact_sheet(shown)
                print(f"director: search '{q}' -> {len(pool)} clips")
            else:
                result = "Unknown tool. Use search_videos or choose_video."
            messages.append({"role": "tool", "tool_call_id": cid, "name": name or "", "content": result})
        if picture is not None:
            messages.append({"role": "user", "content": [
                {"type": "text", "text": "Here are the clips (numbered in yellow). Check them against the rules, then "
                                         "choose_video with the best one, or search_videos again."},
                image_part(picture)]})
        if turn == max_turns - 2:
            messages.append({"role": "user", "content": "Last step: choose_video now from the last picture."})
    raise AIUnavailable("the director did not choose a clip")


REVIEW_TOOLS = [
    tool("report", "Give your verdict on the video.",
         {"ok": {"type": "boolean", "description": "true if the video can be sent for approval"},
          "problem": {"type": "string", "description": "if not ok: what is wrong, in one sentence; else empty"},
          "summary": {"type": "string", "description": "one short sentence describing the background you see"}},
         ["ok", "problem", "summary"]),
]


def frames_strip(video, times, workdir):
    ims = []
    for i, t in enumerate(times):
        p = workdir / f"review_{i}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=360:640", str(p)], check=True)
        ims.append(Image.open(p).convert("RGB"))
    strip = Image.new("RGB", (len(ims) * 368 + 8, 656), (20, 20, 20))
    for i, im in enumerate(ims):
        strip.paste(im, (8 + i * 368, 8))
    return strip


def review_render(video, job, times, workdir):
    """Look at 3 frames of the finished video. Returns (ok, problem, summary)."""
    brain = Brain()
    total = job["seconds"]
    picks = [times[0][0] + 1.2, total * 0.5, max(0.5, total - 3.0)]
    strip = frames_strip(video, picks, workdir)
    system = ("You are the quality checker for short Quran recitation videos. Look carefully at the frames and judge "
              "the BACKGROUND footage and the readability of the text. You do not judge or change the Quran text itself. "
              "Answer only by calling the report tool.\n\n" + RULES)
    user = [{"type": "text", "text": (
        f"These are 3 frames (start, middle, end) of the video {job['title_en']} {job['ref']}. The background is a stock "
        f"clip found with the search '{job['scene']}'. Reject (ok=false) only for a clear problem: a person or part of "
        "a person, an animal or bird, a symbol of another religion, something indecent, a logo or watermark, a broken "
        "or glitchy picture, or white text that is hard to read because the background behind it is too bright. "
        "Small faraway things you are unsure about are fine.")}, image_part(strip)]
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    for _ in range(3):
        msg = brain.chat(messages, REVIEW_TOOLS, max_tokens=1200)
        for call in msg.get("tool_calls") or []:
            if call.get("function", {}).get("name") == "report":
                a = parse_args(call)
                ok = a.get("ok")
                ok = ok if isinstance(ok, bool) else str(ok).lower() == "true"
                print(f"review: ok={ok} problem={a.get('problem')!r} summary={a.get('summary')!r}")
                return ok, str(a.get("problem") or "").strip()[:300], str(a.get("summary") or "").strip()[:300]
        messages.append({"role": "assistant", "content": msg.get("content") or ""})
        messages.append({"role": "user", "content": "Please answer by calling the report tool."})
    raise AIUnavailable("the checker gave no verdict")
