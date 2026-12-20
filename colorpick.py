"""Eyedropper, palette and contrast check.

Colour maths (sRGB, HSL, OKLab/OKLCH, WCAG 2.2 contrast, APCA, colour-blind simulation) is pure and has no
screen access. Screen access (one pixel under the pointer, a dragged region) goes through the small adapters at the
bottom: grim/slurp/hyprctl on Linux Wayland, Pillow's ImageGrab and the Snipping Tool overlay on Windows. Anything else
(macOS, X11 without grim) says so instead of failing.

parse(text) turns a spoken or typed request into quick-command args; run(args) does it and returns
{"say": ..., "card": {"type": "palette", ...}} like every other quick command.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time

import numpy as np

WIN = sys.platform.startswith("win")

# ================================================================ colour maths


def clamp8(v) -> int:
    return int(max(0, min(255, round(float(v)))))


def to_linear(c):
    """sRGB 0..1 (scalar or array) -> linear light."""
    c = np.asarray(c, dtype=float)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def from_linear(c):
    c = np.clip(np.asarray(c, dtype=float), 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


def hex_of(rgb) -> str:
    return "#%02x%02x%02x" % tuple(clamp8(v) for v in rgb)


def rgb_of(hexstr: str) -> tuple[int, int, int]:
    h = hexstr.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", h):
        raise ValueError(f"'{hexstr}' is not a hex colour")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hsl(rgb) -> tuple[float, float, float]:
    """Returns (h degrees 0..360, s 0..100, l 0..100)."""
    r, g, b = (v / 255 for v in rgb)
    hi, lo = max(r, g, b), min(r, g, b)
    l = (hi + lo) / 2
    d = hi - lo
    if d == 0:
        return 0.0, 0.0, l * 100
    s = d / (1 - abs(2 * l - 1))
    if hi == r:
        h = ((g - b) / d) % 6
    elif hi == g:
        h = (b - r) / d + 2
    else:
        h = (r - g) / d + 4
    return (h * 60) % 360, s * 100, l * 100


def hsl_to_rgb(h: float, s: float, l: float) -> tuple[int, int, int]:
    h, s, l = h % 360, max(0.0, min(100.0, s)) / 100, max(0.0, min(100.0, l)) / 100
    c = (1 - abs(2 * l - 1)) * s
    x = c * (1 - abs((h / 60) % 2 - 1))
    m = l - c / 2
    r, g, b = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][int(h // 60) % 6]
    return clamp8((r + m) * 255), clamp8((g + m) * 255), clamp8((b + m) * 255)


_M1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                [0.2119034982, 0.6806995451, 0.1073969566],
                [0.0883024619, 0.2817188376, 0.6299787005]])
_M2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                [1.9779984951, -2.4285922050, 0.4505937099],
                [0.0259040371, 0.7827717662, -0.8086757660]])


def rgb_to_oklab(rgb):
    """rgb 0..255, shape (...,3) -> OKLab (L 0..1, a, b)."""
    lin = to_linear(np.asarray(rgb, dtype=float) / 255)
    lms = np.cbrt(lin @ _M1.T)
    return lms @ _M2.T


def oklab_to_rgb(lab):
    """OKLab -> rgb 0..255 floats, clipped to the sRGB gamut."""
    lms = np.asarray(lab, dtype=float) @ np.linalg.inv(_M2).T
    lin = (lms ** 3) @ np.linalg.inv(_M1).T
    return from_linear(lin) * 255


def rgb_to_oklch(rgb) -> tuple[float, float, float]:
    """Returns (L 0..1, C, h degrees 0..360)."""
    L, a, b = rgb_to_oklab(np.array(rgb, dtype=float))
    c = math.hypot(a, b)
    h = math.degrees(math.atan2(b, a)) % 360 if c > 1e-4 else 0.0
    return float(L), float(c), float(h)


def luminance(rgb) -> float:
    """WCAG relative luminance."""
    r, g, b = to_linear(np.asarray(rgb, dtype=float) / 255)
    return float(0.2126 * r + 0.7152 * g + 0.0722 * b)


def wcag_ratio(fg, bg) -> float:
    a, b = luminance(fg), luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def wcag_levels(ratio: float) -> dict:
    """WCAG 2.2 success criteria 1.4.3 (text) and 1.4.11 (non-text). Ratio is used unrounded, as the spec says."""
    return {"aa_normal": ratio >= 4.5, "aa_large": ratio >= 3.0, "aaa_normal": ratio >= 7.0,
            "aaa_large": ratio >= 4.5, "ui": ratio >= 3.0}


def apca(text_rgb, bg_rgb) -> float:
    """APCA-W3 0.0.98G-4g lightness contrast Lc (positive = dark text on light, negative = light text on dark)."""
    def y(rgb):
        r, g, b = (max(0.0, v / 255) ** 2.4 for v in rgb)
        v = 0.2126729 * r + 0.7151522 * g + 0.0721750 * b
        return v if v >= 0.022 else v + (0.022 - v) ** 1.414
    yt, yb = y(text_rgb), y(bg_rgb)
    if abs(yb - yt) < 0.0005:
        return 0.0
    if yb > yt:
        s = (yb ** 0.56 - yt ** 0.57) * 1.14
        out = 0.0 if s < 0.1 else s - 0.027
    else:
        s = (yb ** 0.65 - yt ** 0.62) * 1.14
        out = 0.0 if s > -0.1 else s + 0.027
    return out * 100


def apca_note(lc: float) -> str:
    """Rough reading of |Lc| from the APCA bronze lookup: what size and weight of text it supports."""
    a = abs(lc)
    if a >= 90:
        return "fine for body text, even light weights"
    if a >= 75:
        return "good for body text (about 18px regular)"
    if a >= 60:
        return "fine for large or bold text; too weak for small body text"
    if a >= 45:
        return "headlines and large text only"
    if a >= 30:
        return "only big, non-text elements (icons, placeholders)"
    return "too low to read"


# Machado, Oliveira & Fernandes (2009), severity 1.0, applied on linear RGB.
CVD = {
    "protanopia": np.array([[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216], [-0.003882, -0.048116, 1.051998]]),
    "deuteranopia": np.array([[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.011820, 0.042940, 0.968881]]),
    "tritanopia": np.array([[1.255528, -0.076749, -0.178779], [-0.078411, 0.930809, 0.147602], [0.004733, 0.691367, 0.303900]]),
}
CVD_NAMES = tuple(CVD) + ("achromatopsia",)


def simulate(rgb, kind: str):
    """rgb 0..255 (any shape (...,3)) as seen with a colour-vision deficiency; same shape, 0..255 floats."""
    arr = np.asarray(rgb, dtype=float)
    lin = to_linear(arr / 255)
    if kind == "achromatopsia":
        y = lin @ np.array([0.2126, 0.7152, 0.0722])
        lin = np.stack([y, y, y], axis=-1)
    elif kind in CVD:
        lin = lin @ CVD[kind].T
    else:
        raise ValueError(f"unknown colour blindness '{kind}'")
    return from_linear(lin) * 255


# ---------------------------------------------------------------- naming

NAMES = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
    "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080", "pink": "#ffc0cb", "brown": "#a52a2a",
    "gray": "#808080", "grey": "#808080", "cyan": "#00ffff", "magenta": "#ff00ff", "lime": "#00ff00",
    "navy": "#000080", "teal": "#008080", "maroon": "#800000", "olive": "#808000", "silver": "#c0c0c0",
    "gold": "#ffd700", "coral": "#ff7f50", "salmon": "#fa8072", "indigo": "#4b0082", "violet": "#ee82ee",
    "turquoise": "#40e0d0", "beige": "#f5f5dc", "tan": "#d2b48c", "crimson": "#dc143c", "khaki": "#f0e68c",
    "lavender": "#e6e6fa", "mint": "#98ff98", "sky blue": "#87ceeb", "dark green": "#006400",
    "light gray": "#d3d3d3", "light grey": "#d3d3d3", "dark gray": "#404040", "dark grey": "#404040",
}
_NAME_KEYS = list(NAMES)
_NAME_LAB = rgb_to_oklab(np.array([rgb_of(v) for v in NAMES.values()], dtype=float))


def name_of(rgb) -> str:
    """The nearest everyday colour name (OKLab distance)."""
    d = np.linalg.norm(_NAME_LAB - rgb_to_oklab(np.array(rgb, dtype=float)), axis=1)
    return _NAME_KEYS[int(d.argmin())]


# ---------------------------------------------------------------- parsing and formatting

def parse_color(text: str) -> tuple[int, int, int]:
    """#rgb, #rrggbb, bare 6-digit hex, rgb(r,g,b), hsl(h,s%,l%) or an everyday colour name."""
    t = text.strip().lower().strip(" .,;")
    if t in NAMES:
        return rgb_of(NAMES[t])
    m = re.fullmatch(r"#?([0-9a-f]{6}|[0-9a-f]{3})", t)
    if m and (t.startswith("#") or len(m.group(1)) == 6):
        return rgb_of(m.group(1))
    m = re.fullmatch(r"rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)(?:[\s,/]+[\d.]+%?)?\s*\)", t)
    if m:
        v = [int(x) for x in m.groups()]
        if max(v) > 255:
            raise ValueError("RGB values go from 0 to 255")
        return tuple(v)  # type: ignore[return-value]
    m = re.fullmatch(r"hsla?\(\s*([\d.]+)(?:deg)?[\s,]+([\d.]+)%?[\s,]+([\d.]+)%?(?:[\s,/]+[\d.]+%?)?\s*\)", t)
    if m:
        return hsl_to_rgb(*(float(x) for x in m.groups()))
    raise ValueError(f"I don't know the colour '{text.strip()}'")


