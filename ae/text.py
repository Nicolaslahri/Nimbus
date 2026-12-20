"""Text in After Effects: add and style text, text animators, motion presets, lower thirds, price tags, kinetic words.

  "add text hello" / "lower third with name rahul sharma, founder" / "price tag 499 rupees" / "price 499 was 699" /
  "add a sale badge 30 percent off" / "change the text to <x>" / "make the text bigger" / "make it bold yellow" /
  "typewriter this" / "fade in word by word" / "pop the words in" / "animate the text out" / "tracking in" /
  "highlight the word free" / "which fonts are missing" / "text ko word by word lao"
  tools ae_text (add, blocks, edit, read, fonts, kinetic), ae_text_animate (raw animators), ae_text_preset (named motion).

Host side: integrations/aftereffects/panel/src/host/nimbus/text.jsx (aeTextAdd, aeTextSet, aeTextRead, aeTextFonts,
aeTextAnimate, aeTextTree, aeTextBox, aeTextInOut, aeTextProbe). A TextDocument is always written whole; every change is one
aeBatch round trip inside one undo group. Brand font and colours: ~/.nimbus/brand.json.
Anything the host marks VERIFY ON LAPTOP is checked by tools/smoke_checks/ae_text.py.
"""
from __future__ import annotations

import json
import os
import re

from .core import SkillError, command, tool

try:                                                    # A06 owns it; the numbers below only cover a missing file
    from . import platforms
except Exception:  # noqa: BLE001
    platforms = None

_FALLBACK_SAFE = {"youtube": (0.05, 0.05, 0.05, 0.05), "shorts": (0.10, 0.22, 0.05, 0.12), "reels": (0.14, 0.25, 0.06, 0.12),
                  "tiktok": (0.13, 0.25, 0.06, 0.16), "story": (0.14, 0.20, 0.05, 0.05), "square": (0.06, 0.10, 0.05, 0.05),
                  "portrait45": (0.08, 0.12, 0.05, 0.05)}

# ================================================================ brand

BRAND_PATH = os.path.join(os.path.expanduser("~"), ".nimbus", "brand.json")
DEFAULT_BRAND = {"font": "ArialMT", "bold_font": "Arial-BoldMT", "fallback_fonts": ["ArialMT"], "text": "#FFFFFF", "accent": "#FFD400",
                 "bg": "#111111", "badge": "#E5322D", "muted": "#B8B8B8", "dark": "#000000", "currency": "INR"}


def hex_rgb(value, default=(1.0, 1.0, 1.0)) -> list[float]:
    """'#FFD400' / 'ffd400' / 'rgb' list -> [r, g, b] in 0..1."""
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        v = [float(x) for x in value[:3]]
        return [round(x / 255, 4) if max(v) > 1 else x for x in v]
    s = str(value or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", s):
        return list(default)
    return [round(int(s[i:i + 2], 16) / 255, 4) for i in (0, 2, 4)]


def brand(path: str | None = None) -> dict:
    """Brand defaults from ~/.nimbus/brand.json (flat keys, or {"fonts": {...}, "colors": {...}}); anything missing falls back."""
    out = dict(DEFAULT_BRAND)
    try:
        with open(path or BRAND_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if isinstance(data, dict):
        flat = dict(data)
        for group in ("fonts", "colors", "colours"):
            if isinstance(data.get(group), dict):
                flat.update(data[group])
        if flat.get("regular"):
            flat.setdefault("font", flat["regular"])
        if flat.get("bold"):
            flat.setdefault("bold_font", flat["bold"])
        for k in out:
            if flat.get(k):
                out[k] = flat[k]
        if isinstance(flat.get("fallback_fonts"), list):
            out["fallback_fonts"] = [str(x) for x in flat["fallback_fonts"]]
    return out


def _fonts(b: dict, bold: bool = False) -> dict:
    main = b["bold_font"] if bold else b["font"]
    fb = list(dict.fromkeys(f for f in [b["font"], *b.get("fallback_fonts", [])] if f != main))
    return {"font": main, "fallbackFonts": fb}


# ================================================================ safe zones and layout

def platform_key(comp: dict | None, hint: str | None = None) -> str:
    """The platform whose safe zone applies: an explicit hint, else the comp's own shape."""
    if hint and platforms:
        k = platforms.canon(hint)
        if k:
            return k
    if hint and hint in _FALLBACK_SAFE:
        return hint
    if comp and platforms:
        return platforms.from_size(comp["width"], comp["height"]) or platforms.nearest(comp["width"], comp["height"])
    if comp:
        w, h = comp["width"], comp["height"]
        return "youtube" if w >= h * 1.2 else "square" if abs(w - h) < h * 0.1 else "shorts"
    return "youtube"


def safe_px(comp: dict, key: str | None = None) -> dict:
    """Safe-zone margins in pixels for this comp: {top, bottom, left, right}."""
    key = key or platform_key(comp)
    if platforms and key in platforms.PLATFORMS:
        frac = platforms.PLATFORMS[key]["safe"]
    else:
        t, b, l, r = _FALLBACK_SAFE.get(key, _FALLBACK_SAFE["youtube"])
        frac = {"top": t, "bottom": b, "left": l, "right": r}
    return {"top": round(frac["top"] * comp["height"]), "bottom": round(frac["bottom"] * comp["height"]),
            "left": round(frac["left"] * comp["width"]), "right": round(frac["right"] * comp["width"])}


def est_width(text: str, size: float, bold: bool = False) -> float:
    """A rough text width in pixels (host measures the real one): about 0.55 em a character, wider for capitals."""
    w = 0.0
    for ch in str(text):
        w += (0.72 if ch.isupper() or ch.isdigit() else 0.3 if ch in " .,'!|il" else 0.55)
    return w * size * (1.08 if bold else 1.0)


def lower_third_layout(w: int, h: int, safe: dict, name: str, role: str = "", size: float | None = None,
                       pad: tuple = (28, 14, 28, 14)) -> dict:
    """Where the lower third goes: left edge and bottom edge of the safe rectangle. Returns pixel positions for the two
    baselines (left-justified text), the sizes and the box rectangle (left, top, right, bottom) it will occupy."""
    base = size or round(min(w, h) * 0.058)
    avail = w - safe["left"] - safe["right"]
    pl, pt, pr, pb = pad
    name_size, role_size = float(base), float(round(base * 0.55))
    need = max(est_width(name, name_size, True), est_width(role, role_size) if role else 0) + pl + pr
    if need > avail * 0.9:                                  # long names shrink instead of crossing the safe zone
        k = (avail * 0.9) / need
        name_size, role_size = round(name_size * k), round(role_size * k)
        need = max(est_width(name, name_size, True), est_width(role, role_size) if role else 0) + pl + pr
    gap = role_size * 0.35 if role else 0
    height = pt + name_size * 1.15 + (gap + role_size * 1.15 if role else 0) + pb
    left = safe["left"]
    bottom = h - safe["bottom"]
    top = bottom - height
    name_y = top + pt + name_size * 0.9
    role_y = name_y + gap + role_size * 1.05 if role else None
    return {"nameSize": name_size, "roleSize": role_size, "namePos": [left + pl, round(name_y, 1)],
            "rolePos": [left + pl, round(role_y, 1)] if role else None, "box": [left, round(top, 1), round(left + need, 1), bottom],
            "pad": list(pad)}


# ================================================================ prices

CURRENCIES = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "AED": "AED ", "JPY": "¥"}
_CUR_WORDS = [(r"rupees?|rs\.?|inr|₹|rupaye|rupay", "INR"), (r"dollars?|usd|\$|bucks", "USD"), (r"euros?|eur|€", "EUR"),
              (r"pounds?|gbp|£", "GBP"), (r"dirhams?|aed", "AED")]


def parse_amount(v) -> float:
    """'1,499' / '499.50' / 499 -> float. Raises SkillError for anything else."""
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d.]", "", str(v or ""))
    if not s or s == ".":
        raise SkillError(f"{v!r} is not a price")
    return float(s)


