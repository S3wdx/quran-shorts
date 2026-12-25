"""Render a vertical (1080x1920) recitation video over real stock footage.

Text is drawn with Pillow (libraqm shaping) into transparent PNG cards; ffmpeg lays them over the
footage with fades, in time with the recitation.
"""
import json
import math
import subprocess
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
W, H, FPS = 1080, 1920, 30
LEAD, TAIL, FADE = 1.0, 1.8, 0.35
FONT_AR = str(ROOT / "fonts" / "AmiriQuran.ttf")
FONT_EN = str(ROOT / "fonts" / "Amiri-Latin.ttf")
FONT_EN_B = str(ROOT / "fonts" / "Amiri-Latin-Bold.ttf")
RTL = {"direction": "rtl", "language": "ar"}

# area for the verse (Arabic), the translation below it, and the header
AR_BOX = (125, 560, W - 125, 1180)       # left, top, right, bottom
EN_BOX = (135, 1210, W - 135, 1520)
MAX_AR_LINES = 4

LOOKS = {
    "natural": "eq=brightness=-0.05:saturation=1.05",
    "warm": "colorbalance=rs=0.07:gs=0.02:bs=-0.07,eq=brightness=-0.05",
    "cool": "colorbalance=rs=-0.05:bs=0.07,eq=brightness=-0.06",
    "moody": "eq=brightness=-0.08:contrast=1.08:saturation=0.8",
    "golden": "colorbalance=rm=0.08:gm=0.03:bm=-0.08,eq=saturation=1.1:brightness=-0.05",
    "soft": "eq=brightness=-0.03:contrast=0.92:saturation=0.9",
}
ACCENTS = [(255, 226, 160), (235, 245, 255), (210, 240, 215), (255, 214, 190), (230, 220, 255)]


def font(path, size, ar=False):
    return ImageFont.truetype(path, size, layout_engine=ImageFont.Layout.RAQM if ar else ImageFont.Layout.BASIC)


def ar_digits(n):
    return "".join("٠١٢٣٤٥٦٧٨٩"[int(c)] for c in str(n))


# The Quran text source writes the Mushaf's two special kinds of tanween as "tanween + small meem". This font has the
# real shapes and would otherwise draw a meem that the printed Mushaf does not have. Drawing only: the text itself stays.
TANWEEN = [("\u064B\u06ED", "\u08F0"), ("\u064C\u06ED", "\u08F1"), ("\u064D\u06E2", "\u08F2"),   # open tanween
           ("\u064B\u06E2", "\u064E\u06E2"), ("\u064C\u06E2", "\u064F\u06E2"), ("\u064D\u06ED", "\u0650\u06ED")]  # before ب


def mushaf_marks(text):
    for stored, drawn in TANWEEN:
        text = text.replace(stored, drawn)
    return text


def wrap(text, f, maxw, **kw):
    lines, cur = [], ""
    for w in text.split():
        trial = (cur + " " + w).strip()
        if not cur or f.getlength(trial, **kw) <= maxw:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def shadowed(img, radius=10, strength=210):
    """Put a soft dark glow behind the text so it reads on any footage."""
    a = img.getchannel("A").filter(ImageFilter.GaussianBlur(radius))
    a = a.point(lambda v: min(255, v * strength // 140))
    sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sh.putalpha(a)
    return Image.alpha_composite(sh, img)


def save_card(img, path):
    """Crop to the visible part so ffmpeg overlays a small image; return the position."""
    box = img.getchannel("A").getbbox() or (0, 0, 2, 2)
    img.crop(box).save(path)
    return box[0], box[1]


# ---------- audio ----------
def wav_seconds(path):
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def to_wav(src, dst):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-ac", "2", "-ar", "44100",
                    "-sample_fmt", "s16", str(dst)], check=True)
    return dst


def build_audio(mp3s, out_wav, gap=0.25):
    """Join the verse recordings with silence around them; return (start, end) of each verse."""
    wavs = [to_wav(m, Path(m).with_suffix(".wav")) for m in mp3s]
    times, t = [], LEAD
    with wave.open(str(out_wav), "wb") as out:
        out.setnchannels(2); out.setsampwidth(2); out.setframerate(44100)
        silence = lambda s: b"\0" * (int(44100 * s) * 4)
        out.writeframes(silence(LEAD))
        for i, w in enumerate(wavs):
            with wave.open(str(w)) as r:
                out.writeframes(r.readframes(r.getnframes()))
            d = wav_seconds(w)
            times.append((t, t + d))
            t += d
            if i < len(wavs) - 1:
                out.writeframes(silence(gap)); t += gap
        out.writeframes(silence(TAIL))
    return times, t + TAIL


# ---------- text cards ----------
def static_card(title_ar, subtitle, reciter, accent):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.text((W / 2, 285), title_ar, font=font(FONT_AR, 78, True), fill=accent + (255,), anchor="mm", **RTL)
    d.text((W / 2, 420), subtitle, font=font(FONT_EN_B, 36), fill=(255, 255, 255, 235), anchor="mm")
    d.line([(W / 2 - 90, 468), (W / 2 + 90, 468)], fill=accent + (200,), width=2)
    d.text((W / 2, 510), reciter, font=font(FONT_EN, 32), fill=(255, 255, 255, 215), anchor="mm")
    return shadowed(img)


def ar_pages(text, n):
    """Split a verse into pages of at most MAX_AR_LINES lines, picking the biggest size that looks good."""
    marker = f" \u06DD{ar_digits(n)}" if n else ""
    text = mushaf_marks(text)
    maxw = AR_BOX[2] - AR_BOX[0]
    for size in (86, 78, 70):
        f = font(FONT_AR, size, True)
        lines = wrap(text + marker, f, maxw, **RTL)
        if len(lines) <= MAX_AR_LINES or size == 70:
            break
    pages = max(1, math.ceil(len(lines) / MAX_AR_LINES))
    per = math.ceil(len(lines) / pages)
    return f, size, [lines[i:i + per] for i in range(0, len(lines), per)]