def describe(rgb, share: float | None = None) -> dict:
    rgb = tuple(clamp8(v) for v in rgb)
    h, s, l = rgb_to_hsl(rgb)
    L, c, oh = rgb_to_oklch(rgb)
    d = {"hex": hex_of(rgb), "rgb": "rgb(%d, %d, %d)" % rgb, "hsl": "hsl(%d, %d%%, %d%%)" % (round(h), round(s), round(l)),
         "oklch": "oklch(%d%% %.3f %d)" % (round(L * 100), c, round(oh)), "name": name_of(rgb)}
    if share is not None:
        d["share"] = round(share, 3)
    return d


def contrast_report(fg, bg) -> dict:
    ratio = wcag_ratio(fg, bg)
    lc = apca(fg, bg)
    return {"fg": hex_of(fg), "bg": hex_of(bg), "ratio": round(ratio, 2), "wcag": wcag_levels(ratio),
            "apca": round(lc, 1), "apca_note": apca_note(lc)}


# ================================================================ palette extraction

def kmeans_palette(img, k: int = 5, seed: int = 7, max_pixels: int = 20000) -> list[tuple[tuple[int, int, int], float]]:
    """Dominant colours of a PIL image: k-means++ in OKLab on a sample of the pixels. Most common first; each with its
    share of the picture (0..1). Deterministic for a given image."""
    arr = np.asarray(img.convert("RGB"), dtype=np.uint8).reshape(-1, 3)
    if len(arr) == 0:
        raise ValueError("the picture is empty")
    rng = np.random.default_rng(seed)
    if len(arr) > max_pixels:
        arr = arr[rng.choice(len(arr), max_pixels, replace=False)]
    uniq = np.unique(arr, axis=0)
    k = max(1, min(k, len(uniq)))
    pts = rgb_to_oklab(arr.astype(float))
    cent = [pts[rng.integers(len(pts))]]
    for _ in range(k - 1):  # k-means++: the next centre is likely far from the ones chosen so far
        d2 = np.min([((pts - c) ** 2).sum(1) for c in cent], axis=0)
        total = d2.sum()
        cent.append(pts[rng.choice(len(pts), p=d2 / total)] if total > 0 else pts[rng.integers(len(pts))])
    cent = np.array(cent)
    labels = np.zeros(len(pts), dtype=int)
    for _ in range(20):
        dist = ((pts[:, None, :] - cent[None, :, :]) ** 2).sum(2)
        labels = dist.argmin(1)
        new = np.array([pts[labels == i].mean(0) if (labels == i).any() else cent[i] for i in range(k)])
        if np.allclose(new, cent, atol=1e-5):
            cent = new
            break
        cent = new
    counts = np.bincount(labels, minlength=k)
    out = []
    for i in np.argsort(-counts):
        if counts[i]:
            out.append((tuple(clamp8(v) for v in oklab_to_rgb(cent[i])), counts[i] / len(pts)))
    return out  # type: ignore[return-value]