def _group_indian(digits: str) -> str:
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts + [tail])


def fmt_price(amount, currency: str = "INR", symbol: bool = True) -> str:
    """499 -> '₹499', 1499 -> '₹1,499', 1299999 -> '₹12,99,999' (Indian grouping for INR, thousands for the rest)."""
    a = parse_amount(amount)
    cur = (currency or "INR").upper()
    whole = abs(a) == int(abs(a))
    body = f"{int(round(abs(a)))}" if whole else f"{abs(a):.2f}"
    ip, _, fp = body.partition(".")
    ip = _group_indian(ip) if cur == "INR" else f"{int(ip):,}"
    text = ip + (f".{fp}" if fp else "")
    if a < 0:
        text = "-" + text
    return (CURRENCIES.get(cur, cur + " ") + text) if symbol else text


def pct_off(price, was) -> int:
    p, w = parse_amount(price), parse_amount(was)
    if w <= 0 or p >= w:
        raise SkillError(f"the compare price ({fmt_price(w)}) must be higher than the price ({fmt_price(p)})")
    return int(round((w - p) / w * 100))


def currency_from(text: str, default: str = "INR") -> str:
    t = str(text or "").lower()
    for rx, cur in _CUR_WORDS:
        if re.search(rf"(?<![a-z])(?:{rx})(?![a-z])" if rx[0].isalpha() else rx, t):
            return cur
    return default


# ================================================================ presets: the parameter tables

UNITS = ("chars", "words", "lines")
SMOOTHNESS = {"typewriter": 0, "fade_up_word": 100, "fade_in_char": 100, "slide_up_line": 0, "pop_word": 0, "tracking_in": 0,
              "blur_in": 0, "wipe_line": 60, "random_fade": 0}

# kind "sweep": a range selector moves over the units (start keyed to reveal, end keyed to hide), one animator holds the look.
# kind "whole": the animator covers all text and its own properties are keyed (tracking, blur).
# props: (matchName, value) pairs; per_unit: seconds between units; total is clamped to [min_s, max_s] unless a duration is given.
PRESETS: dict[str, dict] = {
    "typewriter": {"label": "typewriter", "kind": "sweep", "unit": "chars", "per_unit": 0.05, "min_s": 0.4, "max_s": 4.0,
                   "props": [("ADBE Text Opacity", 0)], "shape": "square", "interp": "linear",
                   "aliases": ["type on", "type writer", "typing"]},
    "fade_up_word": {"label": "fade up by word", "kind": "sweep", "unit": "words", "per_unit": 0.18, "min_s": 0.5, "max_s": 3.0,
                     "props": [("ADBE Text Opacity", 0), ("ADBE Text Position 3D", [0, 40, 0])], "shape": "square", "interp": "easy",
                     "aliases": ["fade up", "word by word", "fade in word by word"]},
    "fade_in_char": {"label": "fade in by character", "kind": "sweep", "unit": "chars", "per_unit": 0.04, "min_s": 0.5, "max_s": 3.0,
                     "props": [("ADBE Text Opacity", 0)], "shape": "square", "interp": "easy",
                     "aliases": ["letter by letter", "character by character", "fade in by letter"]},
    "slide_up_line": {"label": "slide up by line", "kind": "sweep", "unit": "lines", "per_unit": 0.35, "min_s": 0.5, "max_s": 3.0,
                      "props": [("ADBE Text Opacity", 0), ("ADBE Text Position 3D", [0, 60, 0])], "shape": "square", "interp": "easy",
                      "aliases": ["line by line", "slide up"]},
    "pop_word": {"label": "pop by word", "kind": "sweep", "unit": "words", "per_unit": 0.15, "min_s": 0.4, "max_s": 3.0,
                 "props": [("ADBE Text Opacity", 0), ("ADBE Text Scale 3D", [60, 60, 100])], "shape": "square", "interp": "easy",
                 "pulse": {"scale": 118, "width_units": 2}, "aliases": ["pop", "pop in", "word pop"]},
    "tracking_in": {"label": "tracking in", "kind": "whole", "min_s": 1.0, "max_s": 1.0, "interp": "easy",
                    "props": [("ADBE Text Tracking Amount", {"from": 60, "to": 0}), ("ADBE Text Opacity", {"from": 0, "to": 100})],
                    "aliases": ["tracking"]},
    "blur_in": {"label": "blur in", "kind": "whole", "min_s": 0.8, "max_s": 0.8, "interp": "easy",
                "props": [("ADBE Text Blur", {"from": [30, 30], "to": [0, 0]}), ("ADBE Text Opacity", {"from": 0, "to": 100})],
                "aliases": ["blur"]},
    "wipe_line": {"label": "wipe by line", "kind": "sweep", "unit": "lines", "per_unit": 0.4, "min_s": 0.5, "max_s": 3.0,
                  "props": [("ADBE Text Opacity", 0), ("ADBE Text Position 3D", [-80, 0, 0])], "shape": "square", "interp": "easy",
                  "aliases": ["wipe"]},
    "random_fade": {"label": "random fade", "kind": "sweep", "unit": "chars", "per_unit": 0.04, "min_s": 0.5, "max_s": 2.5,
                    "props": [("ADBE Text Opacity", 0)], "shape": "square", "interp": "easy", "randomize": True,
                    "aliases": ["random"]},
}

_PRESET_WORDS = [  # (regex on a normalized phrase, preset); first hit wins
    (r"type ?writer|type on|typing", "typewriter"), (r"pop", "pop_word"), (r"tracking", "tracking_in"), (r"blur", "blur_in"),
    (r"random", "random_fade"), (r"wipe", "wipe_line"), (r"line by line|slide up|by line", "slide_up_line"),
    (r"letter|char", "fade_in_char"), (r"word", "fade_up_word"), (r"fade up", "fade_up_word")]


def preset_name(text: str) -> str | None:
    t = str(text or "").lower().replace("-", " ").replace("_", " ")
    if t.replace(" ", "_") in PRESETS:
        return t.replace(" ", "_")
    for rx, name in _PRESET_WORDS:
        if re.search(rx, t):
            return name
    return None


def count_units(text: str, unit: str) -> int:
    """How many characters / words / lines After Effects will see (line breaks are not characters)."""
    lines = [l for l in re.split(r"[\r\n]+", str(text)) if l.strip()]
    if unit == "lines":
        return max(1, len(lines))
    if unit == "words":
        return max(1, len(str(text).split()))
    return max(1, len(re.sub(r"[\r\n]", "", str(text))))


def sweep_duration(preset: dict, n: int, duration: float | None, per_unit: float | None) -> float:
    """Seconds the selector takes to cross all units: n * per_unit clamped to the preset's window, or the given duration."""
    if duration is not None:
        return round(max(0.1, float(duration)), 4)
    per = float(per_unit) if per_unit else preset.get("per_unit", 0.1)
    return round(min(preset["max_s"], max(preset["min_s"], n * per)), 4)


def sweep_keys(direction: str, t0: float, dur: float, interp: str = "linear") -> dict:
    """Range-selector keys. In: Start 0 -> 100 (the hidden part shrinks from the left, so text appears left to right).
    Out: End 0 -> 100 with Start at 0 (the hidden part grows from the left, so text leaves left to right)."""
    a, b = (0, 100)
    keys = [{"t": round(t0, 4), "v": a, "interp": interp}, {"t": round(t0 + dur, 4), "v": b, "interp": interp}]
    return {"startKeys": keys} if direction == "in" else {"endKeys": keys}


