"""Color match: make shots look like one scene. Match clips to a reference clip, frame or image with per-clip 3D LUTs.

  match   every target clip (selected / all / one track / named) is measured next to the reference, gets its own
          .cube LUT that moves it toward the reference while shielding skin tones, and that LUT is set as the clip's
          Lumetri Input LUT. An optional look ("slightly warmer cinematic") rides on top.
          More than one clip works on a COPY of the sequence and asks first; one clip is changed in place.
  check   rank clips by how far they sit from the reference. Changes nothing.
  clear   switch the Nimbus match LUTs off again (your own LUTs are never touched).
  status  which clips carry a Nimbus match.

How the match is made (all plain Python, tested without Premiere):
  1. ffmpeg stills (3 per clip) -> pooled pixels -> stats(): luma quantiles, shadow/mid/highlight color cast
     (skin excluded), saturation.
  2. fit(): a luma tone curve (quantile mapping, capped at about +-1.3 stops), a cast shift per tonal band,
     a saturation gain, all scaled by strength. Skin-like colors keep most of their hue (protect_skin).
     One refinement pass measures what the LUT really does and corrects the residual.
  3. build_lut(): the 33^3 lattice through that transform -> .cube. apply_lut() runs it back over the stills to
     predict the remaining gap (an estimate from stills, not a Premiere measurement).
The Premiere side is integrations/premiere/panel/src/host/nimbus/colormatch.jsx (nimbusColormatch*).
Looks borrow color_grade.look for the teal/orange grade.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .core import NeedsApproval, SkillError, command, tool, track as parse_track

try:
    import numpy as np
except ImportError:  # pragma: no cover - media_tools installs it on demand
    np = None

LUT_SIZE = 33
LUT_DIR = Path.home() / "Videos" / "Nimbus" / "LUTs" / "colormatch"
PREFIX = "nimbus_cm_"           # every file we write starts like this (colormatch.jsx relies on it)
FRAME_WIDTH = 320
FRAME_FRACTIONS = (0.25, 0.5, 0.75)
MAX_PIXELS = 48000
CURVE_N = 256
QS = (1, 5, 10, 25, 50, 75, 90, 95, 99)
MAX_SHIFT = 0.08                # biggest color-cast move per channel
MAX_STOPS_NOTE = 1.3            # tone moves beyond this are capped
SKIN_PROTECT = 0.85
ASK_IN_PLACE_OVER = 6           # changing more clips than this in place asks first
CLEAR_ASK_OVER = 12
SHOW_ROWS = 8
Y709 = (0.2126, 0.7152, 0.0722)
GAP_LABELS = ((0.03, "matched"), (0.07, "close"), (0.14, "noticeable"), (9.0, "far"))


def _need_np():
    if np is None:
        raise SkillError("color matching needs numpy; say 'install the media tools' and try again")


# ================================================================ pixels and statistics

def luma(rgb):
    return rgb @ np.array(Y709)


def smoothstep(lo: float, hi: float, x):
    t = np.clip((x - lo) / (hi - lo), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def skin_weight(rgb):
    """0..1 for how skin-like each color is (YCbCr cluster, bright enough, not blown out). Smooth, so LUT edges stay clean."""
    r, g, b = rgb[..., 0] * 255, rgb[..., 1] * 255, rgb[..., 2] * 255
    cb = 128 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128 + 0.5 * r - 0.418688 * g - 0.081312 * b
    d = ((cb - 110) / 16.0) ** 2 + ((cr - 150) / 18.0) ** 2
    w = np.clip(1 - d, 0, 1)
    w = w * w * (3 - 2 * w)
    y = luma(rgb)
    return w * smoothstep(0.08, 0.22, y) * (1 - smoothstep(0.88, 0.98, y))


def band_weights(y):
    """Smooth shadow / mid / highlight weights that add up to 1."""
    ws = np.clip(1 - y / 0.45, 0, 1)
    wh = np.clip((y - 0.55) / 0.45, 0, 1)
    return ws, 1 - ws - wh, wh


def pool(frames: list, limit: int = MAX_PIXELS):
    """Several frames (H,W,3 floats 0..1) -> one (N,3) pixel list, thinned evenly to at most limit pixels."""
    _need_np()
    flat = np.concatenate([np.asarray(f, dtype=np.float32).reshape(-1, 3) for f in frames], axis=0)
    if len(flat) > limit:
        flat = flat[np.linspace(0, len(flat) - 1, limit).astype(int)]
    return flat


def stats(px) -> dict:
    """What matters for matching, as plain numbers: luma quantiles, color cast per tonal band, saturation."""
    _need_np()
    px = np.asarray(px, dtype=np.float64).reshape(-1, 3)
    y = luma(px)
    skin = skin_weight(px)
    keep = (px.max(1) < 0.98) & (px.min(1) > 0.02)
    wt = (1 - np.clip(2 * skin, 0, 1)) * keep                              # skin and clipped pixels do not vote on white balance
    bands = {}
    for name, w in zip("smh", band_weights(y)):
        ww = wt * w
        total = float(ww.sum())
        if float(w.mean()) >= 0.03 and total > 25:
            cast = ((px - y[:, None]) * ww[:, None]).sum(0) / total
            bands[name] = {"frac": round(float(w.mean()), 4), "cast": [round(float(v), 5) for v in cast]}
        else:
            bands[name] = {"frac": round(float(w.mean()), 4), "cast": None}
    chroma = px.max(1) - px.min(1)
    mid = (y > 0.1) & (y < 0.9)
    return {"q": [round(float(v), 5) for v in np.percentile(y, QS)],
            "bands": bands,
            "sat": round(float(chroma[mid].mean() if mid.any() else chroma.mean()), 5),
            "skin": round(float(skin.mean()), 4),
            "span": round(float(np.percentile(y, 99) - np.percentile(y, 1)), 4)}


def blend_stats(src: dict, ref: dict, k: float) -> dict:
    """The stats a shot should have after matching at strength k (0 = as it is, 1 = same as the reference)."""
    out = {"q": [a + k * (b - a) for a, b in zip(src["q"], ref["q"])],
           "sat": src["sat"] + k * (ref["sat"] - src["sat"]), "bands": {}}
    for n in "smh":
        a = src["bands"][n]["cast"] or src["bands"]["m"]["cast"]      # a band with too few pixels follows the midtones
        b = ref["bands"][n]["cast"] or ref["bands"]["m"]["cast"]
        out["bands"][n] = {"cast": [x + k * (y - x) for x, y in zip(a, b)] if a and b else None}
    return out


def gap(a: dict, b: dict) -> float:
    """How different two shots look (0 = same). Tone + cast + saturation, weighted so about 0.1 is visible."""
    tone = sum(abs(a["q"][i] - b["q"][i]) for i in (2, 4, 6)) / 3          # quantiles 10, 50, 90
    casts = []
    for n, w in (("s", 0.6), ("m", 1.0), ("h", 0.8)):
        x, y = a["bands"][n]["cast"], b["bands"][n]["cast"]
        if x and y:
            casts.append(w * math.sqrt(sum((p - q) ** 2 for p, q in zip(x, y))))
    cast = sum(casts) / len(casts) if casts else 0.0
    return round(tone + 2.2 * cast + 0.8 * abs(a["sat"] - b["sat"]), 4)


def gap_label(g: float) -> str:
    for limit, word in GAP_LABELS:
        if g < limit:
            return word
    return "far"


# ================================================================ the transform and the LUT

def tone_map(src_q, dst_q):
    """Quantile mapping src -> dst as a curve sampled on CURVE_N points. Capped so a night shot is not dragged to noon."""
    grid = np.linspace(0, 1, CURVE_N)
    xs = np.maximum.accumulate(np.array([0.0, *src_q, 1.0])) + np.arange(len(src_q) + 2) * 1e-6
    ys = np.maximum.accumulate(np.array([0.0, *dst_q, 1.0]))
    mapped = np.interp(grid, xs, ys)
    cap = 2 ** MAX_STOPS_NOTE
    mapped = np.clip(mapped, grid / cap, np.minimum(grid * cap + 0.02, 1.0))
    k = 4                                               # light smoothing so the curve has no kinks
    pad = np.concatenate([np.full(k, mapped[0]), mapped, np.full(k, mapped[-1])])
    smooth = np.convolve(pad, np.ones(2 * k + 1) / (2 * k + 1), mode="valid")
    smooth = np.maximum.accumulate(np.clip(smooth, 0, 1))
    smooth[0] = 0.0
    return smooth


def _project_neutral(v):
    """Remove the luma part of a color shift so matching color never moves brightness."""
    v = np.asarray(v, dtype=float)
    return v - float(np.dot(Y709, v))


def _cap(v, limit=MAX_SHIFT):
    return np.clip(np.asarray(v, dtype=float), -limit, limit)


def cast_delta(src: dict, target: dict) -> dict:
    """Per-band color shift (3 numbers each) that takes the source cast to the target cast."""
    out = {}
    mid = None
    a, b = src["bands"]["m"]["cast"], target["bands"]["m"]["cast"]
    if a and b:
        mid = np.array(b) - np.array(a)
    for n in "smh":
        a, b = src["bands"][n]["cast"], target["bands"][n]["cast"]
        if a and b:
            d = np.array(b) - np.array(a)
        elif mid is not None:
            d = mid * (1.0 if n == "m" else 0.5)       # a band with too few pixels follows the midtones, softly
        else:
            d = np.zeros(3)
        out[n] = [round(float(x), 5) for x in _cap(_project_neutral(d))]
    return out


def initial_params(src: dict, target: dict, protect: float = SKIN_PROTECT) -> dict:
    sat = float(np.clip(target["sat"] / max(src["sat"], 0.01), 0.6, 1.6))
    return {"curve": [round(float(v), 5) for v in tone_map(src["q"], target["q"])],
            "cast": cast_delta(src, target), "sat": round(sat, 4), "protect": float(protect), "look": {}}


def _look_cinematic(x):
    try:                                                # reuse the grade the rest of Nimbus ships
        import color_grade
        return color_grade.look(x, "teal-orange")
    except Exception:                                   # noqa: BLE001 - PIL or ffmpeg helpers missing: same formula
        y = luma(x)[..., None]
        return x + np.maximum(0, .55 - y) * [-.19, .09, .16] + np.maximum(0, y - .38) * [.17, .04, -.14]


def apply_look(x, look: dict, skin, protect: float):
    """The optional look on top of the match. Hue looks protect skin by half; tone looks do not."""
    if not look:
        return x
    y = luma(x)[..., None]
    keep = (1 - 0.5 * protect * skin)[..., None]
    for name, a in look.items():
        if name in ("warm", "cool"):
            x = x + keep * a * y * (1 - y) * np.array([.28, .045, -.27]) * (1 if name == "warm" else -1)
        elif name == "cinematic":
            x = x + keep * 0.55 * a * (_look_cinematic(x) - x) + 0.05 * a * (x - 0.5)
        elif name == "faded":
            x = x * (1 - 0.09 * a) + 0.05 * a
        elif name == "contrasty":
            x = (x - 0.5) * (1 + 0.18 * a) + 0.5
        elif name == "soft":
            x = (x - 0.5) * max(0.3, 1 - 0.15 * a) + 0.5
        elif name in ("vibrant", "muted"):
            y = luma(x)[..., None]
            x = y + (x - y) * max(0.0, 1 + (0.25 if name == "vibrant" else -0.25) * a)
        elif name in ("brighter", "darker"):
            x = x * 2 ** ((0.25 if name == "brighter" else -0.25) * a)
    return x


def transform(rgb, p: dict):
    """One set of fitted parameters applied to colors (N,3 in 0..1). Used for the LUT lattice."""
    grid = np.linspace(0, 1, CURVE_N)
    y = luma(rgb)
    skin = skin_weight(rgb)
    shield = (1 - p["protect"] * skin)[..., None]       # 1 = fully adjusted, less on skin
    y2 = np.interp(y, grid, p["curve"])
    m = smoothstep(0.02, 0.12, y)[..., None]            # near black, add instead of multiply (no blown noise)
    ratio = (y2 / np.maximum(y, 1e-3))[..., None]
    x = m * rgb * ratio + (1 - m) * (rgb + (y2 - y)[..., None])
    ws, wm, wh = band_weights(np.clip(y2, 0, 1))
    shift = (ws[:, None] * np.array(p["cast"]["s"]) + wm[:, None] * np.array(p["cast"]["m"])
             + wh[:, None] * np.array(p["cast"]["h"]))
    x = x + shift * shield
    y3 = luma(x)[..., None]
    x = y3 + (x - y3) * (1 + (p["sat"] - 1) * shield)
    x = apply_look(x, p.get("look") or {}, skin, p["protect"])
    return np.clip(x, 0, 1)


def lattice(n: int):
    i = np.indices((n, n, n))
    return np.stack([i[2], i[1], i[0]], -1).reshape(-1, 3).astype(float) / (n - 1)    # red changes fastest


def build_lut(p: dict, n: int = LUT_SIZE):
    _need_np()
    return transform(lattice(n), p)


def apply_lut(values, n: int, rgb):
    """Trilinear lookup, the way a player reads a .cube: used to predict the result from stills."""
    lut = np.asarray(values, dtype=float).reshape(n, n, n, 3)          # [blue][green][red]
    x = np.clip(np.asarray(rgb, dtype=float), 0, 1) * (n - 1)
    i0 = np.minimum(np.floor(x).astype(int), n - 2)
    f = x - i0
    out = np.zeros_like(x)
    for dr in (0, 1):
        for dg in (0, 1):
            for db in (0, 1):
                w = (f[:, 0] if dr else 1 - f[:, 0]) * (f[:, 1] if dg else 1 - f[:, 1]) * (f[:, 2] if db else 1 - f[:, 2])
                out += w[:, None] * lut[i0[:, 2] + db, i0[:, 1] + dg, i0[:, 0] + dr]
    return out


def lut_name(p: dict, n: int = LUT_SIZE) -> str:
    """Same fitted parameters give the same file name, so clips that need the same move share one LUT."""
    return PREFIX + hashlib.sha1(json.dumps([p, n], sort_keys=True).encode()).hexdigest()[:14] + ".cube"


def write_cube(path: Path, values, n: int, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with open(tmp, "w", encoding="ascii") as f:
        f.write(f'TITLE "{re.sub(chr(34), "", title)[:60]}"\nLUT_3D_SIZE {n}\nDOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1.0 1.0 1.0\n')
        np.savetxt(f, np.clip(values, 0, 1), fmt="%.6f")
    os.replace(tmp, path)


def fit(src_px, ref_stats: dict, strength: float = 1.0, protect: float = SKIN_PROTECT, look: dict | None = None,
        n: int = LUT_SIZE) -> dict:
    """Everything for one clip: fitted parameters, the LUT values, and measurements before and after.
    strength scales the move (0 = nothing, 1 = full match). The look is added last and is not part of the fit."""
    _need_np()
    k = float(min(1.0, max(0.0, strength)))
    src = stats(src_px)
    target = blend_stats(src, ref_stats, k)
    p = initial_params(src, target, protect)
    for _ in range(2):                                  # measure what the LUT really does, correct the rest
        after = stats(apply_lut(build_lut(p, n), n, src_px))
        p["cast"] = _refine_cast(p["cast"], after, target)
        p["curve"] = _refine_curve(p["curve"], after, target)
        p["sat"] = round(float(np.clip(p["sat"] * (target["sat"] / max(after["sat"], 0.01)) ** 0.9, 0.5, 1.7)), 4)
    final = dict(p, look=dict(look or {}))
    values = build_lut(final, n)
    after = stats(apply_lut(values, n, src_px))
    return {"params": final, "values": values, "before": src, "after": after,
            "gap_before": gap(src, ref_stats), "gap_after": gap(after, ref_stats)}


def _refine_cast(cast: dict, after: dict, target: dict) -> dict:
    out = {}
    for b in "smh":
        a, t = after["bands"][b]["cast"], target["bands"][b]["cast"]
        cur = np.array(cast[b])
        if a and t:
            cur = cur + 0.9 * (np.array(t) - np.array(a))
        out[b] = [round(float(x), 5) for x in _cap(_project_neutral(cur))]
    return out


def _refine_curve(curve: list, after: dict, target: dict) -> list:
    fix = tone_map(after["q"], target["q"])
    grid = np.linspace(0, 1, CURVE_N)
    out = np.interp(np.array(curve), grid, fix)
    cap = 2 ** MAX_STOPS_NOTE                           # the cap holds over all passes, not per pass
    out = np.maximum.accumulate(np.clip(out, grid / cap, np.minimum(grid * cap + 0.02, 1.0)))
    out[0] = 0.0
    return [round(float(v), 5) for v in out]


def describe_change(p: dict, src: dict) -> str:
    """Plain words for what a LUT does to this clip."""
    grid = np.linspace(0, 1, CURVE_N)
    mid = max(src["q"][4], 1e-3)
    stops = math.log2(max(float(np.interp(mid, grid, p["curve"])), 1e-3) / mid)
    bits = []
    if abs(stops) >= 0.15:
        bits.append(f"{'brighter' if stops > 0 else 'darker'} by {abs(stops):.1f} stop{'' if abs(round(stops, 1)) == 1 else 's'}")
    c = p["cast"]["m"]
    warm = c[0] - c[2]
    if abs(warm) >= 0.01:
        bits.append("warmer" if warm > 0 else "cooler")
    if abs(c[1]) >= 0.008:
        bits.append("greener" if c[1] > 0 else "more magenta")
    if abs(p["sat"] - 1) >= 0.06:
        bits.append(f"{'more' if p['sat'] > 1 else 'less'} saturated ({(p['sat'] - 1) * 100:+.0f}%)")
    return ", ".join(bits) if bits else "barely changed"


# ================================================================ looks ("slightly warmer cinematic")

LOOK_WORDS = {"warm": "warm", "warmer": "warm", "golden": "warm", "cool": "cool", "cooler": "cool", "colder": "cool",
              "cold": "cool", "cinematic": "cinematic", "filmic": "cinematic", "film": "cinematic", "teal": "cinematic",
              "faded": "faded", "matte": "faded", "contrasty": "contrasty", "punchy": "contrasty", "contrast": "contrasty",
              "soft": "soft", "softer": "soft", "flat": "soft", "vibrant": "vibrant", "saturated": "vibrant",
              "colorful": "vibrant", "colourful": "vibrant", "muted": "muted", "desaturated": "muted",
              "brighter": "brighter", "lighter": "brighter", "darker": "darker", "moodier": "darker", "moody": "darker"}
OPPOSITE = {"warm": "cool", "cool": "warm", "vibrant": "muted", "muted": "vibrant", "brighter": "darker",
            "darker": "brighter", "contrasty": "soft", "soft": "contrasty"}
LESS = {"slightly", "slight", "subtly", "subtle", "little", "touch", "hint", "bit", "tad", "gently"}
MORE = {"very", "much", "way", "really", "heavily", "strongly", "lot", "super", "extra"}


def parse_look(text: str | None) -> dict:
    """'slightly warmer, cinematic' -> {'warm': 0.5, 'cinematic': 1.0}. Raises SkillError on words it does not know."""
    if not text or not str(text).strip():
        return {}
    words = re.findall(r"[a-z']+", str(text).lower())
    look: dict[str, float] = {}
    amount = 1.0
    unknown = []
    for w in words:
        if w in LESS:
            amount = 0.5
        elif w in MORE:
            amount = 1.6
        elif w in LOOK_WORDS:
            name = LOOK_WORDS[w]
            look.pop(OPPOSITE.get(name, ""), None)      # the later word wins when two pull opposite ways
            look[name] = amount
            amount = 1.0
        elif w not in ("a", "an", "the", "it", "them", "make", "give", "look", "and", "but", "more", "less", "with",
                       "just", "of", "orange", "and", "feel", "bit", "little", "tone", "toned"):
            unknown.append(w)
    if not look:
        raise SkillError(f"I do not know that look ({' '.join(unknown) or text}). Try: warmer, cooler, cinematic, faded, "
                         "contrasty, soft, vibrant, muted, brighter, darker")
    return look


def look_phrase(look: dict) -> str:
    return ", ".join(("slightly " if a < 1 else "much " if a > 1 else "") + n for n, a in look.items())


# ================================================================ choosing clips

def clip_ref(c: dict) -> dict:
    return {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"]}


def label(c: dict) -> str:
    return f'{c["name"]} (V{c["track"] + 1})'


def count_phrase(n: int, word: str = "clip") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _video_rows(tl: dict) -> list[dict]:
    return [dict(c, track=t["index"], trackType="video") for t in tl["tracks"]["video"] for c in t["clips"]]


def find_clips_named(tl: dict, text: str) -> list[dict]:
    rows, want = _video_rows(tl), text.strip().lower()
    exact = [c for c in rows if c["name"].lower() == want]
    return exact or [c for c in rows if want and want in c["name"].lower()]


def pick_targets(tl: dict, scope: str, selected: list[dict], current: dict | None, track_index: int | None = None,
                 names: list[str] | None = None, exclude: dict | None = None) -> tuple[list[dict], list[str]]:
    """Clips to match. Skips the reference itself, locked tracks, disabled clips and clips with no media file.
    Returns (clips, notes about what was skipped and why)."""
    video = tl["tracks"]["video"]
    if scope == "selected":
        rows = list(selected)
    elif scope == "this":
        rows = [current] if current else []
    elif scope == "all":
        rows = _video_rows(tl)
    elif scope == "track":
        if track_index is None or not 0 <= track_index < len(video):
            raise SkillError("which video track? say for example V1")
        rows = [dict(c, track=track_index, trackType="video") for c in video[track_index]["clips"]]
    elif scope == "names":
        rows = []
        for n in names or []:
            hits = find_clips_named(tl, str(n))
            if not hits:
                raise SkillError(f'no video clip named "{n}"')
            rows += hits
    else:
        raise SkillError(f"unknown scope {scope!r}; use selected, all, track or names")
    locked = {t["index"] for t in video if t.get("locked")}
    out, notes, seen = [], [], set()
    skipped = {"locked": [], "disabled": [], "nomedia": []}
    for c in rows:
        key = (c["track"], c["index"])
        if key in seen or (exclude and key == (exclude["track"], exclude["index"])):
            continue
        seen.add(key)
        if c["track"] in locked:
            skipped["locked"].append(label(c))
        elif c.get("enabled") is False:
            skipped["disabled"].append(label(c))
        elif not c.get("mediaPath") or c["end"] - c["start"] < 0.1:
            skipped["nomedia"].append(label(c))          # titles, nested sequences, adjustment layers
        else:
            out.append(c)
    for key, text in (("locked", "on a locked track"), ("disabled", "disabled"), ("nomedia", "has no media file to measure")):
        if skipped[key]:
            notes.append(f"skipped {count_phrase(len(skipped[key]))} ({text}): " + ", ".join(skipped[key][:3]) +
                         (" ..." if len(skipped[key]) > 3 else ""))
    return out, notes


def sample_times(c: dict, fractions=FRAME_FRACTIONS) -> list[float]:
    """Seconds in the SOURCE file to take stills from: spread across the part of the clip that is on the timeline."""
    speed = abs(float(c.get("speed") or 1.0)) or 1.0
    span = max(0.0, (c["end"] - c["start"]) * speed)
    base = float(c.get("inPoint") or 0.0)
    return [round(max(0.0, base + f * span), 3) for f in fractions]


# ================================================================ stills (ffmpeg) and caching

_CACHE: dict = {}
_CACHE_LOCK = threading.Lock()
_COUNTER = iter(range(1, 10 ** 9))


def _load_image(path: str, width: int = FRAME_WIDTH):
    from PIL import Image
    with Image.open(path) as im:
        im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, max(1, round(im.height * width / im.width))))
        return np.asarray(im, dtype=np.float32) / 255.0


def grab_frame(path: str, t: float, folder: str, width: int = FRAME_WIDTH):
    """One still from a media file at t seconds, as float RGB. Tests replace this."""
    _need_np()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        raise SkillError(f"the media file is offline or moved: {os.path.basename(path)}")
    key = (path, mtime, round(t, 1), width)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
    if hit is not None:
        return hit
    import video
    out = os.path.join(folder, f"f{next(_COUNTER)}.png")
    try:
        video.still(path, out, t, width=width)
        frame = _load_image(out, width)
    except video.VideoError as e:
        raise SkillError(f"could not read a frame from {os.path.basename(path)}: {e}")
    with _CACHE_LOCK:
        if len(_CACHE) > 300:
            _CACHE.clear()
        _CACHE[key] = frame
    return frame


def _hdr_tags(path: str) -> bool:
    """True when the file says it is PQ or HLG. Matching still runs, but the answer gets a warning."""
    try:
        import color_grade
        tags = color_grade.metadata(path)
        return "smpte2084" in tags or "arib-std-b67" in tags
    except Exception:                                   # noqa: BLE001 - a missing probe must not stop a match
        return False


def analyse_clip(c: dict, folder: str, stopped=None) -> dict:
    """Stills -> pooled pixels + stats for one clip. Returns {'px', 'stats', 'frames', 'hdr'} or raises SkillError."""
    frames = []
    for t in sample_times(c):
        if stopped and stopped():
            raise SkillError("stopped")
        try:
            frames.append(grab_frame(c["mediaPath"], t, folder))
        except SkillError:
            if not frames and t == sample_times(c)[-1]:
                raise
    if not frames:
        raise SkillError(f"could not read any frame from {c['name']}")
    px = pool(frames)
    return {"px": px, "stats": stats(px), "frames": len(frames), "hdr": _hdr_tags(c["mediaPath"])}


def analyse_many(ctx, clips: list[dict], folder: str, verb: str = "Measuring") -> dict:
    """Measure clips side by side (4 ffmpeg jobs at a time). Returns {(track, index): result or SkillError}."""
    out: dict = {}
    done = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(analyse_clip, c, folder, ctx.stopped): c for c in clips}
        for f in as_completed(futs):
            c = futs[f]
            try:
                out[(c["track"], c["index"])] = f.result()
            except SkillError as e:
                out[(c["track"], c["index"])] = e
            done += 1
            ctx.progress(f"{verb} shots {done}/{len(clips)}")
    if ctx.stopped():
        raise SkillError("stopped")
    return out


# ================================================================ the reference

def clip_number(tl: dict, n: int, track_text: str | None = None) -> dict:
    tr = parse_track(track_text) if track_text else None
    kind, ti = tr if tr else ("video", 0)
    if kind != "video":
        raise SkillError("shots live on video tracks; give a video track")
    tracks = tl["tracks"]["video"]
    if ti >= len(tracks):
        raise SkillError(f"there is no V{ti + 1}")
    clips = tracks[ti]["clips"]
    if not 1 <= n <= len(clips):
        raise SkillError(f"V{ti + 1} has {len(clips)} clips, not {n}")
    return dict(clips[n - 1], track=ti, trackType="video")


HERE = ("", "playhead", "this", "this one", "here", "current", "the playhead", "this clip", "this shot", "this frame",
        "the current one", "that", "that one", "the current clip", "reference", "the reference")


def resolve_reference(ctx, ref: str | None, track_text: str | None = None) -> dict:
    """What to match to: {'kind': 'clip'|'file'|'none', 'label', ...}."""
    text = (ref or "").strip()
    low = re.sub(r"^clip:\s*", "clip ", text.lower())
    if low in ("none", "no reference", "look only", "look"):
        return {"kind": "none", "label": "no reference"}
    if low in HERE:
        c = ctx.clip_at(ctx.playhead(), "video")
        if not c:
            raise SkillError("put the playhead on the shot you want the others to match")
        return {"kind": "clip", "clip": c, "label": label(c)}
    path = os.path.expanduser(text.strip("\"'"))
    if os.path.isfile(path):
        return {"kind": "file", "path": path, "label": os.path.basename(path)}
    tl = ctx.timeline()
    m = re.fullmatch(r"(?:clip )?(\d+)(?: on (.+))?", low)
    if m:
        c = clip_number(tl, int(m.group(1)), m.group(2) or track_text)
        return {"kind": "clip", "clip": c, "label": label(c)}
    hits = find_clips_named(tl, text)
    if not hits:
        raise SkillError(f'no clip, file or frame called "{text}" to match to')
    if len(hits) > 1:
        raise SkillError(f'"{text}" matches {count_phrase(len(hits))}: ' + ", ".join(label(c) for c in hits[:4]) +
                         "; put the playhead on the one you mean")
    return {"kind": "clip", "clip": hits[0], "label": label(hits[0])}


def _file_times(path: str) -> list[float]:
    from video import probe
    try:
        d = float(probe(path).get("duration") or 0)
    except Exception:                                   # noqa: BLE001 - a photo or odd file: one still at 0
        d = 0.0
    return [round(d * f, 3) for f in FRAME_FRACTIONS] if d > 0.5 else [0.0]


def export_graded_frame(ctx, clip: dict, folder: str):
    """The reference clip as seen in the Program monitor (its grade included), or None when that cannot be done safely."""
    mid = ctx.snap(clip["start"] + (clip["end"] - clip["start"]) / 2)
    top = ctx.clip_at(mid, "video")
    if not top or (top["track"], top["index"]) != (clip["track"], clip["index"]):
        return None                                     # something sits above it: the frame would include that
    out = os.path.join(folder, f"ref{next(_COUNTER)}.png")
    old = ctx.playhead()
    try:
        ctx.pp("setPlayheadPosition", {"seconds": mid})
        ctx.pp("exportFrame", {"outputPath": out, "format": "PNG"}, timeout=40)
        for _ in range(50):                             # Premiere writes the file a moment after it answers
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                break
            time.sleep(0.1)
        return _load_image(out) if os.path.isfile(out) else None
    except SkillError:
        return None
    finally:
        try:
            ctx.pp("setPlayheadPosition", {"seconds": old})
        except SkillError:
            pass


def reference_stats(ctx, ref: dict, scan: dict | None, folder: str) -> tuple[dict, list[str]]:
    """Stats of the reference, plus notes. A graded reference clip is measured as it looks in Premiere."""
    notes: list[str] = []
    if ref["kind"] == "file":
        p = ref["path"]
        try:
            frames = [_load_image(p)]
        except Exception:                               # noqa: BLE001 - not an image: treat as a video file
            frames = [grab_frame(p, t, folder) for t in _file_times(p)]
        return stats(pool(frames)), notes
    c = ref["clip"]
    row = (scan or {}).get((c["track"], c["index"]))
    if row and row.get("hasLumetri") and not row.get("ours"):
        frame = export_graded_frame(ctx, c, folder)
        if frame is not None:
            notes.append(f"measured {ref['label']} as graded (Program frame)")
            return stats(pool([frame])), notes
        notes.append(f"{ref['label']} has a grade but its frame could not be exported, so the source footage was measured")
    if not c.get("mediaPath"):
        raise SkillError(f"{ref['label']} has no media file to measure")
    r = analyse_clip(c, folder, ctx.stopped)
    return r["stats"], notes


# ================================================================ talking to Premiere

def scan(ctx) -> dict:
    """{(track, index): row} for every video clip: hasLumetri, lut path, whether the LUT is one of ours."""
    r = ctx.pp("nimbusColormatchScan", {})
    return {(row["t"], row["c"]): row for row in r.get("clips", [])}


def _tmpdir():
    return tempfile.TemporaryDirectory(prefix="nimbus-cm-")


def _scope_inputs(ctx, scope, track_text, names):
    tl = ctx.timeline()
    selected = ctx.selected("video")
    current = ctx.clip_at(ctx.playhead(), "video") if scope == "this" else None
    ti = None
    if scope == "track":
        tr = parse_track(track_text) if track_text else None
        if not tr or tr[0] != "video":
            raise SkillError("which video track? say for example V1")
        ti = tr[1]
    return tl, selected, current, ti


def _default_scope(ctx, scope):
    if scope:
        s = str(scope).lower()
        return {"every": "all", "each": "all", "these": "selected", "the selected": "selected"}.get(s, s)
    return "selected" if ctx.selected("video") else "all"


def plan_rows(targets: list[dict], results: dict, ref_stats: dict | None, strength: float, protect: float,
              look: dict, folder: Path) -> list[dict]:
    """Fit each measured clip and write its LUT. Returns one row per clip (failures keep their error)."""
    rows = []
    for c in targets:
        r = results.get((c["track"], c["index"]))
        row = {"clip": c, "label": label(c), "ok": False}
        if isinstance(r, Exception) or r is None:
            row["error"] = str(r or "not measured")
        else:
            try:
                f = fit(r["px"], ref_stats if ref_stats is not None else r["stats"], strength, protect, look)
                name = lut_name(f["params"])
                path = folder / name
                if not path.is_file() or path.stat().st_size < 1000:
                    write_cube(path, f["values"], LUT_SIZE, f"Nimbus match {c['name']}")
                row.update(ok=True, lut=str(path), change=describe_change(f["params"], f["before"]) if ref_stats is not None else look_phrase(look),
                           gap_before=f["gap_before"], gap_after=f["gap_after"], hdr=r.get("hdr"), params=f["params"],
                           skin=f["before"]["skin"])
            except SkillError as e:
                row["error"] = str(e)
        rows.append(row)
    return rows


def summarize(rows: list[dict], ref_label: str, where: str, look: dict, notes: list[str], failed_apply: bool = False) -> str:
    """The answer: what was done, per clip, and an honest gap estimate. Pure so the wording is tested."""
    done = [r for r in rows if r.get("applied")]
    bad = [r for r in rows if not r.get("applied")]
    if not done:
        raise SkillError("nothing was matched: " + "; ".join(f"{r['label']}: {r.get('error') or 'not applied'}" for r in bad[:3]))
    head = f"Matched {count_phrase(len(done))} to {ref_label}" if ref_label != "no reference" else f"Gave {count_phrase(len(done))} a look"
    if look:
        head += f" with a {look_phrase(look)} look"
    head += where + "."
    if bad:
        head += f" {len(bad)} failed."
    lines = [head]
    for r in done[:SHOW_ROWS]:
        extra = f"; gap {r['gap_before']:.2f} -> {r['gap_after']:.2f}" if ref_label != "no reference" else ""
        lines.append(f"{r['label']}: {r['change']}{extra}" + (f" (replaced {os.path.basename(r['replaced'])})" if r.get("replaced") else ""))
    if len(done) > SHOW_ROWS:
        lines.append(f"... and {len(done) - SHOW_ROWS} more")
    for r in bad[:3]:
        lines.append(f"FAILED {r['label']}: {r.get('error') or 'not applied'}")
    if ref_label != "no reference":
        b = sum(r["gap_before"] for r in done) / len(done)
        a = sum(r["gap_after"] for r in done) / len(done)
        lines.append(f"Average difference from the reference {b:.2f} -> {a:.2f}, {gap_label(a)} (estimated from stills; the LUTs themselves were verified in Premiere).")
    far = [r for r in done if ref_label != "no reference" and r["gap_after"] >= GAP_LABELS[2][0]]
    if far:
        lines.append(f"{count_phrase(len(far))} still differ a lot ({', '.join(r['label'] for r in far[:3])}): the tone move is capped "
                     f"at about {MAX_STOPS_NOTE:g} stops, so fix their exposure first, then match again.")
    skin = [r for r in done if r.get("skin", 0) > 0.03]
    if skin:
        lines.append(f"Skin tones protected on {count_phrase(len(skin), 'clip')}.")
    if any(r.get("hdr") for r in done):
        lines.append("Some footage is HDR (PQ/HLG): check those clips by eye.")
    lines += notes
    return "\n".join(lines)


def _apply(ctx, rows: list[dict]) -> None:
    ops = [dict(clip_ref(r["clip"]), lut=r["lut"]) for r in rows if r["ok"]]
    res = ctx.pp("nimbusColormatchApply", {"opsJson": json.dumps(ops)}, timeout=60 + 3 * len(ops))
    got = {(x["t"], x["c"]): x for x in res.get("results", [])}
    for r in rows:
        if not r["ok"]:
            continue
        x = got.get((r["clip"]["track"], r["clip"]["index"]))
        if x and x.get("ok") and x.get("verified"):
            r["applied"] = True
            ctx.steps += (1 if x.get("added") else 0) + 4          # add effect + enable + path + menu
            if x.get("replaced"):
                r["replaced"] = x["replaced"]
        else:
            r["error"] = (x or {}).get("error") or "Premiere did not confirm the LUT"
    ctx.stale()


# ================================================================ operations

def op_match(ctx, reference: str | None = "playhead", scope: str | None = None, track: str | None = None,
             names: list[str] | None = None, strength: float = 1.0, look_text: str | None = None,
             protect_skin: bool = True, in_place: bool | None = None) -> dict:
    _need_np()
    scope = _default_scope(ctx, scope)
    look = parse_look(look_text)
    ref = resolve_reference(ctx, reference, track if scope != "track" else None)
    if ref["kind"] == "none" and not look:
        raise SkillError("give me a reference to match to, or a look such as 'slightly warmer'")
    strength = float(min(1.0, max(0.0, 1.0 if strength is None else float(strength))))
    tl, selected, current, ti = _scope_inputs(ctx, scope, track, names)
    targets, notes = pick_targets(tl, scope, selected, current, ti, names, ref.get("clip"))
    if not targets:
        hint = "select the clips to match first" if scope == "selected" else "there are no clips to match"
        raise SkillError(hint + (f" ({'; '.join(notes)})" if notes else ""))
    if in_place is None:
        in_place = len(targets) == 1
    new_name = f"{tl['name']} - color match"
    detail = [f"Reference: {ref['label']}"] + [label(c) for c in targets[:10]] + ([f"... and {len(targets) - 10} more"] if len(targets) > 10 else [])
    if not ctx.approved:
        if not in_place:
            raise NeedsApproval(f"Match {count_phrase(len(targets))} to {ref['label']} on a copy of the sequence ({new_name}); "
                                "your sequence stays untouched.", detail)
        if len(targets) > ASK_IN_PLACE_OVER:
            raise NeedsApproval(f"Match {count_phrase(len(targets))} to {ref['label']} directly in this sequence?", detail)
    protect = SKIN_PROTECT if protect_skin else 0.0
    with _tmpdir() as folder:
        scan_rows = scan(ctx) if ref["kind"] == "clip" else {}
        ref_stats, ref_notes = (None, []) if ref["kind"] == "none" else reference_stats(ctx, ref, scan_rows, folder)
        ctx.progress(f"Measuring {count_phrase(len(targets), 'shot')}")
        results = analyse_many(ctx, targets, folder)
    rows = plan_rows(targets, results, ref_stats, strength, protect, look, LUT_DIR)
    if not any(r["ok"] for r in rows):
        raise SkillError("could not measure any clip: " + "; ".join(f"{r['label']}: {r.get('error')}" for r in rows[:3]))
    where, copy_name = "", ""
    with ctx.group("Color match"):
        if not in_place:
            ctx.progress("Making a copy of the sequence")
            d = ctx.change("nimbusColormatchDuplicate", {"newName": new_name})
            if not d.get("verified"):
                raise SkillError("the copy was made but " + "; ".join(d.get("problems") or ["it could not be checked"]) +
                                 ". Nothing was matched.")
            ctx.stale()
            copy_name = d["name"]
            where = f" on the copy '{copy_name}'"
        ctx.progress("Putting the LUTs on the clips")
        _apply(ctx, rows)
    for r in rows:
        if r["ok"] and not r.get("applied") and not r.get("error"):
            r["error"] = "not applied"
    msg = summarize(rows, ref["label"], where, look, notes + ref_notes)
    return {"message": msg, "matched": [r["label"] for r in rows if r.get("applied")],
            "failed": [r["label"] for r in rows if not r.get("applied")],
            "sequence": copy_name or tl["name"], "in_place": bool(in_place),
            "gaps": {r["label"]: [r["gap_before"], r["gap_after"]] for r in rows if r.get("applied") and "gap_before" in r}}


def op_check(ctx, reference: str | None = "playhead", scope: str | None = None, track: str | None = None) -> dict:
    """Rank clips by distance from the reference. Changes nothing."""
    _need_np()
    scope = "all" if scope is None else _default_scope(ctx, scope)
    ref = resolve_reference(ctx, reference, track if scope != "track" else None)
    if ref["kind"] == "none":
        raise SkillError("say what to compare against: put the playhead on the reference shot")
    tl, selected, current, ti = _scope_inputs(ctx, scope, track, None)
    targets, notes = pick_targets(tl, scope, selected, current, ti, None, ref.get("clip"))
    if not targets:
        raise SkillError("there are no clips to check" + (f" ({'; '.join(notes)})" if notes else ""))
    with _tmpdir() as folder:
        scan_rows = scan(ctx) if ref["kind"] == "clip" else {}
        ref_stats, ref_notes = reference_stats(ctx, ref, scan_rows, folder)
        results = analyse_many(ctx, targets, folder, "Checking")
    ranked, failed = [], []
    for c in targets:
        r = results[(c["track"], c["index"])]
        if isinstance(r, Exception):
            failed.append(f"{label(c)}: {r}")
        else:
            ranked.append((gap(r["stats"], ref_stats), c))
    ranked.sort(key=lambda x: -x[0])
    off = [(g, c) for g, c in ranked if g >= GAP_LABELS[0][0]]
    lines = [f"{len(off)} of {count_phrase(len(ranked))} sit away from {ref['label']}."
             if off else f"All {count_phrase(len(ranked))} already match {ref['label']}."]
    for g, c in ranked[:SHOW_ROWS]:
        lines.append(f"{label(c)}: {gap_label(g)} ({g:.2f})")
    if len(ranked) > SHOW_ROWS:
        lines.append(f"... and {len(ranked) - SHOW_ROWS} more")
    if off:
        lines.append("Say 'match all clips to this one' to fix them.")
    lines += failed[:3] + notes + ref_notes
    return {"message": "\n".join(lines), "gaps": {label(c): g for g, c in ranked}, "failed": failed}


def op_clear(ctx, scope: str | None = None, track: str | None = None) -> dict:
    scope = "all" if scope is None else _default_scope(ctx, scope)
    tl, selected, current, ti = _scope_inputs(ctx, scope, track, None)
    targets, _ = pick_targets(tl, scope, selected, current, ti)
    rows = scan(ctx)
    ours = [c for c in targets if rows.get((c["track"], c["index"]), {}).get("ours")]
    if not ours:
        return {"message": "No Nimbus color match found on those clips.", "cleared": []}
    if len(ours) > CLEAR_ASK_OVER and not ctx.approved:
        raise NeedsApproval(f"Remove the color match from {count_phrase(len(ours))}?", [label(c) for c in ours[:12]])
    with ctx.group("Clear color match"):
        res = ctx.pp("nimbusColormatchClear", {"opsJson": json.dumps([clip_ref(c) for c in ours])}, timeout=60)
        good = [x for x in res.get("results", []) if x.get("ok") and x.get("verified")]
        ctx.steps += len(good) * 2
        ctx.stale()
    bad = [x for x in res.get("results", []) if not x.get("ok")]
    if not good:
        raise SkillError("Premiere kept the matches: " + "; ".join(str(x.get("error")) for x in bad[:3]))
    msg = f"Removed the color match from {count_phrase(len(good))}." + (f" {len(bad)} could not be switched off." if bad else "")
    return {"message": msg, "cleared": [x["name"] for x in good]}


def op_status(ctx) -> dict:
    rows = scan(ctx)
    ours = [r for r in rows.values() if r.get("ours")]
    other = [r for r in rows.values() if r.get("lut") and not r.get("ours")]
    if not ours:
        msg = "No clip carries a Nimbus color match." + (f" {count_phrase(len(other))} use other LUTs." if other else "")
    else:
        names = ", ".join(f'{r["name"]} (V{r["t"] + 1})' for r in ours[:6])
        msg = f"{count_phrase(len(ours))} carry a Nimbus color match: {names}" + (" ..." if len(ours) > 6 else "") + \
              (f". {count_phrase(len(other))} use other LUTs." if other else ".")
    return {"message": msg, "matched": [r["name"] for r in ours]}


# ================================================================ instant commands

_LOOK_TAIL = r"(?:(?:,? (?:but|and|then|with|plus|also|make it|make them|give it|give them)|,) (?P<look>.+))?"
_SCOPE = r"(?P<scope>all|every|selected|these|each)"
_THIS = r"(?:this|the current|that)(?: one| clip| shot| frame)?"
_NOUN = r"(?:the |my |of the |of my )?(?:clips?|shots?)"


@command("colormatch_to_this",
         rf"(?:match|grade|colou?r match|shot match) (?:the )?(?:colou?rs? (?:of )?)?{_SCOPE}(?: of)? {_NOUN}(?: on (?P<tr>{{track}}))? (?:to|with|against) {_THIS}{_LOOK_TAIL}",
         rf"make {_SCOPE}(?: of)? {_NOUN}(?: on (?P<tr>{{track}}))? match {_THIS}{_LOOK_TAIL}",
         rf"(?:colou?r|shot) match(?: {_SCOPE}(?: of)?(?: the| my)?(?: clips?| shots?)?)?(?: on (?P<tr>{{track}}))?(?: to {_THIS})?{_LOOK_TAIL}",
         examples=["match all clips to this one", "match selected shots to this frame", "color match all the clips on v1 to this one",
                   "make all clips match this one but slightly warmer", "shot match"], priority=2)
def to_this(ctx, scope=None, tr=None, look=None):
    s = _default_scope(ctx, scope)
    return op_match(ctx, "playhead", "track" if tr and not scope else s, tr, look_text=look)["message"]


@command("colormatch_to_clip",
         rf"match (?:{_SCOPE}(?: of)? {_NOUN}|(?:this|the selected) (?:clip|shot)) to (?:clip (?P<n>\d+)(?: on (?P<tr>{{track}}))?|(?!(?:this|that|the current)\b)(?P<name>[\w .\-]+?)){_LOOK_TAIL}",
         examples=["match all clips to clip 3", "match selected shots to clip 2 on v1", "match this clip to the hero shot"], priority=1)
def to_clip(ctx, scope=None, n=None, tr=None, name=None, look=None):
    ref = f"clip {n}" + (f" on {tr}" if tr else "") if n else re.sub(r"^(?:the|my) ", "", name or "")
    return op_match(ctx, ref, _default_scope(ctx, scope) if scope else ("selected" if ctx.selected("video") else "this"),
                    None, look_text=look)["message"]


@command("colormatch_check",
         r"(?:which|what) (?:clips?|shots?) (?:don't|do not|dont|doesn't|aren't|are not) match(?: (?:this|the current|the reference)(?: one| clip| shot)?)?",
         rf"(?:check|compare|audit|review) (?:the )?(?:colou?r )?(?:match|matching|consistency)(?: of| between)?(?: all| the| my)?(?: clips?| shots?)?(?: (?:to|against) {_THIS})?",
         r"are (?:my|the|all) (?:clips|shots) (?:matched|consistent|matching)(?: to this(?: one)?)?",
         examples=["which clips don't match", "check the color match", "are my shots consistent", "audit color consistency"])
def check_cmd(ctx):
    return op_check(ctx)["message"]


@command("colormatch_clear",
         r"(?:remove|clear|reset|undo|strip|delete|turn off|take off) (?:the |all |my )?(?:shot |colou?r )?match(?:es|ing)?(?: luts?)?(?: (?:on|from|of) (?P<scope>all|every|selected)(?: the| my)?(?: clips?| shots?)?)?",
         r"(?:remove|clear|reset) (?:the )?(?:shot |colou?r )?match(?:es|ing)? (?:luts? )?(?:on|from) (?P<scope2>all|every|selected)(?: the| my)?(?: clips?| shots?)?",
         examples=["remove the color match", "clear shot match on selected clips", "reset color matching", "undo the shot match"], priority=1)
def clear_cmd(ctx, scope=None, scope2=None):
    return op_clear(ctx, scope or scope2)["message"]


@command("colormatch_status",
         r"which (?:clips?|shots?) (?:are|have been|did you) (?:colou?r )?matched",
         r"(?:colou?r )?match status",
         r"what (?:clips?|shots?) (?:have|carry) (?:a )?(?:colou?r )?match",
         examples=["which clips are matched", "color match status", "what shots have a match"])
def status_cmd(ctx):
    return op_status(ctx)["message"]


# ================================================================ AI tools

def _flag(v, default=True) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return default if v is None else bool(v)


def _f(v, default):
    try:
        return default if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        raise SkillError(f"{v!r} is not a number")


@tool("colormatch_apply",
      "Match shots to a reference (clip, frame or image) with per-clip LUTs that protect skin tones, optionally plus a look. "
      "Several clips are done on a duplicate sequence after the user approves.",
      {"reference": "playhead (clip under the playhead, default) | 'clip 3' | 'clip 2 on v2' | clip name | image or video file path | none (look only)",
       "scope": "selected | all | track | names (default: selected clips, else all)", "track": "video track like v1 when scope=track",
       "names": "list of clip names when scope=names", "strength": "0..1, how far to move toward the reference (default 1)",
       "look": "optional look words: 'slightly warmer', 'cinematic', 'faded', 'contrasty', 'vibrant', 'muted', 'brighter', 'darker'",
       "protect_skin": "true (default) keeps skin hues natural", "in_place": "true to change this sequence instead of a copy"},
      keywords=["color match", "colour match", "match shots", "consistent look", "reference frame", "lut", "grade", "match clips",
                "same look", "white balance"])
def apply_tool(ctx, reference="playhead", scope=None, track=None, names=None, strength=1.0, look=None, protect_skin=True,
               in_place=None):
    return op_match(ctx, reference, scope, track, names if isinstance(names, list) else None, _f(strength, 1.0),
                    look, _flag(protect_skin), None if in_place is None else _flag(in_place, False))


@tool("colormatch_check", "Rank clips by how far their color and exposure sit from a reference. Changes nothing.",
      {"reference": "playhead (default) | 'clip 3' | clip name | file path", "scope": "all (default) | selected | track",
       "track": "video track like v1 when scope=track"},
      keywords=["consistency", "which clips", "compare color", "audit", "mismatch", "color match"])
def check_tool(ctx, reference="playhead", scope=None, track=None):
    return op_check(ctx, reference, scope, track)


@tool("colormatch_clear", "Switch off the Nimbus color-match LUTs (never touches the user's own LUTs).",
      {"scope": "all (default) | selected | track", "track": "video track like v1 when scope=track"},
      keywords=["remove match", "reset match", "undo color match"])
def clear_tool(ctx, scope=None, track=None):
    return op_clear(ctx, scope, track)


@tool("colormatch_status", "List the clips that carry a Nimbus color match.", {}, keywords=["which clips matched"])
def status_tool(ctx):
    return op_status(ctx)
