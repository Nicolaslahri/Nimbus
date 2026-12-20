"""Captions skill: speech to words to captions in Premiere.

  1. each clip's source range is transcribed with video.transcribe (local whisper, cached) and the words are
     mapped to timeline time (in/out points and speed respected);
  2. either a native caption track is built from an .srt (editable in Premiere's Text panel), or
  3. styled burned-in captions are drawn with ffmpeg/libass on a transparent background (ProRes 4444, else
     qtrle), imported into the "Nimbus Graphics" bin and laid on a free top video track.

Pure logic (mapping words, grouping, keyword picking, face-aware position, ASS/SRT text, chunking) is at the top
and is unit-tested without Premiere; the handlers at the bottom drive Premiere through ctx.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile

import video
from . import hinglish, srtloop
from .core import NeedsApproval, SkillError, command, tool, track as parse_track

BIN = "Nimbus Graphics"
PREFIX = "nimbus-captions-"          # every overlay file we make starts like this, so we can find and remove it
# language words -> mode: "" plain whisper auto-detect, "en", "hi", "hinglish" (see hinglish.py). "hinglish" is no longer
# auto-detect: it asks whisper for Hindi with a Roman-script prompt and writes Roman letters (or Devanagari on request).
LANGS = {"": "", "auto": "", "hinglish": "hinglish", "mixed": "hinglish", "en": "en", "english": "en", "hi": "hi", "hindi": "hi"}

# ---- caption looks. Colours are ASS &HAABBGGRR. active = the word being said, keyword = highlighted words.
STYLES = {
    "white":    dict(primary="&H00FFFFFF", outline="&H00000000", back="&H80000000", border=1, bold=True, active=None, keyword="&H0000E5FF", caps=False, scale=1.0),
    "yellow":   dict(primary="&H0000E5FF", outline="&H00000000", back="&H80000000", border=1, bold=True, active=None, keyword="&H00FFFFFF", caps=False, scale=1.0),
    "box":      dict(primary="&H00FFFFFF", outline="&H99000000", back="&H99000000", border=3, bold=True, active=None, keyword="&H0000E5FF", caps=False, scale=0.9),
    "bold":     dict(primary="&H00FFFFFF", outline="&H00000000", back="&H00000000", border=1, bold=True, active="&H0055FF55", keyword="&H0055FF55", caps=True, scale=1.15),
    "hormozi":  dict(primary="&H00FFFFFF", outline="&H00000000", back="&H00000000", border=1, bold=True, active="&H0000E5FF", keyword="&H0000E5FF", caps=True, scale=1.25),
    "soft":     dict(primary="&H00F0F0F0", outline="&H40000000", back="&H00000000", border=1, bold=False, active=None, keyword="&H0099E6FF", caps=False, scale=0.85),
}
STOP = set("""a an the and or but if so to of in on at for with from by as is are was were be been am do does did have has had
i you he she it we they me him her us them my your his its our their this that these those there here not no yes
just very really so too also then than what which who how when where why can could would should will shall may
might must like about into over out up down off again more most some any all each every than gonna wanna""".split())


# ================================================================ words: clean, map to the timeline

def clean_words(words: list[dict]) -> list[dict]:
    """Whisper words as {w, s, e} with no stray spaces, no empty words and ends after starts."""
    out = []
    for x in words or []:
        w = str(x.get("w", "")).strip()
        if not w:
            continue
        s = float(x["s"])
        e = max(float(x["e"]), s + 0.02)
        out.append({"w": w, "s": s, "e": e})
    return out


def clip_speed(clip: dict) -> float:
    """Source seconds per timeline second. Derived from the in/out/start/end of the clip when they disagree with
    the reported speed (retimed or reversed clips), so mapped words always land inside the clip."""
    span = float(clip["end"]) - float(clip["start"])
    src = float(clip.get("outPoint", 0)) - float(clip.get("inPoint", 0))
    if span > 1e-6 and src > 1e-6:
        return src / span
    sp = abs(float(clip.get("speed") or 1.0))
    return sp if sp > 1e-6 else 1.0


def map_words(words: list[dict], clip: dict) -> list[dict]:
    """Transcript words (source file time) -> words in timeline time for one clip. A word belongs to the clip
    when its middle is inside the clip's source range, so a word cut in half is kept once, by one clip."""
    s_in, s_out = float(clip.get("inPoint", 0)), float(clip.get("outPoint", 0))
    t0, t1 = float(clip["start"]), float(clip["end"])
    sp = clip_speed(clip)
    out = []
    for w in words:
        mid = (w["s"] + w["e"]) / 2
        if mid < s_in or mid >= s_out:
            continue
        a = t0 + (max(w["s"], s_in) - s_in) / sp
        b = t0 + (min(w["e"], s_out) - s_in) / sp
        a, b = max(t0, min(a, t1)), max(t0, min(b, t1))
        if b - a < 0.02:
            b = min(t1, a + 0.02)
        out.append({"w": w["w"], "s": round(a, 4), "e": round(b, 4)})
    return out


def merge_clip_words(parts: list[list[dict]]) -> list[dict]:
    """All clips' words in time order; a word repeated within 0.15 s (same speech on two tracks) is kept once."""
    allw = sorted((w for p in parts for w in p), key=lambda w: (w["s"], w["e"]))
    out: list[dict] = []
    for w in allw:
        if out and out[-1]["w"].lower() == w["w"].lower() and abs(out[-1]["s"] - w["s"]) < 0.15:
            continue
        out.append(w)
    return out


# ================================================================ phrases, keywords