def pulse_keys(n_units: int, width_units: float, t0: float, dur: float, interp: str = "easy") -> dict:
    """A narrow triangle-shaped window that rides the reveal front: width_units of the text wide, offset keyed so its centre
    sits on Start's position (offset = 100 f - W/2 for progress f), until the window has left the text (offset 100)."""
    w = round(min(100.0, 100.0 * width_units / max(1, n_units)), 3)
    t_end = t0 + dur * (1 + w / 200.0)
    return {"end": w, "offsetKeys": [{"t": round(t0, 4), "v": round(-w / 2, 3), "interp": interp},
                                    {"t": round(t_end, 4), "v": 100, "interp": interp}], "width": w, "tEnd": round(t_end, 4)}


def _props(items, direction: str, t0: float, dur: float, interp: str, start_dir: str = "in") -> list[dict]:
    out = []
    for match, v in items:
        if isinstance(v, dict):                 # keyed property: from -> to (or reversed for out)
            a, b = (v["from"], v["to"]) if direction == "in" else (v["to"], v["from"])
            out.append({"match": match, "keys": [{"t": round(t0, 4), "v": a, "interp": interp},
                                                 {"t": round(t0 + dur, 4), "v": b, "interp": interp}]})
        else:
            out.append({"match": match, "value": v})
    return out


def preset_spec(name: str, text: str, direction: str = "in", start: float = 0.0, duration: float | None = None,
                per_unit: float | None = None, unit: str | None = None) -> dict:
    """One preset -> the aeTextAnimate spec body {animators, units, duration, unit} for this text. Pure: no After Effects."""
    key = preset_name(name)
    if not key or key not in PRESETS:
        raise SkillError(f"no text preset called {name!r}; I have {', '.join(PRESETS)}")
    if direction not in ("in", "out"):
        raise SkillError("direction is in or out")
    p = PRESETS[key]
    if p["kind"] == "whole":
        dur = round(float(duration) if duration else p["min_s"], 4)
        sel = {"units": "percent", "basedOn": "chars", "shape": "square", "start": 0, "end": 100}
        return {"preset": key, "direction": direction, "unit": "all", "units": 1, "duration": dur, "t0": round(start, 4),
                "animators": [{"name": f"{p['label']} {direction}", "props": _props(p["props"], direction, start, dur, p["interp"]),
                               "selector": sel}]}
    u = unit if unit in UNITS else p["unit"]
    n = count_units(text, u)
    dur = sweep_duration(p, n, duration, per_unit)
    sel: dict = {"units": "percent", "basedOn": u, "shape": p["shape"], "smoothness": SMOOTHNESS.get(key, 0),
                 "easeHigh": 0, "easeLow": 0}
    if p.get("randomize"):
        sel["randomize"] = True
        sel["seed"] = 1
    if direction == "in":
        sel["end"] = 100
    else:
        sel["start"] = 0
    sel.update(sweep_keys(direction, start, dur, p["interp"]))
    animators = [{"name": f"{p['label']} {direction}", "props": _props(p["props"], direction, start, dur, p["interp"]), "selector": sel}]
    if p.get("pulse") and direction == "in":
        pk = pulse_keys(n, p["pulse"]["width_units"], start, dur, p["interp"])
        animators.append({"name": f"{p['label']} pulse", "props": [{"match": "ADBE Text Scale 3D",
                          "value": [p["pulse"]["scale"], p["pulse"]["scale"], 100]}],
                          "selector": {"units": "percent", "basedOn": u, "shape": "triangle", "start": 0, "end": pk["end"],
                                       "offsetKeys": pk["offsetKeys"]}})
        dur = max(dur, round(pk["tEnd"] - start, 4))
    return {"preset": key, "direction": direction, "unit": u, "units": n, "duration": dur, "t0": round(start, 4), "animators": animators}


def find_word(text: str, word: str, occurrence: int = 1) -> tuple[int, str]:
    """(index among the words, the word as written). Punctuation and case are ignored. SkillError when it is not there."""
    want = re.sub(r"[^\w]", "", str(word).lower())
    hits = [(i, w) for i, w in enumerate(str(text).split()) if re.sub(r"[^\w]", "", w.lower()) == want]
    if not want or len(hits) < occurrence:
        words = ", ".join(str(text).split()[:8])
        raise SkillError(f"the text has no word {word!r} ({words})")
    return hits[occurrence - 1]


def highlight_spec(text: str, word: str, color, start: float = 0.0, at: float | None = None, occurrence: int = 1) -> dict:
    """A Fill Color animator on one word. at: the word turns on at that time (hold keys), else it is highlighted throughout."""
    idx, shown = find_word(text, word, occurrence)
    sel = {"units": "index", "basedOn": "words", "shape": "square", "smoothness": 0, "start": idx}
    if at is None:
        sel["end"] = idx + 1
    else:
        sel["endKeys"] = [{"t": round(start, 4), "v": idx, "interp": "hold"}, {"t": round(at, 4), "v": idx + 1, "interp": "hold"}]
    return {"preset": "highlight_word", "word": shown, "index": idx, "unit": "words", "units": count_units(text, "words"),
            "animators": [{"name": f"highlight {shown}", "props": [{"match": "ADBE Text Fill Color", "value": list(color) + [1]}],
                           "selector": sel}]}


# ================================================================ kinetic words (Whisper words in, one layer per line)

def group_lines(words: list[dict], max_words: int = 4, max_chars: int = 24, gap: float = 0.7, hold: float = 0.35) -> list[dict]:
    """[{text|word, start, end}] -> lines [{text, start, end, words:[{text, start, end}]}]. A new line starts after max_words
    words, max_chars characters or a pause of gap seconds; a line stays up hold seconds after its last word."""
    rows = []
    for w in words or []:
        t = str(w.get("text", w.get("word", ""))).strip()
        if not t:
            continue
        s = float(w["start"])
        e = float(w.get("end", s + 0.3))
        rows.append({"text": t, "start": s, "end": max(e, s + 0.05)})
    rows.sort(key=lambda r: r["start"])
    lines, cur = [], []
    for r in rows:
        chars = sum(len(x["text"]) + 1 for x in cur) + len(r["text"])
        if cur and (len(cur) >= max_words or chars > max_chars or r["start"] - cur[-1]["end"] > gap):
            lines.append(cur)
            cur = []
        cur.append(r)
    if cur:
        lines.append(cur)
    out = []
    for i, ln in enumerate(lines):
        end = ln[-1]["end"] + hold
        if i + 1 < len(lines):
            end = min(end, lines[i + 1][0]["start"])        # never overlap the next line
        out.append({"text": " ".join(x["text"] for x in ln), "start": round(ln[0]["start"], 4), "end": round(max(end, ln[-1]["end"]), 4),
                    "words": ln})
    return out


def kinetic_spec(line: dict, style: str, colors: dict) -> list[dict]:
    """Animators for one line: hold keys on the index range, so word i switches on exactly at its own time.
    pop: words appear at their time and the newest one is enlarged for a moment. reveal: appear only.
    highlight: all words show, the one being spoken takes the accent colour."""
    words, n = line["words"], len(line["words"])
    first = lambda i: {"t": round(words[i]["start"], 4), "interp": "hold"}   # noqa: E731
    if style == "highlight":
        keys_s = [dict(first(i), v=i) for i in range(n)]
        keys_e = [dict(first(i), v=i + 1) for i in range(n)]
        return [{"name": "speaking word", "props": [{"match": "ADBE Text Fill Color", "value": list(colors["accent"]) + [1]}],
                 "selector": {"units": "index", "basedOn": "words", "shape": "square", "smoothness": 0, "startKeys": keys_s, "endKeys": keys_e}}]
    reveal = {"name": "words appear", "props": [{"match": "ADBE Text Opacity", "value": 0}],
              "selector": {"units": "index", "basedOn": "words", "shape": "square", "smoothness": 0, "end": n,
                           "startKeys": [dict(first(i), v=i + 1) for i in range(n)]}}
    if style == "reveal":
        return [reveal]
    flash = 0.18
    ks = [dict(first(i), v=i) for i in range(n)] + [{"t": round(words[i]["start"] + flash, 4), "v": n, "interp": "hold"} for i in range(n)]
    ke = [dict(first(i), v=i + 1) for i in range(n)] + [{"t": round(words[i]["start"] + flash, 4), "v": n, "interp": "hold"} for i in range(n)]
    ks.sort(key=lambda k: k["t"])
    ke.sort(key=lambda k: k["t"])
    # one pulse per word: the range [i, i+1] at the word's start, parked at the end (n, n) a moment later
    return [reveal, {"name": "newest word pops", "props": [{"match": "ADBE Text Scale 3D", "value": [118, 118, 100]}],
                     "selector": {"units": "index", "basedOn": "words", "shape": "square", "smoothness": 0, "startKeys": ks, "endKeys": ke}}]


