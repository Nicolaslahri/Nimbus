"""titles: name tags, lower thirds, hook titles and kinetic text.

Each title is drawn here (Pillow) frame by frame with easing, piped to ffmpeg and written as a transparent ProRes 4444
overlay (QuickTime Animation when ProRes is missing) that matches the sequence's size and frame rate. The file goes into
the "Nimbus Graphics" bin and onto the first free video track above whatever is under it, at the playhead or over a
clip. A .mogrt path inserts a Motion Graphics template instead and fills in its text fields.

Round trips: the timeline read (1) plus one place call (1). The pure parts (track choice, timing, easing, layout,
text wrapping, colours) are plain functions with unit tests; rendering needs only Pillow and ffmpeg, no Premiere.
Premiere side: host/nimbus/titles.jsx.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache

from .core import SkillError, command, num, tool

BIN = "Nimbus Graphics"
RENDER_VERSION = 1          # bump when the look changes so cached files are redrawn

# ================================================================ pure logic (tested without Premiere)

NAMED_COLORS = {"white": (255, 255, 255), "black": (0, 0, 0), "red": (255, 59, 48), "blue": (47, 128, 237),
                "green": (52, 199, 89), "yellow": (255, 212, 0), "orange": (255, 149, 0), "purple": (175, 82, 222),
                "pink": (255, 85, 150), "teal": (0, 184, 169), "cyan": (50, 200, 240), "gold": (212, 175, 55),
                "gray": (142, 142, 147), "grey": (142, 142, 147)}


def parse_color(value, default=(255, 255, 255)) -> tuple[int, int, int]:
    """'red', '#f80', '#ff8800', 'ff8800' or (r, g, b) -> (r, g, b); the default when unreadable."""
    if isinstance(value, (tuple, list)) and len(value) >= 3:
        return tuple(max(0, min(255, int(v))) for v in value[:3])  # type: ignore[return-value]
    v = str(value or "").strip().lower()
    if v in NAMED_COLORS:
        return NAMED_COLORS[v]
    v = v.lstrip("#")
    if re.fullmatch(r"[0-9a-f]{3}", v):
        v = "".join(ch * 2 for ch in v)
    if re.fullmatch(r"[0-9a-f]{6}", v):
        return int(v[0:2], 16), int(v[2:4], 16), int(v[4:6], 16)
    return default


def ink_on(color) -> tuple[int, int, int]:
    """Black or white, whichever reads better on this colour."""
    r, g, b = color
    return (0, 0, 0) if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else (255, 255, 255)


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def out_cubic(t: float) -> float:
    t = clamp(t)
    return 1 - (1 - t) ** 3


def in_cubic(t: float) -> float:
    return clamp(t) ** 3


def out_back(t: float, s: float = 1.70158) -> float:
    """Overshoots 1 a little and settles: the pop."""
    t = clamp(t) - 1
    return 1 + (s + 1) * t ** 3 + s * t ** 2


def intro_outro(duration: float, intro: float = 0.45, outro: float = 0.35) -> tuple[float, float]:
    """Animation lengths that always fit: together never more than 70% of the title's life."""
    cap = max(duration, 0.1) * 0.35
    return min(intro, cap), min(outro, cap)


def split_name_role(text: str) -> tuple[str, str]:
    """'John Smith, CEO of Acme' -> ('John Smith', 'CEO of Acme'). Also ' - ', ' | ', newline."""
    t = (text or "").strip()
    for sep in ("\n", " | ", " - ", " – ", " — ", ","):
        if sep in t:
            a, b = t.split(sep, 1)
            if a.strip():
                return a.strip(), b.strip()
    return t, ""


def wrap_words(widths: list[float], space: float, max_w: float) -> list[list[int]]:
    """Greedy line breaking: word indexes per line so no line is wider than max_w (a single long word keeps its line)."""
    lines: list[list[int]] = []
    cur: list[int] = []
    cur_w = 0.0
    for i, w in enumerate(widths):
        add = w if not cur else space + w
        if cur and cur_w + add > max_w:
            lines.append(cur)
            cur, cur_w = [i], w
        else:
            cur.append(i)
            cur_w += add
    if cur:
        lines.append(cur)
    return lines


def pick_track(tracks: list[dict], start: float, end: float, preferred: int | None = None) -> int:
    """The video track (0-based) a title goes on: the first free one above every clip under [start, end).
    An index equal to len(tracks) means 'add a track'. A preferred track must be free and unlocked."""
    def busy(t):
        return any(c["start"] < end - 1e-6 and c["end"] > start + 1e-6 for c in t["clips"])

    if preferred is not None:
        if preferred < 0 or preferred > len(tracks):
            raise SkillError(f"there is no video track V{preferred + 1}")
        if preferred < len(tracks):
            if tracks[preferred].get("locked"):
                raise SkillError(f"V{preferred + 1} is locked")
            if busy(tracks[preferred]):
                raise SkillError(f"V{preferred + 1} already has a clip there")
        return preferred
    top = max([i for i, t in enumerate(tracks) if busy(t)], default=-1)
    for i in range(top + 1, len(tracks)):
        if not tracks[i].get("locked") and not busy(tracks[i]):
            return i
    return max(len(tracks), top + 1)


