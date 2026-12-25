"""Draws the Stories: pictures, silent videos for long adhkar, and recitation clips."""
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from . import base as b

CARD = Path(__file__).resolve().parent / "design" / "card.html"
MIN_SIZE = 50                       # smallest text size that is still easy to read on a phone
LIMIT = {"label": 3, "title": 3, "text": 4.5, "times": 3, "source": 4.5}   # least contrast with the background


class DesignProblem(Exception):
    pass


def browser_path():
    for p in (os.environ.get("CHROME_PATH"), "/opt/pw-browsers/chromium", shutil.which("google-chrome"),
              shutil.which("chromium"), shutil.which("chromium-browser")):
        if p and Path(p).exists():
            return str(p)
    return None


@contextmanager
def studio():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=browser_path())
        try:
            page = browser.new_page(viewport={"width": 1080, "height": 1920})
            page.goto(CARD.as_uri())
            yield page
        finally:
            browser.close()


def check(info, what):
    low = {k: v for k, v in info["contrast"].items() if v < LIMIT[k]}
    if low:
        raise DesignProblem(f"{what}: text is hard to read on the background {low}")
    if info["size"] < MIN_SIZE:
        raise DesignProblem(f"{what}: the text is too long for one Story")
    if info["top"] < 280 or info["bottom"] > 1310 or info["left"] < 90 or info["right"] > 990:
        raise DesignProblem(f"{what}: text leaves the safe area {info}")
    if not info["fonts"]:
        raise DesignProblem(f"{what}: the Arabic font did not load")


def spec(story, entry, **more):
    return {"scene": story["scene"], "colours": story["colours"], "seed": story["seed"], "title": story["title"],
            "label": story.get("label", ""), "basmala": entry.get("basmala", ""), "text": entry.get("text", ""),
            "times": entry.get("times", ""), "source": entry["source"], "quran": entry["kind"] != "hadith", **more}


def shoot(page, s, path, what):
    info = page.evaluate("s => draw(s)", s)
    check(info, what)
    page.screenshot(path=str(path), omit_background=True)
    return path


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


ENCODE = ["-c:v", "libx264", "-preset", "medium", "-crf", "19", "-maxrate", "8M", "-bufsize", "16M", "-pix_fmt", "yuv420p",
          "-r", "30", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-movflags", "+faststart"]


def is_long(entry, cfg):
    words = [w for w in f"{entry.get('basmala', '')} {entry.get('text', '')}".split() if not w.startswith("\u06dd")]
    return len(words) > cfg["picture_max_words"]


def make(page, story, entry, cfg, folder):
    """→ the finished file (.png or .mp4)."""
    folder.mkdir(parents=True, exist_ok=True)
    name = folder / story["id"]
    if entry["kind"] == "clip":
        return recitation(page, story, entry, cfg, folder)
    png = shoot(page, spec(story, entry), name.with_suffix(".png"), story["id"])
    if not is_long(entry, cfg):
        return png
    out, secs = name.with_suffix(".mp4"), cfg["silent_video_seconds"]
    ensure_ffmpeg()
    ffmpeg("-i", png, "-f", "lavfi", "-t", secs, "-i",
           "anullsrc=r=44100:cl=stereo", "-vf", f"loop=-1:1,fps=30,trim=duration={secs},setpts=PTS-STARTPTS",
           "-t", secs, *ENCODE, out)
    return out


def ensure_ffmpeg():
    import make_video
    make_video.ensure_tools()


def recitation(page, story, entry, cfg, folder):
    """Complete verses only: one recording per verse, joined in order, with the same verse on screen."""
    ensure_ffmpeg()
    import render as quran_render   # the Quran bot's own audio code
    work = folder / f"{story['id']}_parts"
    work.mkdir(parents=True, exist_ok=True)
    pages = ([{"file": "001001", "quran_text": entry["basmala"]}] if entry["basmala"] else []) + [
        {"file": f"{entry['surah']:03d}{v['n']:03d}",
         "quran_text": f"{v['ar']} \u06dd{quran_render.ar_digits(v['n'])}"} for v in entry["verses"]]
    mp3s = [b.c.download(f"https://everyayah.com/data/{entry['reciter']}/{p['file']}.mp3", work / f"{p['file']}.mp3")
            for p in pages]
    times, total = quran_render.build_audio(mp3s, work / "audio.wav")
    if total > cfg["clip_max_seconds"]:
        raise DesignProblem(f"the recitation is {total:.0f} seconds, over the limit")
    base = dict(entry, text="", basmala="", source=f"{entry['source']} · بصوت القارئ {entry['reciter_ar']}")
    back = shoot(page, spec(story, base, layer="back"), work / "back.png", story["id"])
    cards = [shoot(page, spec(story, dict(base, text=p["quran_text"]), layer="text"), work / f"card{i}.png", story["id"])
             for i, p in enumerate(pages)]
    # each still is decoded once and only drawn while it is on screen, which keeps this quick
    fade, inputs = 0.35, ["-i", back]
    chain, last = [f"[0:v]loop=-1:1,fps=30,trim=duration={total:.2f},setpts=PTS-STARTPTS[bg]"], "bg"
    starts = [0.0] + [s - fade for s, _ in times[1:]]
    for i, card in enumerate(cards):
        inputs += ["-i", card]
        length = (starts[i + 1] if i + 1 < len(cards) else total) - starts[i]
        fades = ("" if i == 0 else f"fade=in:st=0:d={fade}:alpha=1,") + (
            "" if i + 1 == len(cards) else f"fade=out:st={length - fade:.3f}:d={fade}:alpha=1,")
        chain.append(f"[{i + 1}:v]format=rgba,loop=-1:1,fps=30,trim=duration={length:.3f},setpts=PTS-STARTPTS,"
                     f"{fades}setpts=PTS+{starts[i]:.3f}/TB[k{i}]")
        chain.append(f"[{last}][k{i}]overlay=eof_action=pass[v{i}]")
        last = f"v{i}"
    out = folder / f"{story['id']}.mp4"
    ffmpeg(*inputs, "-i", work / "audio.wav", "-filter_complex", ";".join(chain), "-map", f"[{last}]", "-map",
           f"{len(cards) + 1}:a", "-t", f"{total:.2f}", *ENCODE, out)
    return out


def make_safely(page, story, entry, cfg, folder, looks):
    """Tries other colours, then other scenes, before giving up on a Story."""
    scenes, colours = looks
    options = [(story["scene"], story["colours"])] + [(s, k) for s in [story["scene"], *scenes] for k in colours]
    problem = None
    for scene, colour in dict.fromkeys(options):
        story["scene"], story["colours"] = scene, colour
        try:
            return make(page, story, entry, cfg, folder)
        except DesignProblem as e:
            problem = e
            print("design problem, trying another:", e)
            if "too long" in str(e) or "seconds" in str(e):
                break
    raise problem