def ar_card(lines, f, size, color):
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    lh = int(size * 1.95)
    cy = (AR_BOX[1] + AR_BOX[3]) / 2
    y = cy - lh * (len(lines) - 1) / 2
    for ln in lines:
        d.text((W / 2, y), ln, font=f, fill=color + (255,), anchor="mm", **RTL)
        y += lh
    return shadowed(img)


def en_card(text):
    maxw, maxh = EN_BOX[2] - EN_BOX[0], EN_BOX[3] - EN_BOX[1]
    for size in (42, 38, 34, 31, 28, 26):
        f = font(FONT_EN, size)
        lines = wrap(text, f, maxw)
        lh = int(size * 1.32)
        if len(lines) * lh <= maxh:
            break
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    y = EN_BOX[1] + lh / 2
    for ln in lines:
        d.text((W / 2, y), ln, font=f, fill=(240, 240, 232, 245), anchor="mm")
        y += lh
    return shadowed(img, radius=7)


def readability_shade():
    """A soft dark band behind the text area (drawn once, overlaid for the whole video)."""
    img = Image.new("L", (1, H))
    for y in range(H):
        c = 0.5 * math.exp(-((y - 900) / 700) ** 2) + 0.25 * math.exp(-((y - 380) / 260) ** 2)
        img.putpixel((0, y), int(255 * min(c, 0.62)))
    a = img.resize((W, H))
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    out.putalpha(a)
    return out


# ---------- main render ----------
def render(job, segments, times, audio_wav, total, bg_video, out_mp4, preview_mp4, workdir, rng):
    """segments: [{"n", "ar", "en"}] aligned with times [(start, end)]."""
    workdir = Path(workdir)
    accent = rng.choice(ACCENTS)
    look_name = rng.choice(list(LOOKS))
    cards = []  # (png, x, y, start, end)

    def add(img, name, start, end):
        p = workdir / f"{name}.png"
        x, y = save_card(img, p)
        cards.append((p, x, y, start, end))

    add(readability_shade(), "shade", 0, total)
    add(static_card(job["title_ar"], job["subtitle"], job["reciter"], accent), "header", 0, total)
    for i, (seg, (s, e)) in enumerate(zip(segments, times)):
        f, size, pages = ar_pages(seg["ar"], seg["n"])
        weights = [sum(len(l) for l in pg) for pg in pages]
        t = s
        for j, (pg, wgt) in enumerate(zip(pages, weights)):
            pe = e if j == len(pages) - 1 else t + (e - s) * wgt / sum(weights)
            add(ar_card(pg, f, size, (255, 255, 255)), f"ar{i}_{j}", t, pe)
            t = pe
        add(en_card(seg["en"]), f"en{i}", s, e)

    # background: cover 1080x1920, slow drift, colour look, gentle vignette
    zoom = 1.12
    sw, sh = int(W * zoom) // 2 * 2, int(H * zoom) // 2 * 2
    dx, dy = rng.choice([(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1)])
    xexpr = f"(iw-ow)/2+{dx}*(iw-ow)/2*(2*t/{total:.2f}-1)"
    yexpr = f"(ih-oh)/2+{dy}*(ih-oh)/2*(2*t/{total:.2f}-1)"
    bg = (f"[0:v]scale={sw}:{sh}:force_original_aspect_ratio=increase,crop={sw}:{sh},fps={FPS},"
          f"crop={W}:{H}:x='{xexpr}':y='{yexpr}',{LOOKS[look_name]},vignette=PI/5,format=yuv420p[b0]")
    inputs = ["-stream_loop", "-1", "-i", str(bg_video), "-i", str(audio_wav)]
    chains, last = [bg], "b0"
    for k, (p, x, y, s, e) in enumerate(cards):
        idx = k + 2
        inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{total:.2f}", "-i", str(p)]
        fin, fout = max(0.0, s - FADE), e
        # cards that start at 0 (shade, header) are fully shown from the very first frame
        fade_in = "" if s == 0 else f"fade=t=in:st={fin:.2f}:d={FADE}:alpha=1,"
        chains.append(f"[{idx}:v]format=rgba,{fade_in}fade=t=out:st={fout:.2f}:d={FADE}:alpha=1[c{k}]")
        chains.append(f"[{last}][c{k}]overlay={x}:{y}:enable='between(t,{fin:.2f},{fout + FADE:.2f})'[b{k + 1}]")
        last = f"b{k + 1}"
    # no fade from black at the start: the first frame (and any cover) shows the scene and the surah name
    chains.append(f"[{last}]fade=t=out:st={total - 1:.2f}:d=1[v]")
    script = workdir / "filter.txt"
    script.write_text(";\n".join(chains))
    cmd = ["ffmpeg", "-loglevel", "error", "-y", *inputs, "-filter_complex_script", str(script),
           "-map", "[v]", "-map", "1:a", "-t", f"{total:.2f}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-maxrate", "8M", "-bufsize", "16M",
           "-pix_fmt", "yuv420p", "-r", str(FPS),
           "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-movflags", "+faststart", str(out_mp4)]
    subprocess.run(cmd, check=True)
    # small copy for Telegram (bots can send up to 50 MB)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(out_mp4), "-vf", "scale=720:1280",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "27", "-maxrate", "2.5M", "-bufsize", "5M",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(preview_mp4)], check=True)
    return {"look": look_name}