def group_words(words: list[dict], max_words: int = 3, max_chars: int = 22, pause: float = 0.45, max_dur: float = 0.0) -> list[list[dict]]:
    """Short phrases: break on pauses, sentence ends, commas (after two words), length and (optional) duration."""
    out, cur = [], []
    for w in words:
        if cur:
            joined = len(" ".join(x["w"] for x in cur)) + 1 + len(w["w"])
            last = cur[-1]["w"]
            if (len(cur) >= max_words or joined > max_chars or w["s"] - cur[-1]["e"] > pause
                    or re.search(r"[.?!…]$", last) or (len(cur) >= 2 and re.search(r"[,;:]$", last))
                    or (max_dur and w["e"] - cur[0]["s"] > max_dur)):
                out.append(cur)
                cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def phrase_windows(phrases: list[list[dict]], hold: float = 0.3, min_len: float = 0.35) -> list[tuple[float, float]]:
    """When each phrase is on screen: from its first word to a short hold after its last, never over the next."""
    wins = []
    for i, p in enumerate(phrases):
        s = p[0]["s"]
        e = max(p[-1]["e"] + hold, s + min_len)
        if i + 1 < len(phrases):
            e = min(e, phrases[i + 1][0]["s"])
        wins.append((s, max(e, s + 0.05)))
    return wins


def norm_word(w: str) -> str:
    return re.sub(r"^[^\w$%]+|[^\w$%]+$", "", w.lower())


def parse_keywords(v) -> set[str]:
    """'refund, free trial' or a list -> {'refund', 'free', 'trial'} (single words, lower case)."""
    if not v:
        return set()
    parts = v if isinstance(v, (list, tuple, set)) else re.split(r"[,;\n]", str(v))
    out = set()
    for p in parts:
        for w in str(p).split():
            n = norm_word(w)
            if n:
                out.add(n)
    return out


def keyword_flags(phrase: list[dict], keywords: set[str], auto: bool = False) -> list[bool]:
    """Which words of a phrase to highlight: the given keywords, plus (auto) numbers/prices and, when nothing else
    qualifies, the longest meaningful word."""
    flags = []
    for w in phrase:
        n = norm_word(w["w"])
        flags.append(n in keywords or (auto and bool(re.search(r"\d", w["w"]))))
    if auto and not any(flags):
        best, size = -1, 5
        for i, w in enumerate(phrase):
            n = norm_word(w["w"])
            if n and n not in STOP and len(n) > size:
                best, size = i, len(n)
        if best >= 0:
            flags[best] = True
    return flags


# ================================================================ where to put the text (away from faces)

def _num01(v, default):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f


def face_box(face: dict | None, width: int = 1920, height: int = 1080) -> dict | None:
    """{x, y, w, h} in 0..1 of the frame (centre and size). Values above 1 are read as pixels."""
    if not face:
        return None
    x, y = _num01(face.get("x"), None), _num01(face.get("y"), None)
    if x is None or y is None:
        return None
    w, h = _num01(face.get("w"), 0.3), _num01(face.get("h"), 0.4)
    if x > 1 or y > 1:
        x, y, w, h = x / width, y / height, (w / width if w > 1 else w), (h / height if h > 1 else h)
    clamp = lambda v: max(0.0, min(1.0, v))  # noqa: E731
    return {"x": clamp(x), "y": clamp(y), "w": clamp(w), "h": clamp(h)}


def choose_position(width: int, height: int, preferred: str = "bottom", face: dict | None = None,
                    lines: int = 2, size_px: float = 0.0) -> dict:
    """Vertical centre of the captions as a fraction of the frame. Starts from the wanted band (bottom/middle/top)
    and moves to the band that does not cover the face when one is given. Returns {x, y, band, moved, overlap}."""
    vertical = height > width
    half = (lines * (size_px or min(width, height) * 0.07) * 0.62) / height
    centres = {"bottom": 0.70 if vertical else 0.86, "middle": 0.5, "top": 0.16 if vertical else 0.12}
    pref = {"center": "middle", "centre": "middle", "lower": "bottom", "lower third": "bottom", "upper": "top"}.get(
        (preferred or "bottom").lower(), (preferred or "bottom").lower())
    if pref not in centres:
        pref = "bottom"
    fb = face_box(face, width, height)
    lo_pad, hi_pad = 0.04 + half, 0.96 - half

    def place(name):
        return max(lo_pad, min(hi_pad, centres[name]))

    def overlap(name):
        if not fb:
            return 0.0
        yc = place(name)
        a0, a1 = yc - half, yc + half
        b0, b1 = fb["y"] - fb["h"] / 2 - 0.03, fb["y"] + fb["h"] / 2 + 0.03
        return max(0.0, min(a1, b1) - max(a0, b0))

    order = [pref] + [n for n in ("bottom", "top", "middle") if n != pref]
    best = min(order, key=lambda n: (round(overlap(n), 4), order.index(n)))
    return {"x": 0.5, "y": round(place(best), 4), "band": best, "moved": best != pref, "overlap": round(overlap(best), 4)}


# ================================================================ ASS (styled burn-in) and SRT text