# ================================================================ screen access (adapters)

def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


def _out(*cmd: str, timeout: float = 10) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8").stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _grim(geo: str | None):
    from PIL import Image
    cmd = ["grim", *(["-g", geo] if geo else []), "-t", "png", "-"]
    p = subprocess.run(cmd, capture_output=True, timeout=15)
    if p.returncode != 0 or not p.stdout:
        raise RuntimeError("grim could not read the screen")
    return Image.open(io.BytesIO(p.stdout)).convert("RGB")


def _hypr_cursor() -> tuple[int, int] | None:
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not _have("hyprctl"):
        return None
    try:
        j = json.loads(_out("hyprctl", "cursorpos", "-j") or "{}")
        return int(j["x"]), int(j["y"])
    except (ValueError, KeyError, TypeError):
        return None


def _need_wayland_tools() -> None:
    if sys.platform == "darwin":
        raise RuntimeError("the colour picker is not available on macOS yet")
    if not _have("grim"):
        raise RuntimeError("the colour picker needs grim (Wayland); install it, or use Windows")


def _win_cursor_image(wait_click: bool, region: bool):
    from PIL import ImageGrab
    import ctypes
    import winsys
    u = ctypes.WinDLL("user32")
    if region:
        os.startfile("ms-screenclip:")  # noqa: S606
        before = ImageGrab.grabclipboard()
        sig = None if before is None or isinstance(before, list) else before.tobytes()[:4096]
        end = time.time() + 60
        while time.time() < end:
            time.sleep(0.4)
            cur = ImageGrab.grabclipboard()
            if cur is not None and not isinstance(cur, list) and cur.tobytes()[:4096] != sig:
                return cur.convert("RGB")
        raise RuntimeError("no area was selected")
    if wait_click:
        end = time.time() + 30
        while not (u.GetAsyncKeyState(0x01) & 0x8000):  # left button down
            if u.GetAsyncKeyState(0x1B) & 0x8000 or time.time() > end:
                raise RuntimeError("cancelled")
            time.sleep(0.02)
    with winsys._Dpi():
        class PT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]
        p = PT()
        u.GetCursorPos(ctypes.byref(p))
        return ImageGrab.grab(bbox=(p.x, p.y, p.x + 1, p.y + 1), all_screens=True).convert("RGB")