# ================================================================ steps for the blocks (pure; the handlers run them)

def _uniq(taken: set, base: str) -> str:
    name, i = base, 2
    while name in taken:
        name, i = f"{base} {i}", i + 1
    taken.add(name)
    return name


def _size_for(comp: dict, factor: float) -> float:
    return float(round(min(comp["width"], comp["height"]) * factor))


def add_spec(comp: dict, text: str, b: dict, *, name: str | None = None, size: float | None = None, color=None, bold: bool = True,
             platform: str | None = None, start: float | None = None, duration: float | None = None, justify: str = "center",
             place: dict | None = None, box: list | None = None, **extra) -> dict:
    """The aeTextAdd spec for plain text: brand font, centred in the platform's safe rectangle unless place says otherwise."""
    safe = safe_px(comp, platform_key(comp, platform))
    spec = {"text": text, "name": name or f"Nimbus {text[:24]}", "fontSize": size or _size_for(comp, 0.07), "fill": list(color or hex_rgb(b["text"])),
            "justify": justify, "place": place or {"snap": {"h": "center", "v": "middle"}, "safe": safe},
            "undoLabel": "Nimbus add text", **_fonts(b, bold)}
    if start is not None:
        spec["start"] = start
    if duration is not None:
        spec["duration"] = duration
    if box:
        spec["box"] = box
    spec.update(extra)
    return spec


def lower_third_steps(comp: dict, name: str, role: str, b: dict, taken: set, platform: str | None = None,
                      start: float | None = None, duration: float = 4.0) -> tuple[list, dict]:
    key = platform_key(comp, platform)
    safe = safe_px(comp, key)
    lay = lower_third_layout(comp["width"], comp["height"], safe, name, role)
    n_name, n_role, n_box = _uniq(taken, "Nimbus LT Name"), _uniq(taken, "Nimbus LT Role"), _uniq(taken, "Nimbus LT Box")
    timing = {k: v for k, v in (("start", start), ("duration", duration)) if v is not None}
    steps = [("aeTextAdd", dict(timing, text=name, name=n_name, fontSize=lay["nameSize"], fill=hex_rgb(b["text"]), justify="left",
                                place={"pos": lay["namePos"], "safe": safe}, undoLabel="Nimbus lower third", **_fonts(b, True)))]
    targets = [n_name]
    if role:
        steps.append(("aeTextAdd", dict(timing, text=role, name=n_role, fontSize=lay["roleSize"], fill=hex_rgb(b["accent"]), justify="left",
                                        place={"pos": lay["rolePos"], "safe": safe}, **_fonts(b, False))))
        targets.append(n_role)
    steps.append(("aeTextBox", {"targets": targets, "name": n_box, "padding": lay["pad"], "fill": hex_rgb(b["bg"]), "opacity": 88,
                                "roundness": 6}))
    steps.append(("aeTextInOut", {"layers": [n_name] + ([n_role] if role else []) + [n_box], "inKind": "slide_right", "outKind": "fade",
                                  "inDur": 0.45, "outDur": 0.35, "distance": 80}))
    return steps, {"platform": key, "layout": lay, "layers": [n_box] + targets}


def price_tag_steps(comp: dict, price, b: dict, taken: set, was=None, currency: str | None = None, badge=None,
                    platform: str | None = None, start: float | None = None, duration: float = 4.0) -> tuple[list, dict]:
    cur = currency or b.get("currency", "INR")
    key = platform_key(comp, platform)
    safe = safe_px(comp, key)
    price_text = fmt_price(price, cur)
    n_price, n_box = _uniq(taken, "Nimbus Price"), _uniq(taken, "Nimbus Price Box")
    size = _size_for(comp, 0.11)
    timing = {k: v for k, v in (("start", start), ("duration", duration)) if v is not None}
    steps = [("aeTextAdd", dict(timing, text=price_text, name=n_price, fontSize=size, fill=hex_rgb(b["accent"]), justify="left",
                                place={"snap": {"h": "center", "v": "bottom", "margin": round(comp["height"] * 0.06)}, "safe": safe},
                                undoLabel="Nimbus price tag", **_fonts(b, True)))]
    targets, layers, info = [n_price], [n_price], {"price": price_text}
    pct = None
    if was is not None:
        was_text = fmt_price(was, cur)
        n_was, n_strike = _uniq(taken, "Nimbus Price Was"), _uniq(taken, "Nimbus Price Strike")
        steps.append(("aeTextAdd", dict(timing, text=was_text, name=n_was, fontSize=round(size * 0.5), fill=hex_rgb(b["muted"]), justify="left",
                                        place={"rel": {"to": n_price, "side": "right", "gap": round(size * 0.3), "align": "bottom"}, "safe": safe},
                                        **_fonts(b, False))))
        targets.append(n_was)
        layers.append(n_was)
        info["was"] = was_text
        pct = pct_off(price, was)
    if badge is not False and (badge or pct is not None):
        label = badge if isinstance(badge, str) else f"-{pct}%"
        n_bt, n_bb = _uniq(taken, "Nimbus Price Badge"), _uniq(taken, "Nimbus Price Badge Box")
        steps.append(("aeTextAdd", dict(timing, text=label, name=n_bt, fontSize=round(size * 0.42), fill=hex_rgb("#FFFFFF"), justify="left",
                                        place={"rel": {"to": n_price, "side": "above", "gap": round(size * 0.35), "align": "start"}, "safe": safe},
                                        **_fonts(b, True))))
        info["badge"] = label
        badge_layers = [n_bt]
    else:
        badge_layers = []
    steps.append(("aeTextBox", {"targets": targets, "name": n_box, "padding": [34, 18, 34, 18], "fill": hex_rgb(b["bg"]), "opacity": 90,
                                "roundness": 22}))
    layers.insert(0, n_box)
    if badge_layers:
        steps.append(("aeTextBox", {"targets": badge_layers, "name": n_bb, "padding": [18, 8, 18, 8], "fill": hex_rgb(b["badge"]), "roundness": 40}))
        layers = [n_bb] + layers + badge_layers
    if was is not None:
        steps.append(("aeTextBox", {"targets": [n_was], "kind": "strike", "name": n_strike, "fill": hex_rgb(b["badge"]), "thickness": max(3, round(size * 0.05))}))
        layers.append(n_strike)
    steps.append(("aeTextInOut", {"layers": layers, "inKind": "pop", "outKind": "fade", "inDur": 0.45, "outDur": 0.3}))
    info.update(platform=key, pct=pct, layers=layers)
    return steps, info