def _ass_time(s: float) -> str:
    cs = int(round(max(0.0, s) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_text(t: str) -> str:
    return t.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _tag_colour(c: str) -> str:
    """&H00BBGGRR (style form) -> {\\c&HBBGGRR&} (override form)."""
    return "\\c&H" + c[4:10] + "&"


def font_size(width: int, height: int, style: str, mode: str, mult: float = 1.0) -> int:
    base = min(width, height) * (0.085 if height > width else 0.062)
    scale = STYLES.get(style, STYLES["yellow"])["scale"] * (1.35 if mode == "word" else 1.0)
    return max(12, int(round(base * scale * max(0.3, min(3.0, mult)))))


def build_ass(phrases: list[list[dict]], width: int, height: int, style: str = "yellow", mode: str = "phrase",
              caps: bool | None = None, font: str = "", size: float = 1.0, keywords: set[str] | None = None,
              auto_keywords: bool = False, pos: dict | None = None, offset: float = 0.0, active_word: bool | None = None) -> str:
    """An .ass file for one overlay. Times are timeline seconds minus offset (the overlay starts at offset).
    mode: phrase (a few words together), word (one word at a time, pops in)."""
    st = STYLES.get(style) or STYLES["yellow"]
    px = font_size(width, height, style if style in STYLES else "yellow", mode, size)
    caps = st["caps"] if caps is None else bool(caps)
    pos = pos or {"x": 0.5, "y": 0.80 if width >= height else 0.70}
    if active_word is None:
        active_word = bool(st["active"]) and mode == "phrase"
    font = font or ("Arial Black" if video.WIN else "Helvetica Neue" if video.MAC else "DejaVu Sans")
    outline = max(2, px // 12) if st["border"] == 1 else max(6, px // 5)
    side = int(width * 0.06)
    head = f"""[Script Info]
ScriptType: v4.00+
YCbCr Matrix: None
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{px},{st['primary']},&H000000FF,{st['outline']},{st['back']},{-1 if st['bold'] else 0},0,0,0,100,100,0,0,{st['border']},{outline},{2 if st['border'] == 1 else 0},5,{side},{side},10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    where = "{\\an5\\pos(%d,%d)}" % (round(pos["x"] * width), round(pos["y"] * height))
    tx = (lambda s: s.upper()) if caps else (lambda s: s)
    kws = keywords or set()
    lines = []
    wins = phrase_windows(phrases)

    def dialogue(a, b, text):
        return f"Dialogue: 0,{_ass_time(a - offset)},{_ass_time(max(b, a + 0.04) - offset)},Cap,,0,0,0,,{where}{text}"

    if mode == "word":
        for p, (ws, we) in zip(phrases, wins):
            flags = keyword_flags(p, kws, auto_keywords)
            for i, w in enumerate(p):
                end = p[i + 1]["s"] if i + 1 < len(p) else we
                end = max(end, min(w["e"] + 0.2, we))
                col = _tag_colour(st["keyword"]) if flags[i] else ""
                pop = "{\\fscx118\\fscy118\\t(0,90,\\fscx100\\fscy100)%s}" % col
                lines.append(dialogue(w["s"], end, pop + _ass_text(tx(w["w"]))))
        return head + "\n".join(lines) + "\n"

    for p, (ws, we) in zip(phrases, wins):
        flags = keyword_flags(p, kws, auto_keywords)
        base = _tag_colour(st["primary"])
        steps = range(len(p)) if active_word else [None]
        for i in steps:
            parts = []
            for k, w in enumerate(p):
                text = _ass_text(tx(w["w"]))
                if i is not None and k == i and st["active"]:
                    parts.append("{%s}%s{%s}" % (_tag_colour(st["active"]), text, base))
                elif flags[k]:
                    parts.append("{%s}%s{%s}" % (_tag_colour(st["keyword"]), text, base))
                else:
                    parts.append(text)
            a = ws if i in (None, 0) else p[i]["s"]
            b = we if i in (None, len(p) - 1) else p[i + 1]["s"]
            lines.append(dialogue(a, b, " ".join(parts)))
    return head + "\n".join(lines) + "\n"


def _srt_time(s: float) -> str:
    ms = int(round(max(0.0, s) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _two_lines(text: str, limit: int = 42) -> str:
    if len(text) <= limit:
        return text
    words = text.split()
    best, gap = 1, 10 ** 9
    for i in range(1, len(words)):
        d = abs(len(" ".join(words[:i])) - len(" ".join(words[i:])))
        if d < gap:
            best, gap = i, d
    return " ".join(words[:best]) + "\n" + " ".join(words[best:])


def srt_cues(words: list[dict]) -> list[tuple[float, float, str]]:
    """Subtitle cues (start, end, text): up to two lines of 42 characters, 0.7 to 6 seconds on screen."""
    phrases = group_words(words, max_words=14, max_chars=80, pause=0.7, max_dur=6.0)
    cues = []
    for i, p in enumerate(phrases):
        s = p[0]["s"]
        e = max(p[-1]["e"] + 0.15, s + 0.7)
        if i + 1 < len(phrases):
            e = min(e, phrases[i + 1][0]["s"] - 0.02)
        cues.append((s, max(e, s + 0.1), _two_lines(" ".join(w["w"] for w in p))))
    return cues


def build_srt(words: list[dict]) -> str:
    return "\n".join(f"{n}\n{_srt_time(s)} --> {_srt_time(e)}\n{t}\n" for n, (s, e, t) in enumerate(srt_cues(words), 1))


# ================================================================ overlay chunks (one rendered file per burst of speech)

def chunk_phrases(phrases: list[list[dict]], fps: float, max_gap: float = 1.5, max_len: float = 90.0) -> list[dict]:
    """Split phrases into overlays: a new file after a pause longer than max_gap or when one would pass max_len.
    Each chunk: {start, end, phrases} with start/end on the frame grid."""
    fps = fps or 30.0
    wins = phrase_windows(phrases)
    chunks: list[dict] = []
    for p, (s, e) in zip(phrases, wins):
        if chunks and s - chunks[-1]["_end"] <= max_gap and e - chunks[-1]["_start"] <= max_len:
            chunks[-1]["phrases"].append(p)
            chunks[-1]["_end"] = e
        else:
            chunks.append({"_start": s, "_end": e, "phrases": [p]})
    out = []
    for c in chunks:
        a = math.floor(c["_start"] * fps + 1e-6) / fps
        b = math.ceil(c["_end"] * fps - 1e-6) / fps
        out.append({"start": round(a, 5), "end": round(max(b, a + 1 / fps), 5), "phrases": c["phrases"]})
    return out


def fps_arg(fps: float) -> str:
    """29.97 -> 30000/1001 so the overlay's frame grid matches the sequence exactly."""
    for n, d in ((24000, 1001), (30000, 1001), (60000, 1001), (120000, 1001)):
        if abs(fps - n / d) < 0.02:
            return f"{n}/{d}"
    return f"{fps:.5f}".rstrip("0").rstrip(".")


# ================================================================ files and rendering (ffmpeg)

def graphics_dir() -> str:
    d = os.environ.get("NIMBUS_GRAPHICS_DIR") or os.path.join(os.path.dirname(video._cache_dir()), "graphics")
    os.makedirs(d, exist_ok=True)
    return d


def transcribe_media(path: str, language: str, ctx, script: str | None = None) -> list[dict]:
    """Words of one media file in its own time (cached on disk). language is a mode: "", en, hi or hinglish; Hindi and
    Hinglish go through hinglish.py (Roman prompt, vocabulary, transliteration), the rest through video.transcribe."""
    cfg = hinglish.load_config()
    if hinglish.uses_custom(language, cfg["vocabulary"]):
        return clean_words(hinglish.transcribe(path, language, script, ctx.progress, ctx.stopped, cfg))
    return clean_words(video.transcribe(path, ctx.progress, ctx.stopped, language))


def overlay_name(ass_text: str, width: int, height: int, fps: float, duration: float, style: str) -> str:
    key = hashlib.sha1(f"{ass_text}|{width}x{height}|{fps_arg(fps)}|{duration:.4f}".encode()).hexdigest()[:10]
    return f"{PREFIX}{style}-{key}.mov"


def mask_ass(ass_text: str) -> str:
    """The same captions with every colour turned white (keeping each colour's transparency): drawn on black this
    is exactly the alpha channel of the captions. (ffmpeg's ass filter cannot write alpha by itself.)"""
    t = re.sub(r"\\c&H[0-9A-Fa-f]{6}&", r"\\c&HFFFFFF&", ass_text)
    return re.sub(r"&H([0-9A-Fa-f]{2})[0-9A-Fa-f]{6}", r"&H\1FFFFFF", t)


def overlay_args(ass_path: str, mask_path: str, width: int, height: int, fps: float, duration: float, out: str,
                 codec: str = "prores", font: str = "") -> list[str]:
    """ffmpeg arguments for a transparent caption overlay. The colour layer and a white-only mask layer are both
    drawn on black; the colour is un-premultiplied by the mask and the mask becomes the alpha channel."""
    fonts = ""
    if font.lower() == "anton":
        try:
            from media_tools import installed
            face = installed("anton")
            if face:
                fonts = ":fontsdir=" + video._filter_path(str(face.parent))
        except Exception:  # noqa: BLE001
            pass
    graph = (f"color=c=black:s={width}x{height}:r={fps_arg(fps)}:d={duration:.4f},format=rgb24,split[a][b];"
             f"[a]ass={video._filter_path(ass_path)}{fonts},format=gbrp[c];"
             f"[b]ass={video._filter_path(mask_path)}{fonts},format=gbrp,extractplanes=g[m0];"
             "[m0]split[m1][m2];[c][m1]unpremultiply[u];"
             "[u][m2]alphamerge,scale=out_color_matrix=bt709:flags=accurate_rnd+full_chroma_int,format=yuva444p10le[v]")
    codec_args = (["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "16"]
                  if codec == "prores" else ["-c:v", "qtrle", "-pix_fmt", "argb"])
    return ["-filter_complex", graph, "-map", "[v]", *codec_args, "-colorspace", "bt709", "-color_primaries", "bt709",
            "-color_trc", "bt709", "-an", out]


def render_overlay(ass_text: str, width: int, height: int, fps: float, duration: float, style: str, font: str = "",
                   progress=None, stopped=None) -> str:
    """Render one overlay .mov (transparent). Reuses an identical earlier render. Returns its path."""
    folder = graphics_dir()
    out = os.path.join(folder, overlay_name(ass_text, width, height, fps, duration, style))
    if os.path.isfile(out) and os.path.getsize(out) > 1000:
        return out
    ass, mask = out[:-4] + ".ass", out[:-4] + ".mask.ass"
    for path, text in ((ass, ass_text), (mask, mask_ass(ass_text))):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    last = None
    for codec in ("prores", "qtrle"):
        try:
            if os.path.exists(out):
                os.remove(out)
            video.ffmpeg(overlay_args(ass, mask, width, height, fps, duration, out, codec, font), duration, progress, stopped, "Drawing captions")
            if os.path.isfile(out) and os.path.getsize(out) > 1000:
                return out
        except video.VideoError as e:
            if str(e) == "stopped":
                raise
            last = e
    raise SkillError("could not draw the caption overlay: " + str(last or "empty output"))


# ================================================================ choosing clips and collecting words

def _is_ours(c: dict) -> bool:
    return str(c.get("name", "")).startswith(PREFIX)


def pick_clips(ctx, scope: str = "auto", track_name: str | None = None) -> tuple[list[dict], str]:
    """Clips to caption and a plain note on how they were chosen.
    auto: the selected clips, else everything on the lowest video track that has clips."""
    tl = ctx.timeline()
    scope = (scope or "auto").lower()
    video_tracks = tl["tracks"]["video"]
    audio_tracks = tl["tracks"]["audio"]

    def usable(c):
        return c.get("enabled", True) and c.get("mediaPath") and not _is_ours(c)

    if scope in ("auto", "selected"):
        sel = [c for c in ctx.selected("video") if usable(c)] or [c for c in ctx.selected("audio") if usable(c)]
        if sel:
            return sel, f"{len(sel)} selected clip{'s' if len(sel) != 1 else ''}"
        if scope == "selected":
            raise SkillError("select the clips to caption first")
    if scope == "track" or (track_name and scope in ("auto", "track")):
        t = parse_track(track_name or "v1") or ("video", 0)
        pool = (video_tracks if t[0] == "video" else audio_tracks)
        if t[1] >= len(pool):
            raise SkillError(f"there is no {t[0]} track {t[1] + 1}")
        clips = [dict(c, track=t[1], trackType=t[0]) for c in pool[t[1]]["clips"] if usable(c)]
        if not clips:
            raise SkillError(f"no clips on {pool[t[1]]['name']} to caption")
        return clips, pool[t[1]]["name"]
    if scope == "all":
        clips = [dict(c, track=t["index"], trackType="video") for t in video_tracks for c in t["clips"] if usable(c)]
        if not clips:
            raise SkillError("no clips on the timeline to caption")
        return clips, "all video clips"
    for t in video_tracks:
        clips = [dict(c, track=t["index"], trackType="video") for c in t["clips"] if usable(c)]
        if clips:
            return clips, f"{t['name']} (nothing was selected)"
    for t in audio_tracks:
        clips = [dict(c, track=t["index"], trackType="audio") for c in t["clips"] if usable(c)]
        if clips:
            return clips, f"{t['name']} (nothing was selected)"
    raise SkillError("no clips to caption: put footage on the timeline or select a clip")


def collect_words(ctx, clips: list[dict], language: str = "", script: str | None = None) -> tuple[list[dict], list[str]]:
    """Timeline-time words of the clips and plain notes for clips that could not be transcribed.
    A clip can carry its own language (clip["language"] or "clip_languages" in ~/.nimbus/captions.json)."""
    cache: dict[tuple, list[dict]] = {}
    parts, notes = [], []
    cfg = hinglish.load_config()
    for n, c in enumerate(clips, 1):
        path = c["mediaPath"]
        lang = hinglish.clip_mode(c, language, cfg)
        key = (path, lang)
        try:
            if key not in cache:
                ctx.progress(f"Listening to clip {n} of {len(clips)}…")
                cache[key] = transcribe_media(path, lang, ctx, script) if script else transcribe_media(path, lang, ctx)
        except (video.VideoError, OSError) as e:
            if str(e) == "stopped":
                raise SkillError("stopped")
            notes.append(f"{c.get('name', 'a clip')}: {e}")
            cache[key] = []
        parts.append(map_words(cache[key], c))
    return merge_clip_words(parts), notes


# ================================================================ small helpers

def _flag(v, default=False) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on", "y")
    return bool(v)


def _lang(v) -> str:
    key = str(v or "").strip().lower()
    if key not in LANGS:
        raise SkillError(f"language {v!r} is not one of en, hi, hinglish or auto")
    return LANGS[key]


def _script(v) -> str | None:
    """roman | devanagari, or None for the config default."""
    if not v:
        return None
    try:
        return hinglish.script_of(v)
    except ValueError as e:
        raise SkillError(str(e))


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _seq_size(tl: dict) -> tuple[int, int]:
    w, h = int(tl.get("width") or 0), int(tl.get("height") or 0)
    return (w, h) if w > 0 and h > 0 else (1920, 1080)


def overlays_in_range(tl: dict, a: float, b: float) -> list[dict]:
    """Our caption overlay clips that touch [a, b) on any video track."""
    out = []
    for t in tl["tracks"]["video"]:
        for c in t["clips"]:
            if _is_ours(c) and c["start"] < b - 1e-6 and c["end"] > a + 1e-6:
                out.append(dict(c, track=t["index"]))
    return out


def _words_or_fail(ctx, clips, language, note, script=None):
    words, notes = collect_words(ctx, clips, language, script)
    if not words:
        why = ("; ".join(notes) if notes else "no speech was heard")
        raise SkillError(f"no words to caption in {note}: {why}")
    return words, notes


# ================================================================ burned-in styled captions

def plan_burn(ctx, scope="auto", track_name=None, language="", style="yellow", mode="phrase", keywords=None,
              auto_keywords=False, position="bottom", face=None, caps=None, font="", size=1.0, max_words=None,
              script=None) -> dict:
    """Everything decided before rendering: words, phrases, position and overlay chunks. No changes made."""
    style = (style or "yellow").lower()
    if style not in STYLES:
        raise SkillError(f"style {style!r} is not one of: " + ", ".join(STYLES))
    mode = "word" if str(mode).lower().startswith("word") else "phrase"
    clips, note = pick_clips(ctx, scope, track_name)
    words, notes = _words_or_fail(ctx, clips, language, note, script)
    tl = ctx.timeline()
    width, height = _seq_size(tl)
    vertical = height > width
    mw = int(max_words) if max_words else (1 if mode == "word" else (3 if vertical else 4))
    phrases = group_words(words, max_words=max(1, mw), max_chars=22 if vertical else 32)
    px = font_size(width, height, style, mode, float(size or 1.0))
    pos = choose_position(width, height, position, face, lines=1 if mode == "word" else 2, size_px=px)
    kws = parse_keywords(keywords)
    chunks = chunk_phrases(phrases, ctx.fps)
    return {"clips": clips, "note": note, "notes": notes, "words": words, "phrases": phrases, "chunks": chunks,
            "pos": pos, "keywords": kws, "width": width, "height": height, "style": style, "mode": mode,
            "caps": caps, "font": font, "size": float(size or 1.0), "auto_keywords": bool(auto_keywords)}


def burn_captions(ctx, scope="auto", track_name=None, language="", style="yellow", mode="phrase", keywords=None,
                  auto_keywords=False, position="bottom", face=None, caps=None, font="", size=1.0, max_words=None,
                  replace=False, script=None) -> str:
    lang = _lang(language)
    plan = plan_burn(ctx, scope, track_name, lang, style, mode, keywords, auto_keywords, position, face, caps, font, size, max_words,
                     _script(script))
    chunks, w, h = plan["chunks"], plan["width"], plan["height"]
    first, last = chunks[0]["start"], chunks[-1]["end"]
    where = ("the " + plan["pos"]["band"] + " of the frame") + (" (moved away from the face)" if plan["pos"]["moved"] else "")
    how = "word by word" if plan["mode"] == "word" else "by phrase"
    summary = f"{_plural(len(plan['words']), 'word')} in {_plural(len(chunks), 'overlay')}, {plan['style']} style {how}, {where}"
    existing = overlays_in_range(ctx.timeline(), first, last)
    if existing and not (replace or ctx.approved):
        raise NeedsApproval(f"Replace {_plural(len(existing), 'caption overlay')} already on the timeline with new captions?",
                            [f"{c['name']} on V{c['track'] + 1} at {c['start']:.1f}s" for c in existing[:8]])
    # render everything first, so a failed render changes nothing on the timeline
    files = []
    for i, ch in enumerate(chunks, 1):
        ctx.progress(f"Drawing captions {i} of {len(chunks)}…")
        ass = build_ass(ch["phrases"], w, h, plan["style"], plan["mode"], plan["caps"], plan["font"], plan["size"],
                        plan["keywords"], plan["auto_keywords"], plan["pos"], offset=ch["start"])
        dur = round(ch["end"] - ch["start"], 5)
        try:
            path = render_overlay(ass, w, h, ctx.fps, dur, plan["style"], plan["font"], ctx.progress, ctx.stopped)
        except video.VideoError as e:
            raise SkillError(str(e))
        files.append({"path": path, "start": ch["start"], "end": ch["end"]})
    tl = ctx.timeline()
    span_tracks = [t["index"] for t in tl["tracks"]["video"] for c in t["clips"]
                   if not _is_ours(c) and c["start"] < last and c["end"] > first]
    track_from = (max(span_tracks) + 1) if span_tracks else 0
    with ctx.group("Add captions"):
        removed = 0
        if existing:
            r = ctx.change("nimbusCaptionsRemove", {"remove": True, "fromSec": first, "toSec": last}, undo_steps=max(1, len(existing)))
            removed = int(r.get("removed", 0))
            if removed < len(existing):
                raise SkillError(f"could not remove the old captions ({removed} of {len(existing)} removed); nothing new was added")
        res = ctx.change("nimbusCaptionsPlace", {"itemsJson": json.dumps(files), "binName": BIN, "trackFrom": track_from},
                         undo_steps=len(files) + 1, timeout=120)
    if not res.get("verified"):
        bad = [p for p in res.get("placed", []) if not p.get("verified")]
        raise SkillError(f"only {res.get('verifiedCount', 0)} of {len(files)} caption overlays landed on the timeline"
                         + (f": {bad[0].get('error')}" if bad else ""))
    # the words also go to the sequence's SRT, so "fix caption 14 to say ..." works on burned captions too
    try:
        srtloop.save_words(ctx, plan["words"])
        srtloop.remember(srtloop.sequence_name(ctx), "overlay", style=plan["style"], mode=plan["mode"], position=position or "bottom",
                         caps=plan["caps"], font=plan["font"], size=plan["size"], max_words=max_words,
                         keywords=sorted(plan["keywords"]), auto_keywords=plan["auto_keywords"], face=face)
    except OSError:
        pass
    msg = (f"Added {plan['style']} captions to {plan['note']}: {summary}, on {res.get('trackName', 'a new track')} "
           f"(files are in the {BIN} bin)")
    if removed:
        msg += f"; replaced {removed} old overlay{'s' if removed != 1 else ''}"
    if plan["notes"]:
        msg += ". Skipped: " + "; ".join(plan["notes"][:3])
    return msg + "."


# ================================================================ native caption track / SRT

def write_srt(ctx, words: list[dict], name: str = "captions") -> str:
    tl = ctx.timeline()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(tl.get("name", "sequence"))).strip("-") or "sequence"
    text = build_srt(words)
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    path = os.path.join(graphics_dir(), f"{slug}-{name}-{key}.srt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def track_captions(ctx, scope="auto", track_name=None, language="", script=None) -> str:
    """Transcribe, save the sequence's SRT (Videos/Nimbus/Captions/<sequence>.srt) and build the native caption track from it,
    replacing the previous Nimbus caption track. Later edits ("fix caption 14 to say ...") go through srtloop.py."""
    lang = _lang(language)
    clips, note = pick_clips(ctx, scope, track_name)
    words, notes = _words_or_fail(ctx, clips, lang, note, _script(script))
    path, cues = srtloop.save_words(ctx, words)
    res = srtloop.apply_native(ctx, path, cues, "Add caption track")
    if res is None:
        srtloop.remember(srtloop.sequence_name(ctx), "native")
        msg = (f"Saved {_plural(len(cues), 'caption')} for {note} to {path}, but this Premiere cannot build caption tracks from a "
               f"script: import the file yourself (File > Import), or ask for styled captions")
    elif res.get("verified"):
        msg = f"Added a caption track to {note}: {_plural(len(cues), 'caption')} from {_plural(len(words), 'word')}"
        if res.get("replaced", 0):
            msg += f" (replaced the previous Nimbus caption track)"
        if res.get("staleLeft", 0):
            msg += f" (an older Nimbus caption track could not be removed by script: delete it in Premiere so they do not double up)"
        elif res.get("tracksBefore", 0) > 0 and not res.get("replaced", 0):
            msg += (f" (there {'was' if res['tracksBefore'] == 1 else 'were'} already {res['tracksBefore']} caption "
                    f"track{'s' if res['tracksBefore'] != 1 else ''}; delete the old one in Premiere if it doubles up)")
        msg += f". Edit the text with 'fix caption 14 to say ...'; the file is {path}"
    else:
        msg = (f"Sent {_plural(len(cues), 'caption')} for {note} to Premiere as a caption track, but Premiere would not confirm it "
               f"(it could not count caption tracks). Check the timeline; the file is {path}")
    if notes:
        msg += ". Skipped: " + "; ".join(notes[:3])
    return msg + "."


def export_srt(ctx, scope="auto", track_name=None, language="", path=None, script=None) -> str:
    lang = _lang(language)
    clips, note = pick_clips(ctx, scope, track_name)
    words, notes = _words_or_fail(ctx, clips, lang, note, _script(script))
    text = build_srt(words)
    if path:
        out = os.path.abspath(os.path.expanduser(str(path)))
        if os.path.isdir(out):
            out = os.path.join(out, "captions.srt")
        if not out.lower().endswith(".srt"):
            out += ".srt"
        if os.path.exists(out):
            raise SkillError(f"{out} already exists; pick another name")
        with open(out, "x", encoding="utf-8") as f:
            f.write(text)
    else:
        out = write_srt(ctx, words, "export")
    return f"Saved {_plural(len(srt_cues(words)), 'caption')} for {note} to {out}."


def remove_captions(ctx, from_s=None, to_s=None) -> str:
    a = float(from_s) if from_s not in (None, "") else 0.0
    b = float(to_s) if to_s not in (None, "") else 1e9
    found = overlays_in_range(ctx.timeline(), a, b)
    if not found:
        return "No Nimbus caption overlays on the timeline. (Native caption tracks can only be deleted in Premiere.)"
    if not ctx.approved:
        raise NeedsApproval(f"Remove {_plural(len(found), 'caption overlay')} from the timeline?",
                            [f"{c['name']} on V{c['track'] + 1}, {c['start']:.1f}s to {c['end']:.1f}s" for c in found[:8]])
    with ctx.group("Remove captions"):
        r = ctx.change("nimbusCaptionsRemove", {"remove": True, "fromSec": a, "toSec": b}, undo_steps=len(found))
    if int(r.get("removed", 0)) != len(found):
        raise SkillError(f"removed {r.get('removed', 0)} of {len(found)} caption overlays; the rest may be on a locked track")
    return f"Removed {_plural(len(found), 'caption overlay')}."


# ================================================================ instant commands (no AI)

_LANG = r"(?P<lang>english|hindi|hinglish)"
_SCOPE = r"(?: (?:to|for|on) (?:this|it|this clip|this video|the clip|the selected clips?|the video|the timeline))?"


@command("captions_add",
         rf"(?:add|make|create|generate|put)(?: (?:the|some))?(?: {_LANG})? (?:captions|subtitles){_SCOPE}",
         r"(?:caption|subtitle) (?:this|it|the clip|the video|the timeline)",
         examples=["add captions", "add hinglish captions", "make subtitles for this clip", "caption this"])
def captions_add_cmd(ctx, lang=None):
    return track_captions(ctx, language=lang or "")


_ROMAN = r"(?:english|roman|latin) (?:letters|script|alphabets?|characters)"
_PRE = r"(?:(?:add|make|create|generate|put|write) )?(?:the |some )?"


@command("captions_hinglish",
         rf"{_PRE}(?:captions|subtitles) in hinglish",
         rf"{_PRE}hindi (?:captions|subtitles) in {_ROMAN}",
         rf"(?:write|type|caption|transcribe|subtitle) hindi in {_ROMAN}",
         rf"{_PRE}(?:captions|subtitles) in {_ROMAN}",
         examples=["captions in hinglish", "hindi captions in english letters", "write hindi in english letters",
                   "make captions in roman script"], priority=1)
def captions_hinglish_cmd(ctx):
    return track_captions(ctx, language="hinglish", script="roman")


@command("captions_devanagari",
         rf"{_PRE}(?:captions|subtitles) in (?:devanagari|hindi script|hindi letters|hindi font)",
         r"(?:write|type|caption|transcribe|subtitle) hindi in (?:devanagari|hindi script|hindi letters)",
         rf"{_PRE}devanagari (?:captions|subtitles)",
         examples=["captions in devanagari", "write hindi in devanagari", "add devanagari captions"], priority=1)
def captions_devanagari_cmd(ctx):
    return track_captions(ctx, language="hindi", script="devanagari")


@command("captions_clip_language",
         rf"(?:set|make|mark) (?:this|the selected|the current) clip(?:'s)?(?: caption| captions| speech)?(?: language)? (?:to|as|is) {_LANG}",
         rf"(?:this|the selected) clip is(?: in)? {_LANG}",
         examples=["set this clip's caption language to english", "this clip is in hindi"])
def captions_clip_language_cmd(ctx, lang=None):
    mode = hinglish.mode_of(lang)
    paths = sorted({c["mediaPath"] for c in ctx.targets() if c.get("mediaPath")})
    if not paths:
        raise SkillError("select a clip with media first")
    cfg = hinglish.load_config()
    table = dict(cfg["clip_languages"])
    for p in paths:
        table[p] = mode
    hinglish.save_config({"clip_languages": table})
    return f"{_plural(len(paths), 'clip')} will be captioned as {lang}. Ask for captions again to use it."


@command("captions_styled",
         rf"(?:add|make|create|put|burn in)(?: (?:the|some))?(?: {_LANG})? (?:styled|stylish|burned in|burnt in|burned-in|animated|tiktok|reels|shorts|viral|big) (?:captions|subtitles){_SCOPE}",
         r"(?:add|make|create) (?P<style>white|yellow|box|bold|hormozi|soft) (?:captions|subtitles)" + _SCOPE,
         rf"burn in(?: {_LANG})? (?:captions|subtitles){_SCOPE}",
         examples=["add styled captions", "add hormozi captions", "make animated captions", "burn in hinglish captions"])
def captions_styled_cmd(ctx, lang=None, style=None):
    return burn_captions(ctx, language=lang or "", style=style or "yellow")


@command("captions_wordbyword",
         rf"(?:add|make|create|put)(?: (?:the|some))?(?: {_LANG})? (?:word by word|word-by-word|one word at a time|karaoke) (?:captions|subtitles){_SCOPE}",
         examples=["add word by word captions", "make one word at a time captions"])
def captions_word_cmd(ctx, lang=None):
    return burn_captions(ctx, language=lang or "", style="hormozi", mode="word")


@command("captions_remove",
         r"(?:remove|delete|clear|take off|get rid of)(?: (?:the|all|all the|my))? (?:nimbus )?(?:captions|subtitles)",
         examples=["remove the captions", "delete all captions", "get rid of the subtitles"])
def captions_remove_cmd(ctx):
    return remove_captions(ctx)


@command("captions_srt",
         r"(?:export|save) (?:the |my )?(?:captions|subtitles)(?: as (?:an? )?(?:srt|subtitle file|file))?",
         r"(?:export|save|make) (?:an? )?(?:srt|subtitle file)(?: file)?",
         examples=["export captions", "save the subtitles as an srt", "make an srt"])
def captions_srt_cmd(ctx):
    saved = srtloop.export_current(ctx)       # the captions you already made and fixed come first
    return saved or export_srt(ctx)


# ================================================================ tools the AI can call

@tool("captions_add",
      "Transcribe the clips (local whisper) and add captions to the timeline: a native editable caption track, or "
      "styled burned-in overlay captions with keyword highlight and face-aware position.",
      {"kind": "track (native caption track, default) | styled (burned-in overlay)",
       "language": "en | hi | hinglish | auto (default auto). hinglish and hi are written in Roman letters unless script says otherwise",
       "script": "roman | devanagari (default: 'script' in ~/.nimbus/captions.json, else roman); applies to hi and hinglish",
       "scope": "auto (selected clips, else the base video track) | selected | track | all",
       "track": "with scope=track: v1, a1 ...",
       "style": "styled only: white | yellow | box | bold | hormozi | soft",
       "word_by_word": "styled only: show one word at a time (true/false)",
       "keywords": "styled only: words to highlight, comma separated",
       "auto_keywords": "styled only: also highlight numbers and the strongest word of each phrase (true/false)",
       "position": "styled only: bottom | middle | top",
       "face_x": "face centre across the frame 0..1 (captions move off the face)", "face_y": "face centre down the frame 0..1",
       "face_w": "face width 0..1 (default 0.3)", "face_h": "face height 0..1 (default 0.4)",
       "caps": "styled only: force ALL CAPS (true/false)", "font": "styled only: font name", "size": "styled only: size multiplier, 1 = normal",
       "max_words": "styled only: words per phrase", "replace": "styled only: replace captions already there (true/false)"},
      keywords=["subtitles", "captions", "transcribe", "srt", "hinglish", "karaoke", "tiktok", "word by word", "burn in"])
def captions_add_tool(ctx, kind="track", language="", scope="auto", track=None, style="yellow", word_by_word=False,
                      keywords=None, auto_keywords=False, position="bottom", face_x=None, face_y=None, face_w=None,
                      face_h=None, caps=None, font="", size=1.0, max_words=None, replace=False, script=None):
    if str(kind or "track").lower() in ("track", "native", "srt", "subtitle", "subtitles"):
        return track_captions(ctx, scope, track, _lang(language), script)
    face = {"x": face_x, "y": face_y, "w": face_w if face_w is not None else 0.3, "h": face_h if face_h is not None else 0.4} \
        if face_x is not None and face_y is not None else None
    return burn_captions(ctx, scope, track, _lang(language), style or "yellow", "word" if _flag(word_by_word) else "phrase",
                         keywords, _flag(auto_keywords), position or "bottom", face,
                         None if caps is None else _flag(caps), font or "", size or 1.0, max_words, _flag(replace), script)


@tool("captions_export_srt", "Transcribe the clips and save the captions as an .srt subtitle file (no timeline change).",
      {"language": "en | hi | hinglish | auto", "script": "roman | devanagari", "scope": "auto | selected | track | all",
       "track": "with scope=track: v1, a1 ...", "path": "where to save (a file or folder); default: Nimbus's graphics folder"},
      keywords=["srt", "subtitle file", "export captions"])
def captions_export_tool(ctx, language="", scope="auto", track=None, path=None, script=None):
    return export_srt(ctx, scope, track, _lang(language), path, script)


@tool("captions_remove", "Remove the burned-in caption overlays Nimbus added (all, or between two times). Native caption tracks stay.",
      {"from_s": "start of the range in seconds (default: start)", "to_s": "end of the range in seconds (default: end)"},
      keywords=["delete captions", "clear subtitles"])
def captions_remove_tool(ctx, from_s=None, to_s=None):
    return remove_captions(ctx, from_s, to_s)


@tool("captions_styles", "List the caption styles, languages and options.", {}, keywords=["caption looks", "fonts"])
def captions_styles_tool(ctx):
    return ("Styles: " + ", ".join(f"{n} ({'caps, ' if s['caps'] else ''}{'active word highlight' if s['active'] else 'plain'})"
                                   for n, s in STYLES.items())
            + ". Languages: en, hi, hinglish (Hindi spoken with English words, written in Roman letters; script=devanagari for Devanagari), "
              "auto (plain whisper detect). Vocabulary and the default script live in ~/.nimbus/captions.json. Positions: bottom, middle, top; give face_x/face_y to keep text off a face.")