def grab_pixel(under_cursor: bool = True) -> tuple[int, int, int]:
    """One pixel: under the pointer now, or (under_cursor False) wherever the user clicks next."""
    if WIN:
        return tuple(_win_cursor_image(not under_cursor, False).getpixel((0, 0)))  # type: ignore[return-value]
    _need_wayland_tools()
    pos = _hypr_cursor() if under_cursor else None
    if pos:
        geo = f"{pos[0]},{pos[1]} 1x1"
    else:
        if not _have("slurp"):
            raise RuntimeError("picking a point needs slurp (or Hyprland, to read the pointer position)")
        geo = _out("slurp", "-p", timeout=60)
        if not geo:
            raise RuntimeError("cancelled")
    return tuple(_grim(geo).getpixel((0, 0)))  # type: ignore[return-value]


def grab_region(kind: str = "area"):
    """A PIL image of a dragged area, or of the whole screen."""
    if WIN:
        if kind == "area":
            return _win_cursor_image(False, True)
        import winsys
        return winsys.capture("screen").convert("RGB")
    _need_wayland_tools()
    if kind == "area":
        if not _have("slurp"):
            raise RuntimeError("picking an area needs slurp")
        geo = _out("slurp", timeout=60)
        if not geo:
            raise RuntimeError("cancelled")
        return _grim(geo)
    return _grim(None)