def sale_badge_steps(comp: dict, label: str, b: dict, taken: set, platform: str | None = None, start: float | None = None,
                     duration: float = 4.0) -> tuple[list, dict]:
    key = platform_key(comp, platform)
    safe = safe_px(comp, key)
    n_t, n_b = _uniq(taken, "Nimbus Badge"), _uniq(taken, "Nimbus Badge Box")
    timing = {k: v for k, v in (("start", start), ("duration", duration)) if v is not None}
    size = _size_for(comp, 0.05)
    steps = [("aeTextAdd", dict(timing, text=label, name=n_t, fontSize=size, fill=hex_rgb("#FFFFFF"), justify="center",
                                place={"snap": {"h": "right", "v": "top", "margin": round(size * 0.9)}, "safe": safe},
                                undoLabel="Nimbus sale badge", **_fonts(b, True))),
             ("aeTextBox", {"targets": [n_t], "name": n_b, "padding": [26, 20, 26, 20], "fill": hex_rgb(b["badge"]), "roundness": 200}),
             ("aeTextInOut", {"layers": [n_b, n_t], "inKind": "pop", "outKind": "fade", "inDur": 0.5, "outDur": 0.3})]
    return steps, {"platform": key, "layers": [n_b, n_t], "label": label}


def title_card_steps(comp: dict, title: str, subtitle: str, b: dict, taken: set, platform: str | None = None, start: float | None = None,
                     duration: float = 3.0) -> tuple[list, dict]:
    key = platform_key(comp, platform)
    safe = safe_px(comp, key)
    n_t, n_s = _uniq(taken, "Nimbus Title"), _uniq(taken, "Nimbus Subtitle")
    timing = {k: v for k, v in (("start", start), ("duration", duration)) if v is not None}
    box = [round((comp["width"] - safe["left"] - safe["right"]) * 0.9), round(comp["height"] * 0.3)]
    steps = [("aeTextAdd", dict(timing, text=title, name=n_t, fontSize=_size_for(comp, 0.09), fill=hex_rgb(b["text"]), justify="center", box=box,
                                place={"snap": {"h": "center", "v": "middle"}, "safe": safe}, undoLabel="Nimbus title card", **_fonts(b, True)))]
    layers = [n_t]
    if subtitle:
        steps.append(("aeTextAdd", dict(timing, text=subtitle, name=n_s, fontSize=_size_for(comp, 0.04), fill=hex_rgb(b["accent"]), justify="center",
                                        place={"rel": {"to": n_t, "side": "below", "gap": round(comp["height"] * 0.02), "align": "center"}, "safe": safe},
                                        **_fonts(b, False))))
        layers.append(n_s)
    steps.append(("aeTextInOut", {"layers": layers, "inKind": "slide_up", "outKind": "fade", "inDur": 0.6, "outDur": 0.4, "distance": 50}))
    return steps, {"platform": key, "layers": layers}


def cta_steps(comp: dict, label: str, b: dict, taken: set, platform: str | None = None, start: float | None = None,
              duration: float = 3.0) -> tuple[list, dict]:
    key = platform_key(comp, platform)
    safe = safe_px(comp, key)
    n_t, n_b = _uniq(taken, "Nimbus CTA"), _uniq(taken, "Nimbus CTA Box")
    timing = {k: v for k, v in (("start", start), ("duration", duration)) if v is not None}
    steps = [("aeTextAdd", dict(timing, text=label, name=n_t, fontSize=_size_for(comp, 0.05), fill=hex_rgb(b["dark"]), justify="center",
                                place={"snap": {"h": "center", "v": "bottom", "margin": round(comp["height"] * 0.05)}, "safe": safe},
                                undoLabel="Nimbus call to action", **_fonts(b, True))),
             ("aeTextBox", {"targets": [n_t], "name": n_b, "padding": [54, 24, 54, 24], "fill": hex_rgb(b["accent"]), "roundness": 200}),
             ("aeTextInOut", {"layers": [n_b, n_t], "inKind": "pop", "outKind": "fade", "inDur": 0.5, "outDur": 0.3})]
    return steps, {"platform": key, "layers": [n_b, n_t]}


# ================================================================ talking to After Effects

def _batch(ctx, label: str, steps: list) -> list:
    """Every step in one aeBatch round trip and one undo group. Returns each step's data; a failed step raises SkillError."""
    with ctx.group(label):
        r = ctx.ae("aeBatch", {"stepsJson": json.dumps([{"fn": f, "args": a} for f, a in steps]), "stopOnError": True,
                               "groupLabel": label}, timeout=60)
    out = []
    for i, row in enumerate((r or {}).get("results", [])):
        if not row.get("ok"):
            raise SkillError(f"{steps[i][0]} failed: {row.get('error')}")
        out.append(row.get("data"))
    return out


def _comp(ctx) -> dict:
    c = ctx.snapshot().get("comp")
    if not c:
        raise SkillError("open a composition first")
    return c


def _taken(ctx) -> set:
    return {str(l.get("name")) for l in ctx.snapshot().get("layers") or []}


def _is_text(l: dict) -> bool:
    return "text" in str(l.get("type", "")).lower()


def _target(ctx, layer=None) -> dict:
    """The text layer meant: a name or index, else the selected text layer, else the only or topmost text layer."""
    snap = ctx.snapshot()
    rows = [dict(l) for l in snap.get("layers") or []]
    for i, l in enumerate(rows):
        l.setdefault("index", i + 1)
    texts = [l for l in rows if _is_text(l)]
    if layer not in (None, "", "selected", "this"):
        if isinstance(layer, int) or str(layer).isdigit():
            hit = [l for l in rows if l["index"] == int(layer)]
        else:
            q = str(layer).lower().strip()
            hit = [l for l in rows if str(l.get("name", "")).lower() == q] or [l for l in rows if q in str(l.get("name", "")).lower()]
        hit = [l for l in hit if _is_text(l)]
        if not hit:
            raise SkillError(f"no text layer called {layer!r}")
        return hit[0]
    sel = [l for l in texts if l.get("selected")]
    if sel:
        return sel[0]
    if not texts:
        raise SkillError("there is no text layer in this comp; say add text and the words")
    return texts[0]                                          # layers are listed top first


def _orig(ctx, piece: str) -> str:
    """The user's own capitalisation: find the lowercased slot in the original request, else tidy it."""
    raw = getattr(ctx, "text", "") or ""
    piece = piece.strip()
    i = raw.lower().find(piece.lower())
    if i >= 0 and piece:
        return raw[i:i + len(piece)].strip(" .!?")
    return piece


def _smart_case(s: str, names: bool = False) -> str:
    s = s.strip()
    if s != s.lower():
        return s
    return s.title() if names else s[:1].upper() + s[1:]


def _read(ctx, layer_index: int) -> dict:
    r = ctx.ae("aeTextRead", {"layer": layer_index, "animators": False})
    rows = (r or {}).get("layers") or []
    if not rows:
        raise SkillError("could not read that text layer")
    return rows[0]


# ---- add / edit / read

def add_text(ctx, text: str, platform=None, size=None, color=None, font=None, bold=True, start=None, duration=None,
             box=None, justify="center") -> dict:
    comp = _comp(ctx)
    b = brand()
    spec = add_spec(comp, text, b, name=_uniq(_taken(ctx), "Nimbus Text"), size=size, color=color, bold=bold, platform=platform,
                    start=start, duration=duration, justify=justify, box=box)
    if font:
        spec["font"] = font
        spec["fallbackFonts"] = list(dict.fromkeys([b["font"]] + list(b.get("fallback_fonts", []))))
    return _batch(ctx, "Nimbus add text", [("aeTextAdd", spec)])[0]


