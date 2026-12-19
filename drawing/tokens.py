"""Drawing colour tokens, read from shell/draw/DrawTokens.qml so there is one source of truth."""
from __future__ import annotations

import re
from pathlib import Path

QML = Path(__file__).resolve().parent.parent / "shell" / "draw" / "DrawTokens.qml"
_LINE = re.compile(r"//\s*token:\s*(\w+)\s+(#[0-9a-fA-F]{6,8})")

TOKENS: dict[str, str] = {m.group(1): m.group(2).lower() for m in _LINE.finditer(QML.read_text(encoding="utf-8"))}
NAMES = ("cyan", "violet", "amber", "danger", "ink", "dim")

DEFAULT_COLOR = {  # per shape; amber is for caution only
    "text": "ink", "label": "cyan", "callout": "cyan", "arrow": "cyan", "line": "cyan", "circle": "cyan",
    "ellipse": "cyan", "box": "cyan", "rbox": "cyan", "underline": "cyan", "highlight": "amber",
    "badge": "violet", "spotlight": "ink", "blur": "ink", "ink": "cyan", "measure": "violet",
}


def hex_of(color: str | None, shape: str = "") -> str:
    """#rrggbb (or #aarrggbb) for a token name or hex; the shape's default when empty."""
    c = (color or "").strip().lower() or DEFAULT_COLOR.get(shape, "cyan")
    if c in TOKENS:
        return TOKENS[c]
    return c if re.fullmatch(r"#(?:[0-9a-f]{6}|[0-9a-f]{8})", c) else TOKENS[DEFAULT_COLOR.get(shape, "cyan")]


def valid_color(color: str) -> bool:
    c = color.strip().lower()
    return c in TOKENS or bool(re.fullmatch(r"#(?:[0-9a-f]{6}|[0-9a-f]{8})", c))


def _lin(v: float) -> float:
    return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4


def _rgba(h: str) -> tuple[float, float, float, float]:
    h = h.lstrip("#")
    a = int(h[:2], 16) / 255 if len(h) == 8 else 1.0
    h = h[-6:]
    return int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255, a


def luminance(h: str) -> float:
    r, g, b, _ = _rgba(h)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast(fg: str, bg: str) -> float:
    a, b = luminance(fg), luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def over(fg: str, bg: str) -> str:
    """fg (with alpha) composited over opaque bg."""
    r, g, b, a = _rgba(fg)
    br, bg_, bb, _ = _rgba(bg)
    return "#%02x%02x%02x" % tuple(round((f * a + c * (1 - a)) * 255) for f, c in ((r, br), (g, bg_), (b, bb)))


def pill_text_color(pill: str) -> str:
    """Text colour for a pill: ink unless the pill is so light that dim or a dark navy reads better (>= 4.5:1)."""
    solid = over(pill, "#000000") if len(pill.lstrip("#")) == 8 else pill
    ink = TOKENS["ink"]
    if contrast(ink, solid) >= 4.5:
        return ink
    return "#101322"