def copy_text(text: str) -> bool:
    try:
        if WIN:
            import winsys
            winsys.clipboard_set(text)
        elif _have("wl-copy"):
            subprocess.run(["wl-copy", text], timeout=3)
        elif _have("xclip"):
            subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, timeout=3, encoding="utf-8")
        else:
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


# ================================================================ requests

_HEX = r"(?:#[0-9a-f]{3,6}\b|\b[0-9a-f]{6}\b|rgb\([^)]*\)|hsl\([^)]*\))"
_COL = rf"({_HEX}|[a-z]+(?: [a-z]+)?)"
KEYWORDS = re.compile(r"colou?r|eyedropper|eye dropper|palette|contrast|swatch|dominant|colou?rs? ?blind|#[0-9a-f]{3,6}\b|^pick\b", re.I)
_SRC = r"(?:(this|the|a|an|my)\s+)?(region|area|selection|part|screen|whole screen|window|picture|image|screenshot)?"


def parse(text: str) -> dict | None:
    """Spoken/typed phrase -> {"do": "palette", "op": ..., ...} or None when it is not about colour tools."""
    t = re.sub(r"\s+", " ", text.strip().rstrip("?.!").strip())
    if not KEYWORDS.search(t):
        return None
    low = t.lower()
    cvd_word = re.search(r"colou?rs? ?blind|protan|deuteran|tritan|achromat|daltoni", low)
    # contrast between two colours
    m = (re.search(rf"contrast\s+(?:ratio\s+)?(?:between|of|for|check)?\s*{_COL}\s+(?:and|on|against|vs\.?|with|over|to)\s+{_COL}$", low)
         or re.search(rf"^(?:check|is)\s+{_COL}\s+(?:readable|legible|ok|okay|accessible)\s+(?:on|against|over)\s+{_COL}$", low)
         or re.search(rf"^(?:check\s+)?contrast\s+{_COL}\s+{_COL}$", low))
    if m and not cvd_word:
        return {"do": "palette", "op": "contrast", "fg": m.group(1), "bg": m.group(2)}
    if cvd_word:
        c = re.search(_HEX, low)
        kind = next((k for k in CVD_NAMES if k[:5] in low), "")
        if c:
            return {"do": "palette", "op": "sim", "color": c.group(0), "kind": kind}
        src = _source(t)
        return {"do": "palette", "op": "palette", "source": src[0], "path": src[1], "count": _count(low) or 5, "sim": True}
    if re.search(r"palette|swatches|dominant colou?rs|(?:extract|get|grab)\s+(?:the\s+)?colou?rs|colou?rs? (?:from|of|in)\b", low):
        src = _source(t)
        return {"do": "palette", "op": "palette", "source": src[0], "path": src[1], "count": _count(low) or 5, "sim": False}
    c = re.search(_HEX, low)
    if c and re.search(r"convert|what is|what's|show|to (?:hex|rgb|hsl|oklch)|as (?:hex|rgb|hsl|oklch)|format|colou?r", low):
        return {"do": "palette", "op": "show", "color": c.group(0)}
    if re.search(r"under (?:the |my )?(?:cursor|pointer|mouse)|at (?:the |my )?(?:cursor|pointer|mouse)|(?:cursor|pointer|mouse) (?:is )?(?:on|over)", low):
        return {"do": "palette", "op": "pick", "cursor": True}
    if re.search(r"eye ?dropper|(?:colou?r|color) pick|pick (?:a |the |that |this )?colou?r|(?:what|which) colou?r (?:is )?(?:this|that|here|there)|^pick$", low):
        return {"do": "palette", "op": "pick", "cursor": False}
    return None