def edit_text(ctx, layer=None, text=None, size=None, size_factor=None, color=None, font=None, bold=None, tracking=None, all_caps=None) -> dict:
    tgt = _target(ctx, layer)
    b = brand()
    spec: dict = {"layers": [tgt["index"]], "undoLabel": "Nimbus edit text"}
    if text is not None:
        spec["text"] = text
    if size is not None:
        spec["fontSize"] = float(size)
    if size_factor is not None:
        spec["sizeFactor"] = float(size_factor)
    if color is not None:
        spec["fill"] = list(color)
    if tracking is not None:
        spec["tracking"] = float(tracking)
    if all_caps is not None:
        spec["allCaps"] = bool(all_caps)
    if bold:
        spec.update(_fonts(b, True), fauxBoldOnFallback=True)
    if font:
        spec.update(font=font, fallbackFonts=[b["font"]])
    if len(spec) == 2:
        raise SkillError("change what? say the text, size, colour or font")
    with ctx.group("Nimbus edit text"):
        r = ctx.ae("aeTextSet", spec)
    return (r.get("layers") or [{}])[0] | {"verified": r.get("verified")}


def fonts_report(ctx, fonts=None) -> dict:
    args = {"fonts": list(fonts)} if fonts else {}
    return ctx.ae("aeTextFonts", args)


# ---- animation

_LAST: dict[tuple, str] = {}                                  # (project, layer name) -> preset last applied "in"


def _memo_key(ctx, tgt: dict) -> tuple:
    p = (ctx.snapshot().get("project") or {}).get("path") or ""
    return (p, tgt.get("name"))


def animate(ctx, preset: str, layer=None, direction: str = "in", duration=None, per_unit=None, unit=None, delay: float = 0.0,
            clear: bool = False) -> dict:
    tgt = _target(ctx, layer)
    info = _read(ctx, tgt["index"])
    key = preset_name(preset) or preset
    t_in, t_out = float(tgt.get("inPoint", 0)), float(tgt.get("outPoint", 0))
    if direction == "out":
        probe = preset_spec(key, info["text"], "out", 0.0, duration, per_unit, unit)
        start = max(t_in, t_out - probe["duration"])
    else:
        start = t_in + float(delay or 0)
    spec = preset_spec(key, info["text"], direction, start, duration, per_unit, unit)
    body = {"layer": tgt["index"], "animators": spec["animators"], "clear": bool(clear), "undoLabel": f"Nimbus text {spec['preset']} {direction}"}
    res = _batch(ctx, f"Nimbus text {spec['preset']} {direction}", [("aeTextAnimate", body)])[0]
    if direction == "in":
        _LAST[_memo_key(ctx, tgt)] = spec["preset"]
    return dict(res, preset=spec["preset"], direction=direction, seconds=spec["duration"], layerName=tgt.get("name"), start=start)


def highlight(ctx, word: str, layer=None, color=None, at=None, occurrence: int = 1) -> dict:
    tgt = _target(ctx, layer)
    info = _read(ctx, tgt["index"])
    b = brand()
    spec = highlight_spec(info["text"], word, color or hex_rgb(b["accent"]), float(tgt.get("inPoint", 0)), at, occurrence)
    body = {"layer": tgt["index"], "animators": spec["animators"], "undoLabel": "Nimbus highlight word"}
    res = _batch(ctx, "Nimbus highlight word", [("aeTextAnimate", body)])[0]
    return dict(res, word=spec["word"], layerName=tgt.get("name"))


# ---- blocks

def lower_third(ctx, name: str, role: str = "", platform=None, start=None, duration: float = 4.0) -> dict:
    comp = _comp(ctx)
    steps, info = lower_third_steps(comp, name, role, brand(), _taken(ctx), platform, start, duration)
    _batch(ctx, "Nimbus lower third", steps)
    return info


def price_tag(ctx, price, was=None, currency=None, badge=None, platform=None, start=None, duration: float = 4.0) -> dict:
    comp = _comp(ctx)
    steps, info = price_tag_steps(comp, price, brand(), _taken(ctx), was, currency, badge, platform, start, duration)
    _batch(ctx, "Nimbus price tag", steps)
    return info


def sale_badge(ctx, label: str, platform=None, start=None, duration: float = 4.0) -> dict:
    comp = _comp(ctx)
    steps, info = sale_badge_steps(comp, label, brand(), _taken(ctx), platform, start, duration)
    _batch(ctx, "Nimbus sale badge", steps)
    return info


def title_card(ctx, title: str, subtitle: str = "", platform=None, start=None, duration: float = 3.0) -> dict:
    comp = _comp(ctx)
    steps, info = title_card_steps(comp, title, subtitle, brand(), _taken(ctx), platform, start, duration)
    _batch(ctx, "Nimbus title card", steps)
    return info


def cta_button(ctx, label: str = "Shop now", platform=None, start=None, duration: float = 3.0) -> dict:
    comp = _comp(ctx)
    steps, info = cta_steps(comp, label, brand(), _taken(ctx), platform, start, duration)
    _batch(ctx, "Nimbus call to action", steps)
    return info


def kinetic(ctx, words: list, style: str = "pop", platform=None, max_words: int = 4, max_chars: int = 24, size=None) -> dict:
    """Whisper words [{text|word, start, end}] -> one text layer per line, words switching on at their own times."""
    if not words:
        raise SkillError("kinetic text needs the words with their start and end times")
    if style not in ("pop", "reveal", "highlight"):
        raise SkillError("style is pop, reveal or highlight")
    comp = _comp(ctx)
    b = brand()
    safe = safe_px(comp, platform_key(comp, platform))
    lines = group_lines(words, max_words=max_words, max_chars=max_chars)
    taken = _taken(ctx)
    colors = {"accent": hex_rgb(b["accent"])}
    steps, names = [], []
    for ln in lines:
        nm = _uniq(taken, "Nimbus Kinetic")
        names.append(nm)
        spec = add_spec(comp, ln["text"], b, name=nm, size=size or _size_for(comp, 0.075), platform=platform, start=ln["start"],
                        duration=max(0.1, ln["end"] - ln["start"]), justify="center",
                        place={"snap": {"h": "center", "v": "bottom", "margin": round(comp["height"] * 0.12)}, "safe": safe})
        spec["undoLabel"] = "Nimbus kinetic text"
        steps.append(("aeTextAdd", spec))
        steps.append(("aeTextAnimate", {"layer": nm, "animators": kinetic_spec(ln, style, colors)}))
    _batch(ctx, "Nimbus kinetic text", steps)
    return {"lines": len(lines), "layers": names, "style": style, "seconds": [lines[0]["start"], lines[-1]["end"]]}


# ================================================================ phrases

_COLORS = {"white": "#FFFFFF", "black": "#000000", "red": "#E5322D", "yellow": "#FFD400", "orange": "#FF8A00", "green": "#2EBD59",
           "blue": "#2F6BFF", "purple": "#8A4DFF", "pink": "#FF5FA2", "cyan": "#18D4E0", "magenta": "#E0229C", "gold": "#E2B33A",
           "grey": "#9A9A9A", "gray": "#9A9A9A"}
_WHERE = (r"(?: (?:on|for|in) (?P<platform>youtube shorts?|shorts?|reels?|tiktok|stor(?:y|ies)|square|portrait|vertical|youtube))?")


def _say(d: dict, what: str) -> str:
    warn = d.get("warnings") or []
    return what + (". " + "; ".join(warn[:2]) if warn else ".")


@command("ae_text_add", r"(?:add|create|make|put|write|type) (?:a |some |the )?(?:text|title|caption|words?)(?: layer)?(?: (?:saying|that says|with|says))?[: ]+(?P<text>.+?)" + _WHERE,
         examples=["add text hello"])
def cmd_add(ctx, text, platform=None):
    r = add_text(ctx, _smart_case(_orig(ctx, text)), platform=platform)
    return _say(r, f"Added {r['text']!r} in {r['font'] or 'the default font'}")


@command("ae_text_lower_third",
         r"(?:add |make |create |put )?(?:a |the )?lower ?third(?: with| for| saying)?(?: name)? (?P<name>.+?)(?:,| and role| role| and title| title| with role) ?(?P<role>.+?)" + _WHERE,
         r"(?:add |make |create |put )?(?:a |the )?lower ?third(?: with| for| saying)?(?: name)? (?P<name>.+?)" + _WHERE,
         examples=["lower third with name rahul sharma, founder"], priority=5)