def clock(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def rate_arg(fps: float) -> str:
    """ffmpeg's frame rate for a sequence rate: NTSC rates are exact fractions."""
    for exact, text in ((23.976, "24000/1001"), (29.97, "30000/1001"), (47.952, "48000/1001"),
                        (59.94, "60000/1001"), (119.88, "120000/1001")):
        if abs(fps - exact) < 0.02:
            return text
    return f"{fps:g}"


def unit(w: int, h: int) -> float:
    """Pixels per design point: sizes are drawn for 1080 and scale with the frame (1080x1920 and 4K both work)."""
    return min(w, h) / 1080.0


def lower_third_origin(w: int, h: int, bw: int, bh: int, position: str = "left") -> tuple[int, int]:
    """Top-left of a lower third block: inside the title-safe margin, higher on vertical video (app UI covers the bottom)."""
    vertical = h > w * 1.2
    mx = round(w * 0.07)
    y = h - round(h * (0.22 if vertical else 0.10)) - bh
    x = (w - bw) // 2 if position == "center" else w - mx - bw if position == "right" else mx
    return x, y


def text_origin(w: int, h: int, bw: int, bh: int, position: str = "center") -> tuple[int, int]:
    vertical = h > w * 1.2
    x = (w - bw) // 2
    if position == "top":
        return x, round(h * 0.12)
    if position == "bottom":
        return x, h - round(h * (0.22 if vertical else 0.14)) - bh
    return x, (h - bh) // 2


# ---------------------------------------------------------------- the animation of one layer

@dataclass
class Layer:
    """One moving piece of a title. mode: fade (with optional slide dx/dy), pop (scale from s0 with overshoot),
    wipe_x / wipe_y (revealed from the left / top). img is a PIL image, or img_fn(t) -> image for typewriter text."""
    img: object = None
    x: int = 0
    y: int = 0
    delay: float = 0.0
    dur: float = 0.4
    mode: str = "fade"
    dx: float = 0.0
    dy: float = 0.0
    s0: float = 0.6
    out_delay: float = 0.0
    img_fn: object = None


def layer_state(L: Layer, t: float, total: float, out_d: float) -> tuple[float, float, float, float, float]:
    """(alpha, offset x, offset y, scale, visible fraction) of a layer at time t of a title lasting `total`."""
    lin = clamp((t - L.delay) / max(L.dur, 1e-6))
    out_start = total - out_d + L.out_delay
    pout = in_cubic((t - out_start) / max(out_d - L.out_delay, 1e-6))
    if L.mode == "pop":
        grow = out_back(lin)
        scale = (L.s0 + (1 - L.s0) * grow) * (1 - 0.12 * pout)
        return clamp(lin * 3) * (1 - pout), L.dx * (1 - lin), L.dy * (1 - lin), scale, 1.0
    pin = out_cubic(lin)
    if L.mode in ("wipe_x", "wipe_y"):
        return (1.0 if lin > 0 else 0.0), 0.0, 0.0, 1.0, pin * (1 - pout)
    return pin * (1 - pout), L.dx * ((1 - pin) + pout), L.dy * ((1 - pin) + pout), 1.0, 1.0


# ---------------------------------------------------------------- what a title is

LOWER_THIRD_STYLES = {
    "clean": "dark plate with an accent bar",
    "bold": "solid accent block over a white role strip",
    "minimal": "white text with an accent underline, no plate",
    "glass": "translucent rounded plate",
}
TEXT_STYLES = {
    "impact": "big white capitals with a heavy black outline (hooks, shorts)",
    "clean": "white text with a soft shadow",
    "boxed": "white capitals on an accent box",
    "highlight": "black text on a marker-style highlight",
}
ANIMATIONS = {"pop": "scales in with a small overshoot", "slide": "slides up while fading in",
              "typewriter": "types out letter by letter", "fade": "simple fade", "words": "word by word pop (kinetic)"}
DEFAULT_ACCENT = {"clean": "blue", "bold": "red", "minimal": "yellow", "glass": "cyan",
                  "impact": "white", "boxed": "red", "highlight": "yellow"}


@dataclass(frozen=True)
class Spec:
    kind: str                      # "lower_third" or "text"
    text: str
    sub: str = ""
    style: str = "clean"
    animation: str = "pop"
    position: str = "left"         # lower third: left|center|right; text: center|top|bottom
    color: str = ""
    font: str = ""
    seconds: float = 4.0


def build_spec(kind: str, text: str, sub: str = "", style: str = "", animation: str = "", position: str = "",
               color: str = "", font: str = "", seconds: float = 0) -> Spec:
    """Validate the user's words into a Spec with sensible defaults per kind."""
    text = (text or "").strip()
    if not text:
        raise SkillError("what should the title say?")
    if len(text) > 160 or len((sub or "")) > 160:
        raise SkillError("that title is too long: keep it under 160 characters")
    if kind == "lower_third":
        style = (style or "clean").lower()
        if style not in LOWER_THIRD_STYLES:
            raise SkillError(f"unknown lower third style {style!r}: {', '.join(LOWER_THIRD_STYLES)}")
        position = (position or "left").lower()
        if position not in ("left", "center", "right"):
            raise SkillError("position must be left, center or right")
        return Spec("lower_third", text, (sub or "").strip(), style, "", position, color or "", font or "", float(seconds or 4.0))
    style = (style or "impact").lower()
    if style not in TEXT_STYLES:
        raise SkillError(f"unknown title style {style!r}: {', '.join(TEXT_STYLES)}")
    animation = (animation or "pop").lower()
    if animation not in ANIMATIONS:
        raise SkillError(f"unknown animation {animation!r}: {', '.join(ANIMATIONS)}")
    position = (position or "center").lower()
    if position not in ("center", "top", "bottom"):
        raise SkillError("position must be center, top or bottom")
    return Spec("text", text, "", style, animation, position, color or "", font or "", float(seconds or 3.0))


def spec_key(spec: Spec, w: int, h: int, fps: float, frames: int) -> str:
    raw = json.dumps([RENDER_VERSION, spec.__dict__, w, h, round(fps, 3), frames], sort_keys=True)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def file_slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s[:28].strip("-")) or "title"


# ================================================================ fonts and drawing (Pillow)

_FONT_FILES = {
    "bold": ["/usr/share/fonts/noto/NotoSans-Bold.ttf", "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "C:/Windows/Fonts/segoeuib.ttf",
             "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
             "/Library/Fonts/Arial Bold.ttf"],
    "regular": ["/usr/share/fonts/noto/NotoSans-Regular.ttf", "/usr/share/fonts/TTF/DejaVuSans.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/segoeui.ttf",
                "C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf"],
}
_FONT_DIRS = ["C:/Windows/Fonts", os.path.expanduser("~/AppData/Local/Microsoft/Windows/Fonts"), "/System/Library/Fonts",
              "/Library/Fonts", os.path.expanduser("~/Library/Fonts"), "/usr/share/fonts", os.path.expanduser("~/.fonts"),
              os.path.expanduser("~/.local/share/fonts")]