def _count(low: str) -> int | None:
    words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
    m = re.search(r"\b(\d{1,2})[ -]colou?r|\b(\d{1,2}) (?:swatches|colou?rs)|\b(" + "|".join(words) + r")[ -]colou?r", low)
    if not m:
        return None
    v = next(g for g in m.groups() if g)
    return max(2, min(12, int(v) if v.isdigit() else words[v]))


def _source(text: str) -> tuple[str, str]:
    low = text.lower()
    m = re.search(r"(?:from|of|in)\s+(?:the\s+|this\s+|my\s+)?(?:file\s+|image\s+|picture\s+)?(~?/[^\"']+?|[a-z]:\\[^\"']+?|\"[^\"]+\"|'[^']+')\s*$", text, re.I)
    if m:
        return "file", m.group(1).strip("\"'")
    if re.search(r"whole screen|entire screen|full screen|\bscreen\b|desktop", low) and not re.search(r"region|area|selection", low):
        return "screen", ""
    return "area", ""


def _color_card(colors: list[dict], title: str, **extra) -> dict:
    return {"type": "palette", "title": title, "colors": colors, **extra}


def run(a: dict, emit=None) -> dict:
    """Do a parsed request. Returns {"say", "card"}; raises ValueError / RuntimeError with a sentence the user can read."""
    op = a.get("op", "pick")
    if op == "pick":
        rgb = grab_pixel(bool(a.get("cursor")))
        d = describe(rgb)
        copied = copy_text(d["hex"])
        return {"say": f"{d['hex']}, {d['name']}" + (", copied" if copied else ""),
                "card": _color_card([d], "Colour picked", copied=copied)}
    if op == "show":
        rgb = parse_color(a["color"])
        d = describe(rgb)
        copied = copy_text(d["hex"])
        return {"say": f"{d['hex']}  {d['rgb']}  {d['hsl']}  {d['oklch']}", "card": _color_card([d], d["name"].title(), copied=copied)}
    if op == "contrast":
        fg, bg = parse_color(a["fg"]), parse_color(a["bg"])
        rep = contrast_report(fg, bg)
        w = rep["wcag"]
        grade = "AAA" if w["aaa_normal"] else "AA" if w["aa_normal"] else "AA for large text only" if w["aa_large"] else "fails WCAG"
        return {"say": f"{rep['ratio']}:1, {grade}. APCA Lc {rep['apca']}",
                "card": _color_card([describe(fg), describe(bg)], "Contrast", contrast=rep)}
    if op == "sim":
        rgb = parse_color(a["color"])
        kinds = [a["kind"]] if a.get("kind") else list(CVD_NAMES)
        sims = {k: [hex_of(simulate(rgb, k))] for k in kinds}
        return {"say": "; ".join(f"{k}: {v[0]}" for k, v in sims.items()),
                "card": _color_card([describe(rgb)], "Colour-blind preview", sims=sims)}
    if op == "palette":
        src = a.get("source", "area")
        if src == "file":
            from PIL import Image
            path = os.path.expanduser(a.get("path", ""))
            if not os.path.isfile(path):
                raise ValueError(f"I can't find the picture {path}")
            img = Image.open(path)
        else:
            img = grab_region("screen" if src == "screen" else "area")
        pal = kmeans_palette(img, int(a.get("count") or 5))
        cols = [describe(c, s) for c, s in pal]
        sims = ({k: [hex_of(simulate(c, k)) for c, _ in pal] for k in CVD_NAMES} if a.get("sim") else None)
        copied = copy_text(", ".join(c["hex"] for c in cols))
        return {"say": f"{len(cols)} colours: " + " ".join(c["hex"] for c in cols) + (", copied" if copied else ""),
                "card": _color_card(cols, "Palette", copied=copied, source=src, **({"sims": sims} if sims else {}))}
    raise ValueError(f"unknown colour request {op}")