def cmd_lower_third(ctx, name, role="", platform=None):
    nm, ro = _smart_case(_orig(ctx, name), True), _smart_case(_orig(ctx, role), True) if role else ""
    r = lower_third(ctx, nm, ro, platform=platform)
    return f"Lower third for {nm}{', ' + ro if ro else ''} placed inside the {r['platform']} safe zone."


@command("ae_text_price",
         r"(?:add |make |create |show )?(?:a |the )?price(?: tag)? (?:of |is )?(?P<cur0>₹|rs\.?|\$)? ?(?P<price>\d[\d,]*(?:\.\d+)?)(?: (?P<cur1>rupees?|rs\.?|inr|dollars?|usd|bucks|rupaye))?"
         r"(?: (?:was|from|mrp|mrp was|compare at|instead of|before) (?:₹|rs\.?|\$)? ?(?P<was>\d[\d,]*(?:\.\d+)?)(?: (?:rupees?|rs\.?|inr|dollars?|usd))?)?" + _WHERE,
         examples=["price tag 499 rupees", "price 499 was 699"], priority=5)
def cmd_price(ctx, price, was=None, cur0=None, cur1=None, platform=None):
    cur = currency_from(" ".join(x for x in (cur0, cur1) if x), brand().get("currency", "INR"))
    r = price_tag(ctx, price, was=was, currency=cur, platform=platform)
    extra = f", was {r['was']}, {r['badge']}" if r.get("was") else ""
    return f"Price tag {r['price']}{extra} added."


@command("ae_text_sale_badge", r"(?:add |make |create |put )?(?:a |the )?(?:sale |discount )?badge (?P<pct>\d+(?:\.\d+)?) ?(?:%|percent|per cent)(?: off)?" + _WHERE,
         r"(?:add |make |create |put )?(?:a |the )?(?:sale|discount) (?P<pct>\d+(?:\.\d+)?) ?(?:%|percent|per cent)(?: off)?(?: badge)?" + _WHERE,
         examples=["add a sale badge 30 percent off"], priority=5)
def cmd_badge(ctx, pct=None, platform=None):
    label = f"{int(float(pct))}% OFF" if pct else "SALE"
    r = sale_badge(ctx, label, platform=platform)
    return f"Badge {r['label']} added."


@command("ae_text_change", r"(?:change|set|update|replace|edit) (?:the |this )?(?:text|title|caption)(?: layer)? (?:to|into|with|so it says|say|says) (?P<text>.+)",
         examples=["change the text to hello world"])
def cmd_change(ctx, text):
    r = edit_text(ctx, text=_smart_case(_orig(ctx, text)))
    return _say(r, f"Text is now {r['info']['text']!r}")


@command("ae_text_size", r"(?:make|set) (?:the |this )?(?:text|title|caption|font|words?) (?P<how>a bit |a little |much |way |slightly )?(?P<dir>bigger|larger|smaller|tinier|huge|tiny)",
         r"(?P<how>a bit |a little |much |way |slightly )?(?P<dir>bigger|larger|smaller) (?:text|font)", examples=["make the text bigger"], priority=6)
def cmd_size(ctx, dir, how=None):
    up = dir in ("bigger", "larger", "huge")
    amt = {"a bit": 1.12, "a little": 1.12, "slightly": 1.1, "much": 1.6, "way": 1.8}.get((how or "").strip(), 1.25)
    if dir in ("huge", "tiny"):
        amt = 1.8
    f = amt if up else 1 / amt
    r = edit_text(ctx, size_factor=round(f, 4))
    return f"Text size is now {r['info']['fontSize']:g}."


@command("ae_text_style", r"(?:make|set|turn|change) (?:the |this )?(?:text|title|caption|it|words?)(?: to)? (?P<words>(?:(?:bold|all caps|caps|uppercase|"
         + "|".join(_COLORS) + r")(?:,? ?(?:and )?)?)+)", examples=["make it bold yellow"], priority=6)
def cmd_style(ctx, words):
    ws = re.findall("|".join(["all caps", "caps", "uppercase", "bold", *_COLORS]), words)
    color = next((hex_rgb(_COLORS[w]) for w in ws if w in _COLORS), None)
    bold = "bold" in ws
    caps = True if any(w in ("caps", "all caps", "uppercase") for w in ws) else None
    r = edit_text(ctx, color=color, bold=bold or None, all_caps=caps)
    return _say(r, "Text updated" + (f", font {r['font']}" if bold and r.get("font") else ""))


def _anim_reply(r: dict) -> str:
    return _say(r, f"{PRESETS[r['preset']]['label'].capitalize()} {r['direction']} on {r['layerName']}, {r['seconds']:g} seconds")


@command("ae_text_typewriter", r"(?:do |add |apply |give it |make it )?(?:a )?type ?writer(?: effect)?(?: (?:on|to))?(?: this| it| the text| the title)?",
         r"type (?:it |this |the text )?on", examples=["typewriter this"])
def cmd_typewriter(ctx):
    return _anim_reply(animate(ctx, "typewriter"))


@command("ae_text_word_by_word", r"(?:fade|bring|animate|reveal) (?:the |this )?(?:text |it |title )?(?:in )?(?:word by word|by word|one word at a time)",
         r"(?:fade|bring|animate|reveal) (?:the |this )?(?:text |it |title )?(?:in )?(?:letter by letter|character by character|by letter|by character)",
         r"(?:fade|bring|animate|reveal) (?:the |this )?(?:text |it |title )?(?:in )?(?:line by line|by line)",
         r"(?:(?:text|title) ko|isko|ise|ko) (?P<how>word by word|letter by letter|line by line|character by character) (?:lao|laao|dikhao|chalao|karo)",
         examples=["fade in word by word", "text ko word by word lao"], priority=8)
def cmd_by_unit(ctx, how=None):
    t = how or ctx.text.lower()
    key = "fade_in_char" if re.search(r"letter|char", t) else "slide_up_line" if "line" in t else "fade_up_word"
    return _anim_reply(animate(ctx, key))


@command("ae_text_pop", r"(?:pop|bounce) (?:the |this )?(?:words?|text|it)(?: in)?", r"(?:make )?(?:the )?words pop(?: in)?", examples=["pop the words in"])
def cmd_pop(ctx):
    return _anim_reply(animate(ctx, "pop_word"))


@command("ae_text_tracking", r"(?:do |add |apply )?tracking(?: in| effect)?", examples=["tracking in"])
def cmd_tracking(ctx):
    return _anim_reply(animate(ctx, "tracking_in"))


@command("ae_text_blur", r"(?:do |add |apply )?blur(?: it| the text)? in", examples=["blur in"])
def cmd_blur(ctx):
    return _anim_reply(animate(ctx, "blur_in"))


@command("ae_text_wipe", r"(?:do |add |apply )?(?:a )?wipe(?: in)?(?: by line| line by line)?", examples=["wipe by line"])
def cmd_wipe(ctx):
    return _anim_reply(animate(ctx, "wipe_line"))


@command("ae_text_random", r"(?:do |add |apply )?(?:a )?random fade(?: in)?", examples=["random fade"])
def cmd_random(ctx):
    return _anim_reply(animate(ctx, "random_fade"))


@command("ae_text_out", r"(?:animate|take|bring|wipe) (?:the |this )?(?:text|title) out", r"animate (?:it )?out", r"(?:fade|take|bring) (?:the |this )?(?:text|title) out",
         examples=["animate the text out"], priority=6)
def cmd_out(ctx):
    tgt = _target(ctx)
    key = _LAST.get(_memo_key(ctx, tgt)) or "fade_up_word"
    return _anim_reply(animate(ctx, key, direction="out"))


