"""One table of delivery platforms: frame size, frame-rate rule, length limit, loudness target, safe zones, preset hints.

[P12] contract: PLATFORMS {key: {label, width, height, fps, max_seconds, lufs, safe, preset_hints}} and ratio(key) -> "9:16".
Pure data and small helpers: no Premiere, no files. Limits are conservative published numbers from platform help pages
(they change; the table is the one place to edit). Safe zones are fractions of the frame that platform UI usually covers,
kept wide on purpose (top, bottom, left, right).
"""
from __future__ import annotations

import re
from math import gcd

# fps "match" = keep the sequence frame rate (no conversion). lufs = the loudness each platform normalises to.
PLATFORMS: dict[str, dict] = {
    "youtube": {"label": "YouTube", "width": 1920, "height": 1080, "fps": "match", "max_seconds": 12 * 3600, "lufs": -14.0,
                "safe": {"top": 0.05, "bottom": 0.05, "left": 0.05, "right": 0.05}, "mbps": 16, "ext": "mp4",
                "preset_hints": ["youtube 1080p full hd", "youtube 1080", "match source - high bitrate"]},
    "shorts": {"label": "YouTube Shorts", "width": 1080, "height": 1920, "fps": "match", "max_seconds": 180, "lufs": -14.0,
               "safe": {"top": 0.10, "bottom": 0.22, "left": 0.05, "right": 0.12}, "mbps": 12, "ext": "mp4",
               "preset_hints": ["youtube 1080p full hd", "vertical", "social", "match source - high bitrate"]},
    "reels": {"label": "Instagram Reels", "width": 1080, "height": 1920, "fps": "match", "max_seconds": 180, "lufs": -14.0,
              "safe": {"top": 0.14, "bottom": 0.25, "left": 0.06, "right": 0.12}, "mbps": 12, "ext": "mp4",
              "preset_hints": ["instagram", "vertical", "social", "match source - high bitrate"]},
    "tiktok": {"label": "TikTok", "width": 1080, "height": 1920, "fps": "match", "max_seconds": 600, "lufs": -14.0,
               "safe": {"top": 0.13, "bottom": 0.25, "left": 0.06, "right": 0.16}, "mbps": 12, "ext": "mp4",
               "preset_hints": ["tiktok", "vertical", "social", "match source - high bitrate"]},
    "story": {"label": "Instagram Story", "width": 1080, "height": 1920, "fps": "match", "max_seconds": 60, "lufs": -14.0,
              "safe": {"top": 0.14, "bottom": 0.20, "left": 0.05, "right": 0.05}, "mbps": 10, "ext": "mp4",
              "preset_hints": ["instagram", "vertical", "social", "match source - high bitrate"]},
    "square": {"label": "Square 1:1", "width": 1080, "height": 1080, "fps": "match", "max_seconds": 600, "lufs": -14.0,
               "safe": {"top": 0.06, "bottom": 0.10, "left": 0.05, "right": 0.05}, "mbps": 10, "ext": "mp4",
               "preset_hints": ["instagram", "social", "match source - high bitrate"]},
    "portrait45": {"label": "Portrait 4:5", "width": 1080, "height": 1350, "fps": "match", "max_seconds": 600, "lufs": -14.0,
                   "safe": {"top": 0.08, "bottom": 0.12, "left": 0.05, "right": 0.05}, "mbps": 10, "ext": "mp4",
                   "preset_hints": ["instagram", "social", "match source - high bitrate"]},
}

# Not a picture: the "also an audio only version" deliverable.
AUDIO = {"label": "Audio only", "ext": "wav", "lufs": -14.0}

# "all formats": one of each distinct frame size (reels/tiktok/story share the shorts size).
ALL_FORMATS = ["youtube", "shorts", "square", "portrait45"]

# What people say, most specific first. Order matters ("youtube shorts" before "youtube").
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
_AUDIO_RX = r"(?:also )?(?:an? )?(?:audio(?: only)?|wav|mp3|sound only)(?: version| file)?"
_ALIAS_RX = re.compile(r"(?<![a-z0-9])(?:" + "|".join(f"(?P<k{i}>{rx})" for i, (rx, _) in enumerate(_ALIASES))
                       + r"|(?P<audio>" + _AUDIO_RX + r"))(?![a-z0-9])", re.I)


def ratio_pair(key: str) -> tuple[int, int]:
    p = PLATFORMS[key]
    g = gcd(p["width"], p["height"])
    return p["width"] // g, p["height"] // g


def ratio(key: str) -> str:
    """'9:16' for shorts, '16:9' for youtube, '4:5' for portrait45."""
    n, d = ratio_pair(key)
    return f"{n}:{d}"


def ratio_label(key: str) -> str:
    """Safe in a file name: '9x16'."""
    return ratio(key).replace(":", "x")


def aspect(key: str) -> float:
    p = PLATFORMS[key]
    return p["width"] / p["height"]


def shape_matches(width: float, height: float, key: str, tol: float = 0.02) -> bool:
    """Is a sequence of this size already the shape of the platform?"""
    return bool(width and height) and abs(width / height - aspect(key)) <= tol


def canon(text) -> str | None:
    """'YouTube Shorts', 'reels', 'insta square', '4:5' -> a key of PLATFORMS (None for unknown or audio)."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("_", " "))
    if t in PLATFORMS:
        return t
    for rx, key in _ALIASES:
        if re.fullmatch(rx, t):
            return key
    return None


def parse_list(text) -> list[str]:
    """'youtube, reels and shorts' -> ['youtube','reels','shorts']; 'audio only' -> ['audio']; 'all formats' -> ALL_FORMATS.
    Keys are unique, in the order said."""
    t = re.sub(r"\s+", " ", str(text or "").lower())
    if re.search(r"\ball (?:the )?(?:formats|versions|sizes|platforms|ratios)\b|\beverything\b", t):
        return list(ALL_FORMATS)
    out: list[str] = []
    for m in _ALIAS_RX.finditer(t):
        if m.group("audio"):
            key = "audio"
        else:
            key = next(_ALIASES[i][1] for i in range(len(_ALIASES)) if m.group(f"k{i}"))
        if key not in out:
            out.append(key)
    return out


def safe_zone_px(key: str) -> dict:
    """The safe zone in pixels for the platform's own frame size."""
    p = PLATFORMS[key]
    s = p["safe"]
    return {"top": round(s["top"] * p["height"]), "bottom": round(s["bottom"] * p["height"]),
            "left": round(s["left"] * p["width"]), "right": round(s["right"] * p["width"])}
