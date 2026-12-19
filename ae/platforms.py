"""One table of social delivery sizes for After Effects: frame size, frame-rate rule, conservative safe zones.

Numbers are copied from the Premiere worktree's editing/platforms.py so both apps agree (a test compares them when that
file is reachable). Pure data and small helpers: no After Effects, no files. Safe zones are fractions of the frame that
the platform's own UI usually covers (top, bottom, left, right), kept wide on purpose; apps change, edit them here.
"""
from __future__ import annotations

import re
from math import gcd

# fps "match" = keep the source comp's frame rate; a new comp with no source falls back to DEFAULT_FPS.
DEFAULT_FPS = 30.0

PLATFORMS: dict[str, dict] = {
    "youtube": {"label": "YouTube", "width": 1920, "height": 1080, "fps": "match",
                "safe": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05}},
    "shorts": {"label": "YouTube Shorts", "width": 1080, "height": 1920, "fps": "match",
               "safe": {"top": 0.10, "bottom": 0.22, "left": 0.05, "right": 0.12}},
    "reels": {"label": "Instagram Reels", "width": 1080, "height": 1920, "fps": "match",
              "safe": {"top": 0.14, "bottom": 0.25, "left": 0.06, "right": 0.12}},
    "tiktok": {"label": "TikTok", "width": 1080, "height": 1920, "fps": "match",
               "safe": {"top": 0.13, "bottom": 0.25, "left": 0.06, "right": 0.16}},
    "story": {"label": "Instagram Story", "width": 1080, "height": 1920, "fps": "match",
              "safe": {"top": 0.14, "bottom": 0.20, "left": 0.05, "right": 0.05}},
    "square": {"label": "Square 1:1", "width": 1080, "height": 1080, "fps": "match",
               "safe": {"top": 0.06, "bottom": 0.10, "left": 0.05, "right": 0.05}},
    "portrait45": {"label": "Portrait 4:5", "width": 1080, "height": 1350, "fps": "match",
                   "safe": {"top": 0.08, "bottom": 0.12, "left": 0.05, "right": 0.05}},
}

VERTICAL = ["shorts", "reels", "tiktok", "story"]          # the 9:16 platforms, one frame size
ALL_FORMATS = ["youtube", "shorts", "square", "portrait45"]  # one of each distinct frame size

# What people say, most specific first ("youtube shorts" before "youtube").
_ALIASES: list[tuple[str, str]] = [
    (r"you ?tube shorts?|yt shorts?|shorts?", "shorts"),
    (r"insta(?:gram)? reels?|reels?", "reels"),
    (r"tik ?tok", "tiktok"),
    (r"insta(?:gram)? stor(?:y|ies)|stor(?:y|ies)", "story"),
    (r"insta(?:gram)? portrait|portrait(?: 4[:x]5)?|4[:x]5", "portrait45"),
    (r"insta(?:gram)? square|square|1[:x]1", "square"),
    (r"vertical|9[:x]16", "shorts"),
    (r"you ?tube|yt|16[:x]9|horizontal|landscape|widescreen", "youtube"),
]
_ALIAS_RX = re.compile(r"(?<![a-z0-9])(?:" + "|".join(f"(?P<k{i}>{rx})" for i, (rx, _) in enumerate(_ALIASES))
                       + r")(?![a-z0-9])", re.I)


def ratio_pair(key: str) -> tuple[int, int]:
    p = PLATFORMS[key]
    g = gcd(p["width"], p["height"])
    return p["width"] // g, p["height"] // g


def ratio(key: str) -> str:
    """'9:16' for shorts, '16:9' for youtube, '4:5' for portrait45."""
    n, d = ratio_pair(key)
    return f"{n}:{d}"


def aspect(key: str) -> float:
    p = PLATFORMS[key]
    return p["width"] / p["height"]


def canon(text) -> str | None:
    """'YouTube Shorts', 'reels', 'insta square', '4:5' -> a key of PLATFORMS (None for unknown)."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("_", " "))
    if t in PLATFORMS:
        return t
    for rx, key in _ALIASES:
        if re.fullmatch(rx, t):
            return key
    return None


def parse_list(text) -> list[str]:
    """'youtube, reels and square' -> ['youtube','reels','square']; 'all social sizes' -> ALL_FORMATS. Unique, in order."""
    t = re.sub(r"\s+", " ", str(text or "").lower())
    if re.search(r"\ball (?:the )?(?:social )?(?:formats|versions|sizes|platforms|ratios)\b|\beverything\b", t):
        return list(ALL_FORMATS)
    out: list[str] = []
    for m in _ALIAS_RX.finditer(t):
        key = next(_ALIASES[i][1] for i in range(len(_ALIASES)) if m.group(f"k{i}"))
        if key not in out:
            out.append(key)
    return out


def from_size(width: float, height: float) -> str | None:
    """The platform whose frame is exactly this size, else None (1080x1920 -> 'shorts', the first of the 9:16 keys)."""
    for k, p in PLATFORMS.items():
        if p["width"] == int(width) and p["height"] == int(height):
            return k
    return None


def nearest(width: float, height: float) -> str:
    """The platform whose shape is closest to this frame (ties: the table's order)."""
    a = width / height if height else 1.0
    return min(PLATFORMS, key=lambda k: abs(aspect(k) - a))


def safe_fractions(keys) -> dict:
    """One conservative box for several platforms: the widest margin on each side."""
    keys = [keys] if isinstance(keys, str) else list(keys)
    return {s: max(PLATFORMS[k]["safe"][s] for k in keys) for s in ("top", "bottom", "left", "right")}


def safe_zone_px(key: str, width: int | None = None, height: int | None = None) -> dict:
    """Margins in pixels for a frame (the platform's own size unless width and height are given)."""
    p = PLATFORMS[key]
    return fractions_px(p["safe"], width or p["width"], height or p["height"])


def fractions_px(safe: dict, width: int, height: int) -> dict:
    return {"top": round(safe["top"] * height), "bottom": round(safe["bottom"] * height),
            "left": round(safe["left"] * width), "right": round(safe["right"] * width)}


def safe_rect(key_or_fractions, width: int | None = None, height: int | None = None) -> dict:
    """The safe rectangle {x, y, w, h} in pixels: the part of the frame no platform UI covers."""
    if isinstance(key_or_fractions, str):
        safe, w, h = PLATFORMS[key_or_fractions]["safe"], width or PLATFORMS[key_or_fractions]["width"], height or PLATFORMS[key_or_fractions]["height"]
    else:
        safe, w, h = key_or_fractions, width, height
    m = fractions_px(safe, w, h)
    return {"x": m["left"], "y": m["top"], "w": w - m["left"] - m["right"], "h": h - m["top"] - m["bottom"]}