@command("ae_text_highlight", r"highlight (?:the )?word (?P<word>[\w'\-]+)(?: in (?P<color>" + "|".join(_COLORS) + r"))?", r"highlight (?P<word>[\w'\-]+)(?: in (?P<color>" + "|".join(_COLORS) + r"))?",
         examples=["highlight the word free"], priority=-1)
def cmd_highlight(ctx, word, color=None):
    r = highlight(ctx, word, color=hex_rgb(_COLORS[color]) if color else None)
    return _say(r, f"Highlighted {r['word']!r} on {r['layerName']}")


@command("ae_text_fonts", r"which fonts (?:are|is) (?:missing|not installed|substituted)", r"(?:are there |do i have )?(?:any )?(?:fonts? )?(?:missing|substituted)(?: fonts?)?",
         r"(?:check|list) (?:the |my )?(?:missing )?fonts?(?: missing)?", examples=["which fonts are missing"])
def cmd_fonts(ctx):
    r = fonts_report(ctx)
    miss = r.get("missing") or []
    if miss:
        return f"{len(miss)} font{'s' if len(miss) != 1 else ''} missing or substituted: {', '.join(miss[:6])}."
    return "No missing fonts." if r.get("method") != "none" else "Could not tell which fonts are missing."


# ================================================================ tools

@tool("ae_text", "Text in After Effects. action: add (text), lower_third (name, role), price_tag (price, was, currency, badge), sale_badge (text or pct), "
      "title_card (text, subtitle), cta (text), kinetic (words with start/end times from Whisper, style pop|reveal|highlight), "
      "edit (layer, text, size, size_factor, color hex, font, bold), read (layer), fonts (fonts list or the whole project). "
      "Brand font and colours come from ~/.nimbus/brand.json; blocks stay inside the platform safe zone.",
      {"action": "add|lower_third|price_tag|sale_badge|title_card|cta|kinetic|edit|read|fonts", "text": "str", "name": "str (lower third)",
       "role": "str", "price": "number", "was": "number, compare price (struck through)", "currency": "INR|USD|EUR|GBP", "badge": "str | false",
       "pct": "number, sale badge percent", "subtitle": "str", "layer": "name or index", "size": "number", "size_factor": "number, 1.25 = bigger",
       "color": "hex like #FFD400", "font": "PostScript name", "bold": "bool", "platform": "youtube|shorts|reels|tiktok|story|square|portrait45",
       "start": "seconds", "duration": "seconds", "words": "[{text,start,end}]", "style": "pop|reveal|highlight", "fonts": "[PostScript names]"},
      keywords=["text", "title", "lower third", "price", "badge", "sale", "cta", "button", "kinetic", "font", "fonts", "caption", "rupee", "headline"])
def text_tool(ctx, action="add", text=None, name=None, role="", price=None, was=None, currency=None, badge=None, pct=None, subtitle="",
              layer=None, size=None, size_factor=None, color=None, font=None, bold=None, platform=None, start=None, duration=None,
              words=None, style="pop", fonts=None):
    a = str(action or "add").lower().replace(" ", "_")
    col = hex_rgb(color) if color else None
    if a == "add":
        if not text:
            raise SkillError("what should the text say?")
        return add_text(ctx, str(text), platform, size, col, font, True if bold is None else bool(bold), start, duration)
    if a == "lower_third":
        if not (name or text):
            raise SkillError("whose name goes on the lower third?")
        return lower_third(ctx, str(name or text), str(role or ""), platform, start, duration or 4.0)
    if a in ("price_tag", "price"):
        if price is None:
            raise SkillError("what is the price?")
        return price_tag(ctx, price, was, currency, badge if badge is not None else None, platform, start, duration or 4.0)
    if a in ("sale_badge", "badge"):
        label = text or (f"{int(float(pct))}% OFF" if pct else "SALE")
        return sale_badge(ctx, str(label), platform, start, duration or 4.0)
    if a == "title_card":
        if not (title := text or name):
            raise SkillError("what is the title?")
        return title_card(ctx, str(title), str(subtitle or ""), platform, start, duration or 3.0)
    if a in ("cta", "button", "call_to_action"):
        return cta_button(ctx, str(text or "Shop now"), platform, start, duration or 3.0)
    if a == "kinetic":
        return kinetic(ctx, words or [], style or "pop", platform, size=size)
    if a == "edit":
        return edit_text(ctx, layer, text, size, size_factor, col, font, bold)
    if a == "read":
        tgt = _target(ctx, layer)
        return ctx.ae("aeTextRead", {"layer": tgt["index"]})
    if a == "fonts":
        return fonts_report(ctx, fonts)
    raise SkillError("action is add, lower_third, price_tag, sale_badge, title_card, cta, kinetic, edit, read or fonts")


@tool("ae_text_animate", "Add raw text animators with range selectors to a text layer (the building blocks the presets use). animators: "
      "[{name, props:[{match: ADBE Text Opacity|Position 3D|Scale 3D|Rotation|Tracking Amount|Blur|Fill Color, value | keys:[{t,v,interp}]}], "
      "selector:{units percent|index, basedOn chars|words|lines, shape square|ramp_up|ramp_down|triangle|round|smooth, smoothness, easeHigh, "
      "easeLow, randomize, start/end/offset or startKeys/endKeys/offsetKeys}}]. Returns the animator tree read back. Without animators it just reads the tree.",
      {"layer": "name or index (default selected text layer)", "animators": "list, see description", "clear": "bool, remove existing animators first"},
      keywords=["text", "animator", "selector", "range selector", "tree", "animate", "per character", "per word"])
def animate_tool(ctx, layer=None, animators=None, clear=False):
    tgt = _target(ctx, layer)
    if not animators:
        return ctx.ae("aeTextTree", {"layer": tgt["index"]})
    body = {"layer": tgt["index"], "animators": animators, "clear": bool(clear), "undoLabel": "Nimbus text animators"}
    return _batch(ctx, "Nimbus text animators", [("aeTextAnimate", body)])[0]


@tool("ae_text_preset", "Apply a named text motion to a text layer: typewriter, fade_up_word, fade_in_char, slide_up_line, pop_word, tracking_in, "
      "blur_in, wipe_line, random_fade, or highlight_word (word, color). direction in or out. Out versions time to the layer's end. "
      "preset 'list' returns the table.",
      {"preset": "typewriter|fade_up_word|fade_in_char|slide_up_line|pop_word|tracking_in|blur_in|wipe_line|random_fade|highlight_word|list",
       "layer": "name or index (default selected text layer)", "direction": "in|out", "duration": "seconds for the whole sweep",
       "per_unit": "seconds between units", "unit": "chars|words|lines", "delay": "seconds after the layer starts", "word": "for highlight_word",
       "color": "hex, for highlight_word", "at": "seconds, highlight turns on then", "clear": "bool"},
      keywords=["typewriter", "fade", "pop", "tracking", "blur", "wipe", "random", "highlight", "word by word", "letter by letter", "line by line", "animate text"])
def preset_tool(ctx, preset="list", layer=None, direction="in", duration=None, per_unit=None, unit=None, delay=0.0, word=None, color=None,
                at=None, clear=False):
    if str(preset).lower() in ("list", "", "none"):
        return {"presets": {k: {"label": v["label"], "unit": v.get("unit", "all"), "aliases": v.get("aliases", [])} for k, v in PRESETS.items()},
                "other": ["highlight_word"]}
    if str(preset).lower().replace(" ", "_") == "highlight_word":
        if not word:
            raise SkillError("which word?")
        return highlight(ctx, word, layer, hex_rgb(color) if color else None, at)
    return animate(ctx, str(preset), layer, direction, duration, per_unit, unit, float(delay or 0), bool(clear))