@lru_cache(maxsize=64)
def find_font(name: str = "", bold: bool = True) -> str:
    """A font file: the one named (a path, or part of a font file name), else a good bold/regular sans for this OS."""
    if name:
        if os.path.isfile(name):
            return name
        want = re.sub(r"[^a-z0-9]", "", name.lower())
        for d in _FONT_DIRS:
            for root, _dirs, files in os.walk(d):
                for f in files:
                    if f.lower().endswith((".ttf", ".otf", ".ttc")) and want in re.sub(r"[^a-z0-9]", "", f.lower()):
                        if bold == any(k in f.lower() for k in ("bold", "black", "heavy", "bd")) or not bold:
                            return os.path.join(root, f)
        raise SkillError(f"I could not find a font called {name!r}")
    for p in _FONT_FILES["bold" if bold else "regular"]:
        if os.path.isfile(p):
            return p
    try:  # fontconfig, when the usual places are empty
        r = subprocess.run(["fc-match", "-f", "%{file}", "sans:bold" if bold else "sans"], capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace")
        if r.returncode == 0 and os.path.isfile(r.stdout.strip()):
            return r.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _pil():
    try:
        from PIL import Image, ImageDraw, ImageFilter, ImageFont  # noqa: F401
        return Image, ImageDraw, ImageFilter, ImageFont
    except ImportError as e:
        raise SkillError("drawing titles needs Pillow: pip install pillow") from e


@lru_cache(maxsize=128)
def _font(path: str, size: int):
    _, _, _, ImageFont = _pil()
    if path:
        return ImageFont.truetype(path, size)
    try:
        return ImageFont.load_default(size)
    except TypeError:  # very old Pillow: a fixed-size bitmap font is the last resort
        return ImageFont.load_default()


def text_width(font, s: str) -> float:
    return float(font.getlength(s)) if s else 0.0


def _text_img(s: str, font, fill, stroke: int = 0, stroke_fill=(0, 0, 0), shadow: tuple | None = None):
    """RGBA picture of one run of text with padding for stroke and shadow. Returns (image, pad); the text's own
    top-left is at (pad, pad)."""
    Image, ImageDraw, ImageFilter, _ = _pil()
    asc, desc = font.getmetrics()
    w = int(text_width(font, s)) + 1
    h = asc + desc
    blur = shadow[2] if shadow else 0
    pad = stroke + (blur * 2 + max(abs(shadow[0]), abs(shadow[1])) if shadow else 0) + 4
    img = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    if not s:
        return img, pad
    if shadow:
        sh = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(sh).text((pad + shadow[0], pad + shadow[1]), s, font=font, fill=(0, 0, 0, shadow[3]),
                                stroke_width=stroke, stroke_fill=(0, 0, 0, shadow[3]))
        img = Image.alpha_composite(img, sh.filter(ImageFilter.GaussianBlur(blur)) if blur else sh)
    d = ImageDraw.Draw(img)
    d.text((pad, pad), s, font=font, fill=tuple(fill) + (255,), stroke_width=stroke, stroke_fill=tuple(stroke_fill) + (255,))
    return img, pad


def _rect(size, fill, radius=0, outline=None, width=0):
    Image, ImageDraw, _, _ = _pil()
    img = Image.new("RGBA", (max(1, int(size[0])), max(1, int(size[1]))), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, img.width - 1, img.height - 1], radius=radius, fill=tuple(fill),
                                          outline=tuple(outline) if outline else None, width=width)
    return img


def _blit(base, img, x: int, y: int) -> None:
    """Composite img onto base at (x, y), clipped to the canvas (alpha_composite refuses negative positions)."""
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(base.width, x + img.width), min(base.height, y + img.height)
    if x1 <= x0 or y1 <= y0:
        return
    if (x0, y0, x1, y1) != (x, y, x + img.width, y + img.height):
        img = img.crop((x0 - x, y0 - y, x1 - x, y1 - y))
    base.alpha_composite(img, (x0, y0))


def draw_frame(layers: list[Layer], t: float, total: float, out_d: float, w: int, h: int):
    """One full-frame RGBA picture of the title at time t. Returns (image, signature); equal signatures mean equal pictures."""
    Image, _, _, _ = _pil()
    base = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sig = []
    for L in layers:
        a, ox, oy, sc, frac = layer_state(L, t, total, out_d)
        img = L.img_fn(t) if L.img_fn else L.img
        sig.append((round(a, 3), round(ox, 1), round(oy, 1), round(sc, 3), round(frac, 3), id(img)))
        if a <= 0.002 or frac <= 0.002 or img is None:
            continue
        if L.mode == "wipe_x" and frac < 1:
            img = img.crop((0, 0, max(1, int(img.width * frac)), img.height))
        elif L.mode == "wipe_y" and frac < 1:
            img = img.crop((0, 0, img.width, max(1, int(img.height * frac))))
        x, y = L.x + ox, L.y + oy
        if abs(sc - 1) > 0.002:
            nw, nh = max(1, int(img.width * sc)), max(1, int(img.height * sc))
            x, y = x + (img.width - nw) / 2, y + (img.height - nh) / 2
            img = img.resize((nw, nh), Image.BILINEAR)
        if a < 0.998:
            img = img.copy()
            img.putalpha(img.getchannel("A").point([int(i * a) for i in range(256)]))
        _blit(base, img, int(round(x)), int(round(y)))
    return base, tuple(sig)


# ---------------------------------------------------------------- building the layers of each title

def build_lower_third(spec: Spec, w: int, h: int, total: float) -> tuple[list[Layer], float]:
    """The layers of a name tag. Returns (layers, outro length)."""
    _pil()
    u = unit(w, h)
    vertical = h > w * 1.2
    intro, outro = intro_outro(total)
    accent = parse_color(spec.color, parse_color(DEFAULT_ACCENT[spec.style]))
    fpath, rpath = find_font(spec.font, True), find_font(spec.font, False)
    max_w = w * (0.86 if vertical else 0.62)
    nsize = round(64 * u)
    # shrink until the longest line fits
    while nsize > 22 * u:
        nf, sf = _font(fpath, nsize), _font(rpath or fpath, max(10, round(nsize * 0.59)))
        if max(text_width(nf, spec.text), text_width(sf, spec.sub)) + 70 * u <= max_w:
            break
        nsize -= 2
    nf, sf = _font(fpath, nsize), _font(rpath or fpath, max(10, round(nsize * 0.59)))
    shadow = (0, round(3 * u), round(6 * u), 140)
    sgn = 1 if spec.position == "right" else -1
    layers: list[Layer] = []
    n_asc, n_desc = nf.getmetrics()
    s_asc, s_desc = sf.getmetrics()
    n_h, s_h = n_asc + n_desc, s_asc + s_desc
    tw = max(text_width(nf, spec.text), text_width(sf, spec.sub))
    gap = round(6 * u) if spec.sub else 0
    padx, pady = round(34 * u), round(20 * u)
    bw = int(tw + 2 * padx)
    text_h = n_h + (gap + s_h if spec.sub else 0)
    bh = int(text_h + 2 * pady)

    if spec.style == "clean":
        bar = round(10 * u)
        bw2 = bw + bar
        ox, oy = lower_third_origin(w, h, bw2, bh, spec.position)
        layers.append(Layer(_rect((bw, bh), (14, 14, 16, 205), round(5 * u)), ox + bar, oy, 0.08, intro * 0.9, "wipe_x", out_delay=outro * 0.3))
        layers.append(Layer(_rect((bar, bh), accent + (255,), 0), ox, oy, 0.0, intro * 0.6, "wipe_y", out_delay=outro * 0.4))
        tx, ty = ox + bar + padx, oy + pady
        nimg, p = _text_img(spec.text, nf, (255, 255, 255), shadow=shadow)
        layers.append(Layer(nimg, tx - p, ty - p, 0.2, intro * 0.8, "fade", dx=sgn * 40 * u, out_delay=outro * 0.1))
        if spec.sub:
            simg, p2 = _text_img(spec.sub, sf, (205, 208, 214))
            layers.append(Layer(simg, tx - p2, ty + n_h + gap - p2, 0.3, intro * 0.8, "fade", dx=sgn * 40 * u))
    elif spec.style == "bold":
        stag = round(26 * u)
        name_w = int(text_width(nf, spec.text) + 2 * padx)
        sub_w = int(text_width(sf, spec.sub) + 2 * padx) if spec.sub else 0
        name_h = n_h + round(24 * u)
        sub_h = s_h + round(14 * u) if spec.sub else 0
        bw2, bh2 = max(name_w, sub_w + stag), name_h + sub_h
        ox, oy = lower_third_origin(w, h, bw2, bh2, spec.position)
        layers.append(Layer(_rect((name_w, name_h), accent + (255,), round(3 * u)), ox, oy, 0.0, intro * 0.8, "wipe_x", out_delay=outro * 0.3))
        nimg, p = _text_img(spec.text, nf, ink_on(accent))
        layers.append(Layer(nimg, ox + padx - p, oy + round(12 * u) - p, 0.15, intro * 0.7, "fade", dx=sgn * 30 * u))
        if spec.sub:
            layers.append(Layer(_rect((sub_w, sub_h), (250, 250, 250, 255), round(3 * u)), ox + stag, oy + name_h, 0.1, intro * 0.8, "wipe_x"))
            simg, p2 = _text_img(spec.sub, sf, (20, 20, 22))
            layers.append(Layer(simg, ox + stag + padx - p2, oy + name_h + round(7 * u) - p2, 0.25, intro * 0.7, "fade", dx=sgn * 30 * u))
    elif spec.style == "minimal":
        line = max(2, round(4 * u))
        bw2 = int(tw) + 8
        bh2 = n_h + line + round(10 * u) + (s_h if spec.sub else 0)
        ox, oy = lower_third_origin(w, h, bw2, bh2, spec.position)
        nimg, p = _text_img(spec.text, nf, (255, 255, 255), shadow=shadow)
        layers.append(Layer(nimg, ox - p, oy - p, 0.1, intro * 0.8, "fade", dy=24 * u))
        layers.append(Layer(_rect((bw2, line), accent + (255,), 0), ox, oy + n_h + round(4 * u), 0.0, intro * 0.8, "wipe_x", out_delay=outro * 0.3))
        if spec.sub:
            simg, p2 = _text_img(spec.sub, sf, (235, 235, 235), shadow=shadow)
            layers.append(Layer(simg, ox - p2, oy + n_h + line + round(10 * u) - p2, 0.25, intro * 0.8, "fade", dy=18 * u))
    else:  # glass
        ox, oy = lower_third_origin(w, h, bw, bh, spec.position)
        layers.append(Layer(_rect((bw, bh), (22, 24, 30, 150), round(18 * u), outline=(255, 255, 255, 70), width=max(1, round(2 * u))),
                            ox, oy, 0.0, intro * 0.9, "wipe_x", out_delay=outro * 0.2))
        dot = round(12 * u)
        layers.append(Layer(_rect((dot, dot), accent + (255,), dot // 2), ox + round(18 * u), oy + pady + (n_h - dot) // 2, 0.2, intro * 0.5, "pop", s0=0.2))
        tx = ox + padx + dot
        nimg, p = _text_img(spec.text, nf, (255, 255, 255), shadow=shadow)
        layers.append(Layer(nimg, tx - p, oy + pady - p, 0.2, intro * 0.8, "fade", dx=sgn * 30 * u))
        if spec.sub:
            simg, p2 = _text_img(spec.sub, sf, (210, 214, 222))
            layers.append(Layer(simg, tx - p2, oy + pady + n_h + gap - p2, 0.3, intro * 0.8, "fade", dx=sgn * 30 * u))
    return layers, outro


def layout_text(spec: Spec, w: int, h: int):
    """Wrap and size the words of a title. Returns (font, lines, positions) where lines are lists of word strings and
    positions[(line, word)] = (x, y) relative to the block, plus block size."""
    u = unit(w, h)
    text = spec.text.upper() if spec.style in ("impact", "boxed") else spec.text
    words = text.split()
    base = {"impact": 118, "clean": 96, "boxed": 84, "highlight": 90}[spec.style] * u
    fpath = find_font(spec.font, True)
    max_w = w * (0.88 if h > w * 1.2 else 0.84)
    size = base
    while True:
        font = _font(fpath, max(10, round(size)))
        widths = [text_width(font, wd) for wd in words]
        space = text_width(font, " ") or size * 0.3
        lines = wrap_words(widths, space, max_w)
        if (len(lines) <= 4 and max(widths) <= max_w) or size <= 30 * u:
            break
        size *= 0.93
    asc, desc = font.getmetrics()
    lh = int((asc + desc) * 1.08)
    line_w = [sum(widths[i] for i in ln) + space * (len(ln) - 1) for ln in lines]
    bw, bh = int(max(line_w)), lh * len(lines)
    pos = []
    for li, ln in enumerate(lines):
        x = (bw - line_w[li]) / 2
        row = []
        for wi in ln:
            row.append((words[wi], x, li * lh))
            x += widths[wi] + space
        pos.append(row)
    return font, pos, line_w, (bw, bh, lh), size


def build_text(spec: Spec, w: int, h: int, total: float) -> tuple[list[Layer], float]:
    """The layers of a hook title / kinetic text. Returns (layers, outro length)."""
    Image, _, _, _ = _pil()
    u = unit(w, h)
    intro, outro = intro_outro(total, 0.5, 0.3)
    accent = parse_color(spec.color, parse_color(DEFAULT_ACCENT[spec.style]))
    font, rows, line_w, (bw, bh, lh), size = layout_text(spec, w, h)
    stroke = round(size * 0.075) if spec.style == "impact" else 0
    shadow = (0, round(4 * u), round(8 * u), 150) if spec.style in ("impact", "clean") else None
    fill = (255, 255, 255)
    padx, pady = round(size * 0.32), round(size * 0.14)
    plate_pad = padx if spec.style in ("boxed", "highlight") else 0
    if spec.style == "boxed":
        fill = ink_on(accent)
    elif spec.style == "highlight":
        fill = ink_on(accent)
    elif spec.style == "impact" and spec.color:
        fill = parse_color(spec.color)
    cw, ch = bw + 2 * plate_pad, bh + (2 * pady if plate_pad else 0)
    x0, y0 = text_origin(w, h, cw, ch, spec.position)
    tx0, ty0 = x0 + plate_pad, y0 + (pady if plate_pad else 0)

    # the plate behind the words: one box (boxed) or one marker bar per line (highlight)
    plate = None
    if spec.style == "boxed":
        plate = _rect((cw, ch), accent + (255,), round(size * 0.16))
    elif spec.style == "highlight":
        plate = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        for li, lw in enumerate(line_w):
            bar = _rect((lw + padx * 0.9, lh * 0.92), accent + (255,), round(size * 0.06))
            plate.alpha_composite(bar, (int((cw - lw - padx * 0.9) / 2), int(pady + li * lh + lh * 0.04)))

    def word_img(s):
        return _text_img(s, font, fill, stroke=stroke, stroke_fill=(0, 0, 0), shadow=shadow)

    layers: list[Layer] = []
    if plate is not None:
        layers.append(Layer(plate, x0, y0, 0.0, intro * 0.8, "pop" if spec.animation == "pop" else "fade", s0=0.7,
                            dy=40 * u if spec.animation == "slide" else 0))
    flat = [(wd, x, y) for row in rows for (wd, x, y) in row]

    if spec.animation == "words":
        step = min(0.18, max(0.05, (total * 0.45) / max(1, len(flat))))
        for i, (wd, x, y) in enumerate(flat):
            img, p = word_img(wd)
            layers.append(Layer(img, int(tx0 + x - p), int(ty0 + y - p), 0.05 + i * step, 0.28, "pop", s0=0.4, dy=18 * u, out_delay=0))
    elif spec.animation == "typewriter":
        total_chars = sum(len(wd) for wd, _, _ in flat) + len(flat) - 1
        type_dur = clamp(total_chars / 24.0, 0.4, max(0.4, total * 0.55))
        pad0 = word_img("W")[1]
        cache: dict = {}

        def typed(t, delay=0.1):
            n = int(clamp((t - delay) / type_dur) * total_chars + 0.001)
            caret = (t < delay + type_dur + 0.8) and int(t * 2.2) % 2 == 0
            key = (n, caret)
            if key not in cache:
                canvas = Image.new("RGBA", (bw + 2 * pad0, bh + 2 * pad0), (0, 0, 0, 0))
                left, last = n, None
                for wd, x, y in flat:
                    if left <= 0:
                        break
                    part = wd[:left]
                    left -= len(wd) + 1
                    img, p = word_img(part)
                    canvas.alpha_composite(img, (int(pad0 + x - p), int(pad0 + y - p)))
                    last = (part, x, y)
                if caret and last is not None:
                    cx = pad0 + last[1] + text_width(font, last[0]) + size * 0.06
                    canvas.alpha_composite(_rect((max(2, round(size * 0.07)), lh * 0.8), fill + (255,), 0), (int(cx), int(pad0 + last[2] + lh * 0.08)))
                elif caret:
                    canvas.alpha_composite(_rect((max(2, round(size * 0.07)), lh * 0.8), fill + (255,), 0), (int(pad0), int(pad0 + lh * 0.08)))
                cache[key] = canvas
            return cache[key]
        layers.append(Layer(None, int(tx0 - pad0), int(ty0 - pad0), 0.0, 0.15, "fade", img_fn=typed))
    else:
        block = Image.new("RGBA", (bw + 2 * word_img("W")[1], bh + 2 * word_img("W")[1]), (0, 0, 0, 0))
        pb = word_img("W")[1]
        for wd, x, y in flat:
            img, p = word_img(wd)
            block.alpha_composite(img, (int(pb + x - p), int(pb + y - p)))
        if spec.animation == "pop":
            layers.append(Layer(block, int(tx0 - pb), int(ty0 - pb), 0.05, intro, "pop", s0=0.55))
        elif spec.animation == "slide":
            layers.append(Layer(block, int(tx0 - pb), int(ty0 - pb), 0.05, intro, "fade", dy=70 * u))
        else:
            layers.append(Layer(block, int(tx0 - pb), int(ty0 - pb), 0.05, intro, "fade"))
    return layers, outro


# ---------------------------------------------------------------- encoding

_codec_cache: dict = {}


def overlay_codec(ffmpeg: str) -> list[str]:
    """ProRes 4444 (alpha) when this ffmpeg has it, else QuickTime Animation."""
    if "args" not in _codec_cache:
        try:
            encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace").stdout
        except Exception:  # noqa: BLE001
            encoders = ""
        if "prores_ks" in encoders:
            _codec_cache["args"] = ["-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-vendor", "apl0"]
        else:
            _codec_cache["args"] = ["-c:v", "qtrle", "-pix_fmt", "argb"]
    return _codec_cache["args"]


def titles_dir() -> str:
    d = os.environ.get("NIMBUS_TITLES_DIR")
    if not d:
        base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        d = os.path.join(base or os.path.expanduser("~"), "nimbus", "titles")
    os.makedirs(d, exist_ok=True)
    return d


def render_overlay(spec: Spec, w: int, h: int, fps: float, frames: int, progress=None, stopped=None) -> str:
    """Draw the title and write it as a transparent .mov; returns the path. A finished file for the same title is reused."""
    import video
    w, h = (w or 1920) // 2 * 2, (h or 1080) // 2 * 2
    frames = max(2, int(frames))
    out = os.path.join(titles_dir(), f"{'lt' if spec.kind == 'lower_third' else 'tx'}-{file_slug(spec.text)}-{spec_key(spec, w, h, fps, frames)}.mov")
    if os.path.isfile(out) and os.path.getsize(out) > 1000:
        return out
    total = (frames - 1) / fps         # the last frame is the end of the fade-out, fully clear
    layers, outro = (build_lower_third if spec.kind == "lower_third" else build_text)(spec, w, h, total)
    try:
        ff = video.ffmpeg_path()
    except Exception as e:  # noqa: BLE001
        raise SkillError(str(e)) from e
    part = out + ".part.mov"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}",
           "-r", rate_arg(fps), "-i", "-", "-an", *overlay_codec(ff), part]
    err = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=err, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    last_sig, last_bytes = None, b""
    failed = ""
    try:
        for i in range(frames):
            if stopped and stopped():
                raise SkillError("stopped")
            img, sig = draw_frame(layers, i / fps, total, outro, w, h)
            if sig != last_sig:
                last_sig, last_bytes = sig, img.tobytes()
            p.stdin.write(last_bytes)
            if progress and i % max(1, frames // 5) == 0:
                progress(f"Drawing the title {i * 100 // frames}%")
        p.stdin.close()
        p.wait(timeout=120)
    except (BrokenPipeError, OSError):
        failed = "ffmpeg could not write the title"
    except BaseException:
        failed = "stopped"
        raise
    finally:
        if p.poll() is None:
            p.kill()
        try:
            p.stdin.close()
        except OSError:
            pass
        p.wait()
        if failed or p.returncode != 0:
            if failed != "stopped":
                err.seek(0)
                failed = (failed or "ffmpeg failed to encode the title") + ": " + err.read().strip()[-300:]
            if os.path.exists(part):
                os.remove(part)
        err.close()
    if failed or p.returncode != 0 or not os.path.isfile(part):
        raise SkillError(failed or "ffmpeg produced no file")
    os.replace(part, out)
    return out


# ================================================================ putting it on the timeline

def _seq_format(tl: dict) -> tuple[int, int, float]:
    return int(tl.get("width") or 1920), int(tl.get("height") or 1080), float(tl.get("fps") or 30)


def parse_at(v) -> float | str | None:
    """None/'playhead' -> None; 'clip' -> 'clip'; '1:30', '12', 12 -> seconds."""
    if v is None or str(v).strip().lower() in ("", "playhead", "here", "now", "at playhead"):
        return None
    s = str(v).strip().lower()
    if s in ("clip", "this clip", "selection", "selected", "the clip", "over clip", "over the clip"):
        return "clip"
    if s in ("start", "beginning"):
        return 0.0
    if re.fullmatch(r"\d+(?::\d{1,2}){1,2}", s):
        total = 0
        for part in s.split(":"):
            total = total * 60 + int(part)
        return float(total)
    n = num(s.replace("seconds", "").replace("second", "").replace("s", "").strip())
    if n is None:
        raise SkillError(f"I could not read the time {v!r}")
    return n


def resolve_window(ctx, at, seconds: float, lead: float) -> tuple[float, float]:
    """(start, duration) in frame-exact seconds. at: None = playhead, 'clip' = over the selected clip (or the one under
    the playhead) starting `lead` seconds in, a number = that time."""
    tl = ctx.timeline()
    a = parse_at(at)
    dur = float(seconds)
    if a is None:
        start = float(tl.get("playhead") or 0)
    elif a == "clip":
        c = ctx.targets()[0]
        start = c["start"] + min(lead, max(0.0, (c["end"] - c["start"]) / 4))
        dur = min(dur, c["end"] - start)
        if dur < 0.5:
            raise SkillError("that clip is too short for a title")
    else:
        start = float(a)
    if dur <= 0:
        raise SkillError("the title needs a length above zero")
    start = ctx.snap(max(0.0, start))
    frames = max(2, ctx.frames(dur))
    return start, frames / ctx.fps


def place_one(ctx, path: str, start: float, dur: float, track: int | None, label: str) -> dict:
    """Import the overlay and put it on the timeline; the result Premiere read back."""
    tracks = ctx.timeline()["tracks"]["video"]
    idx = pick_track(tracks, start, start + dur, track)
    r = ctx.change("nimbusTitlesPlace", {"path": path, "bin": BIN, "start": start, "track": idx, "seconds": dur,
                                          "label": label}, undo_steps=0, timeout=90)
    ctx.steps += int(r.get("undoSteps", 1))
    if not r.get("verified"):
        raise SkillError("Premiere did not confirm the title landed on the timeline")
    return r


def _render_and_place(ctx, spec: Spec, at, track, lead: float, label: str) -> str:
    start, dur = resolve_window(ctx, at, spec.seconds, lead)
    w, h, fps = _seq_format(ctx.timeline())
    frames = ctx.frames(dur)
    ctx.progress("Drawing the title")
    path = render_overlay(spec, w, h, fps, frames, progress=ctx.progress, stopped=ctx.stopped)
    with ctx.group(f"{label}"):
        r = place_one(ctx, path, start, dur, track, label)
    extra = ""
    if abs((r["end"] - r["start"]) - dur) > 0.1:
        extra = f" (Premiere made it {r['end'] - r['start']:.1f} s long)"
    return f"{label} on V{r['trackIndex'] + 1} at {clock(r['start'])} for {dur:g} s{extra}"


# ================================================================ lower thirds and name tags

def _orig(ctx, captured: str, titlecase: bool = False) -> str:
    """The user's own capitals: commands match lower-case text, so find the words again in the original sentence."""
    c = (captured or "").strip()
    src = getattr(ctx, "text", "") or ""
    m = re.search(re.escape(c), src, re.I) if c else None
    if m:
        return m.group(0)
    return c.title() if titlecase else (c[:1].upper() + c[1:])


@command("titles_lower_third",
         r"(?:(?:add|put|make|create|insert|show) )?(?:(?:a|an|the) )?(?:lower[ -]third|name tag|name title|name card|name strap)"
         r"(?: (?:saying|for|with|that says|called|of|reading))? (?P<text>.+?)(?: for (?P<secs>{num}) seconds?)?",
         examples=["add a lower third for John Smith, CEO", "add a name tag saying Maria Lopez",
                   "put a lower third saying Sam Cole - founder of Acme for 6 seconds", "lower third for Priya Nair"])
def titles_lower_third_cmd(ctx, text, secs=None):
    name, role = split_name_role(_orig(ctx, text, titlecase=True))
    return _lower_third(ctx, name, role, seconds=num(secs, 4.0))


def _lower_third(ctx, name, role="", style="clean", position="left", color="", font="", at=None, seconds=4.0, track=None):
    spec = build_spec("lower_third", name, role, style=style, position=position, color=color, font=font, seconds=seconds)
    msg = _render_and_place(ctx, spec, at, track, 0.5, f"Lower third '{spec.text}'")
    return f"Added {msg[0].lower() + msg[1:]}"


@tool("titles_lower_third",
      "Add a name tag / lower third (name plus optional role) as an animated transparent overlay on the first free video "
      "track at the playhead or over a clip.",
      {"name": "text, the person or label", "role": "text, optional second line (job title, company)",
       "style": "clean|bold|minimal|glass", "position": "left|center|right",
       "color": "accent colour name or #hex, optional", "at": "playhead (default) | clip | time like 1:30 or seconds",
       "seconds": "number, default 4", "track": "video track number to force, optional", "font": "font name or file, optional"},
      keywords=["name tag", "lower third", "caption name", "speaker", "who is talking", "title", "graphic"])
def titles_lower_third_tool(ctx, name, role="", style="clean", position="left", color="", at=None, seconds=4.0, track=None, font=""):
    t = int(track) - 1 if track not in (None, "") else None
    return _lower_third(ctx, name, role, style, position, color, font, at, float(seconds or 4.0), t)


# ================================================================ hook titles and kinetic text

_ANIM_WORDS = {"pop": "pop", "slide": "slide", "typewriter": "typewriter", "fade": "fade", "kinetic": "words",
               "word by word": "words", "words": "words"}
_TEXT_VERB = r"(?:(?:add|put|make|create|insert) )?(?:(?:a|an|the) )?"
_TEXT_TAIL = r"(?: (?:saying|that says|reading|called|with|for|of))? (?P<text>.+?)(?: for (?P<secs>{num}) seconds?)?"
_ANIM = r"(?P<anim>pop|slide|typewriter|fade|kinetic|word by word|words)"


@command("titles_text",
         _TEXT_VERB + r"(?:" + _ANIM + r" )?(?P<kind>hook title|hook text|title card|kinetic title|kinetic text|title)" + _TEXT_TAIL,
         _TEXT_VERB + _ANIM + r" (?:text|title|caption)" + _TEXT_TAIL,
         examples=["add a hook title saying Stop scrolling", "add a typewriter title saying The story of my startup",
                   "put a kinetic text saying This changes everything for 4 seconds", "add a pop text saying Subscribe now",
                   "add a title card saying Chapter one"])
def titles_text_cmd(ctx, text, secs=None, anim=None, kind=None):
    kind = kind or ""
    animation = _ANIM_WORDS.get(anim or "", "")
    style = "impact"
    seconds = num(secs, 3.0)
    if "kinetic" in kind:
        animation = animation or "words"
    elif kind == "title card":
        animation, style = animation or "fade", "clean"
        seconds = num(secs, 4.0)
    elif kind == "title":
        style = "clean"
        animation = animation or "slide"
    return _text(ctx, _orig(ctx, text), style=style, animation=animation or "pop", seconds=seconds)


def _text(ctx, text, style="impact", animation="pop", position="center", color="", font="", at=None, seconds=3.0, track=None):
    spec = build_spec("text", text, "", style=style, animation=animation, position=position, color=color, font=font, seconds=seconds)
    msg = _render_and_place(ctx, spec, at, track, 0.0, f"{ANIM_LABEL.get(spec.animation, 'Title')} '{spec.text}'")
    return f"Added {msg[0].lower() + msg[1:]}"


ANIM_LABEL = {"pop": "Pop title", "slide": "Sliding title", "typewriter": "Typewriter title", "fade": "Title", "words": "Kinetic text"}


@tool("titles_text",
      "Add a hook title or kinetic text (pop, slide, typewriter, fade, or word-by-word) as an animated transparent overlay "
      "on the first free video track at the playhead or over a clip.",
      {"text": "the words", "style": "impact|clean|boxed|highlight", "animation": "pop|slide|typewriter|fade|words",
       "position": "center|top|bottom", "color": "accent colour name or #hex, optional",
       "at": "playhead (default) | clip | time like 1:30 or seconds", "seconds": "number, default 3",
       "track": "video track number to force, optional", "font": "font name or file, optional"},
      keywords=["hook", "title", "text on screen", "kinetic", "typewriter", "pop text", "animated text", "heading", "caption"])
def titles_text_tool(ctx, text, style="impact", animation="pop", position="center", color="", at=None, seconds=3.0, track=None, font=""):
    t = int(track) - 1 if track not in (None, "") else None
    return _text(ctx, text, style, animation, position, color, font, at, float(seconds or 3.0), t)


# ================================================================ several titles in one go

@tool("titles_batch",
      "Add several titles at once (for example a lower third for each speaker). One round trip to Premiere; titles that "
      "overlap in time go on separate tracks.",
      {"items": "list of {kind: lower_third|text, text, role (lower third), style, animation (text), position, color, "
                "at: seconds or 1:30, seconds}"},
      keywords=["several titles", "many lower thirds", "all speakers", "title list"])
def titles_batch_tool(ctx, items):
    if not isinstance(items, list) or not items:
        raise SkillError("give a list of titles to add")
    if len(items) > 30:
        raise SkillError("30 titles at most per request")
    w, h, fps = _seq_format(ctx.timeline())
    tracks = [dict(t, clips=[dict(c) for c in t["clips"]]) for t in ctx.timeline()["tracks"]["video"]]
    plan = []
    for n, it in enumerate(items, 1):
        if not isinstance(it, dict):
            raise SkillError(f"item {n} is not a title")
        kind = str(it.get("kind") or ("lower_third" if it.get("role") or it.get("name") else "text")).lower()
        text = it.get("text") or it.get("name") or ""
        if kind == "lower_third":
            name, role = (text, it.get("role") or "") if it.get("role") else split_name_role(text)
            spec = build_spec(kind, name, role, it.get("style", ""), "", it.get("position", ""), it.get("color", ""), it.get("font", ""),
                              float(it.get("seconds") or 4.0))
        else:
            spec = build_spec("text", text, "", it.get("style", ""), it.get("animation", ""), it.get("position", ""),
                              it.get("color", ""), it.get("font", ""), float(it.get("seconds") or 3.0))
        a = parse_at(it.get("at"))
        if a is None:
            start = float(ctx.timeline().get("playhead") or 0)
        elif a == "clip":
            raise SkillError(f"item {n}: use a time, not 'clip', in a batch")
        else:
            start = float(a)
        start = ctx.snap(max(0.0, start))
        dur = max(2, ctx.frames(spec.seconds)) / fps
        idx = pick_track(tracks, start, start + dur)           # also sees the titles planned before this one
        while idx >= len(tracks):
            tracks.append({"index": len(tracks), "name": f"V{len(tracks) + 1}", "locked": False, "clips": []})
        tracks[idx]["clips"].append({"start": start, "end": start + dur})
        plan.append((spec, start, dur, idx))
    steps = []
    for spec, start, dur, idx in plan:
        ctx.progress(f"Drawing title {len(steps) + 1} of {len(plan)}")
        path = render_overlay(spec, w, h, fps, ctx.frames(dur), progress=None, stopped=ctx.stopped)
        label = ("Lower third" if spec.kind == "lower_third" else "Title") + f" '{spec.text}'"
        steps.append(("nimbusTitlesPlace", {"path": path, "bin": BIN, "start": start, "track": idx, "seconds": dur, "label": label}))
    with ctx.group(f"Add {len(steps)} titles"):
        # every step runs even after one fails, so each title that did land is counted for undo
        out = ctx.batch(steps, stop_on_error=False, timeout=120)
        for r in out:
            if r.get("verified") or r.get("trackIndex") is not None:
                ctx.steps += int(r.get("undoSteps", 1))
    good = [r for r in out if r.get("verified")]
    failed = [(i + 1, r) for i, r in enumerate(out) if not r.get("verified")]
    if not good:
        why = failed[0][1].get("error") or "Premiere did not confirm it"
        raise SkillError(f"No titles were added: {why}")
    msg = f"Added {len(good)} of {len(out)} titles: " + "; ".join(f"{clock(r['start'])} on V{r['trackIndex'] + 1}" for r in good)
    if failed:
        msg += ". Failed: " + "; ".join(f"title {n} ({r.get('error') or 'not confirmed'})" for n, r in failed[:3])
    return msg


# ================================================================ motion graphics templates

@tool("titles_mogrt",
      "Insert a Motion Graphics template (.mogrt file) on the first free video track and fill in its text fields.",
      {"path": "full path of the .mogrt file", "texts": "list of strings for the template's text fields, in panel order (optional)",
       "at": "playhead (default) | clip | time like 1:30 or seconds", "seconds": "length to trim to, optional (default: the template's own)",
       "track": "video track number to force, optional"},
      keywords=["mogrt", "motion graphics template", "essential graphics", "template title"])
def titles_mogrt_tool(ctx, path, texts=None, at=None, seconds=0, track=None):
    p = os.path.expanduser(str(path or "").strip().strip('"'))
    if not p.lower().endswith(".mogrt"):
        raise SkillError("that is not a .mogrt file")
    if not os.path.isfile(p):
        raise SkillError(f"I cannot find {p}")
    if isinstance(texts, str):
        texts = [texts]
    texts = [str(t) for t in (texts or [])]
    secs = float(seconds or 0)
    start, dur = resolve_window(ctx, at, secs or 5.0, 0.0)
    span = dur if secs else 5.0                               # how much room to check when the template sets its own length
    tracks = ctx.timeline()["tracks"]["video"]
    idx = pick_track(tracks, start, start + span, int(track) - 1 if track not in (None, "") else None)
    with ctx.group("Insert motion graphic"):
        r = ctx.change("nimbusTitlesMogrt", {"path": p, "start": start, "track": idx, "seconds": dur if secs else 0,
                                             "textsJson": json.dumps(texts)}, undo_steps=0, timeout=90)
        ctx.steps += int(r.get("undoSteps", 1))
    bad = [t for t in r.get("texts", []) if not t.get("ok")]
    where = f"V{r['trackIndex'] + 1} at {clock(r['start'])}"
    name = os.path.splitext(os.path.basename(p))[0]
    if bad:
        why = "; ".join(t.get("why") or f"could not set field {t['index'] + 1}" for t in bad)
        return f"Inserted '{name}' on {where}, but not all text went in: {why}. It has {r.get('textFields', 0)} text field(s)."
    said = f" with {len(texts)} text field(s) filled" if texts else ""
    return f"Inserted '{name}' on {where}{said}"


@tool("titles_styles", "List the title styles and animations that titles_lower_third and titles_text understand.", {})
def titles_styles_tool(ctx):
    lt = "; ".join(f"{k} ({v})" for k, v in LOWER_THIRD_STYLES.items())
    tx = "; ".join(f"{k} ({v})" for k, v in TEXT_STYLES.items())
    an = "; ".join(f"{k} ({v})" for k, v in ANIMATIONS.items())
    return f"Lower thirds: {lt}. Text styles: {tx}. Animations: {an}."
