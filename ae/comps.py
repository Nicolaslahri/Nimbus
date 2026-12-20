"""New comps, social-size variants, safe-zone guides and comp settings in After Effects (host: host/nimbus/comps.jsx).

  "make a comp from this" / "new comp from these clips" / "new 9:16 comp" / "9:16 comp 1080x1920 30 fps" /
  "new square comp 10 seconds" / "reels size ka comp banao" / "make a vertical version" / "make reels and square versions" /
  "make all social sizes" / "show safe zones for reels" / "hide safe zones" / "make the comp 15 seconds" /
  "set comp to 60 fps" / "trim comp to work area"; tools ae_comp_create, ae_comp_variant, ae_comp_settings, ae_comp_safe_zones.

Variants default to a new comp holding the source as one precomp layer (cover = "fill", or "fit" with a blurred copy behind);
method "deep" duplicates the comp and moves every top-level layer with one "Reframe" null instead.
"""
from __future__ import annotations

import json
import re

from . import platforms as P
from .core import SkillError, command, num, tool

SCRATCH_PREFIX = "Nimbus Smoke"


# ================================================================ pure math and naming (mirrored in the host)

def cover_scale(src_w: float, src_h: float, dst_w: float, dst_h: float) -> float:
    """Percent that makes the source cover the target frame (crops the overflow)."""
    return max(dst_w / src_w, dst_h / src_h) * 100.0


def fit_scale(src_w: float, src_h: float, dst_w: float, dst_h: float) -> float:
    """Percent that makes the whole source sit inside the target frame (bars on one axis)."""
    return min(dst_w / src_w, dst_h / src_h) * 100.0


def scale_for(src_w, src_h, dst_w, dst_h, mode: str = "fill") -> float:
    return fit_scale(src_w, src_h, dst_w, dst_h) if mode == "fit" else cover_scale(src_w, src_h, dst_w, dst_h)


def unique_name(base: str, taken) -> str:
    """'Base', 'Base 2', 'Base 3' ... the first not taken (case-insensitive), like the host."""
    low = {str(t).lower() for t in taken}
    name, n = base, 2
    while name.lower() in low:
        name, n = f"{base} {n}", n + 1
    return name


def target(key: str) -> dict:
    p = P.PLATFORMS[key]
    return {"key": key, "label": p["label"], "width": p["width"], "height": p["height"], "safe": dict(p["safe"])}


def targets_for(keys, skip_size: tuple[int, int] | None = None) -> list[dict]:
    """Unique platform targets in order; one frame size is made once (reels after shorts is the same size, so both stay
    only when asked for by name) and the source's own size is skipped."""
    out, seen = [], set()
    for k in keys:
        if k not in P.PLATFORMS or k in seen:
            continue
        seen.add(k)
        t = target(k)
        if skip_size and (t["width"], t["height"]) == tuple(skip_size):
            continue
        out.append(t)
    return out


def default_safe(width: int, height: int) -> tuple[dict, str]:
    """Safe fractions for a comp with no platform named: the 9:16 union for tall frames, else the nearest platform."""
    if width and height and width / height < 0.6:
        return P.safe_fractions(P.VERTICAL), "9:16 social"
    k = P.nearest(width, height)
    return dict(P.PLATFORMS[k]["safe"]), P.PLATFORMS[k]["label"]


# ================================================================ text parsing

_UNIT = {"s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0}
_COLORS = {"black": [0, 0, 0], "white": [1, 1, 1], "grey": [0.5, 0.5, 0.5], "gray": [0.5, 0.5, 0.5]}
_WORD = (r"(?:\d+[:x]\d+|vertical|square|portrait|landscape|horizontal|widescreen|youtube|yt|shorts?|reels?|tik ?tok|"
         r"stor(?:y|ies)|instagram|insta|tall)")
_SPEC = rf"{_WORD}(?: {_WORD})*"
_TAIL = (r"(?: (?:at |of |for |with |and |in )?(?:\d+(?:\.\d+)?(?: ?(?:fps|secs?|seconds?|s|mins?|minutes?))|"
         r"\d{3,5} ?x ?\d{3,5}))*")
_VERB = r"(?:make|create|new|build|add|start)(?: me)?(?: an?)?(?: new)?"


def seconds_in(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?) ?(mins?|minutes?|secs?|seconds?|s)\b", text)
    return float(m.group(1)) * _UNIT[m.group(2)] if m else None


def fps_in(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?) ?fps", text)
    return float(m.group(1)) if m else None


def size_in(text: str) -> tuple[int, int] | None:
    m = re.search(r"(\d{3,5}) ?x ?(\d{3,5})", text)
    return (int(m.group(1)), int(m.group(2))) if m else None


def platform_in(text: str) -> str | None:
    t = re.sub(r"\d{3,5} ?x ?\d{3,5}", " ", text)
    keys = P.parse_list(t)
    return keys[0] if keys else None


def _ratio_key(text: str) -> str | None:
    m = re.search(r"(?<!\d)(\d{1,2})[:x](\d{1,2})(?!\d)", text)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    for k in P.PLATFORMS:
        if P.ratio_pair(k) == (a, b):
            return k
    raise SkillError(f"no social size for {a}:{b}; give a size like 1080x1350")


# ================================================================ create

def create_spec(text: str = "", platform=None, width=None, height=None, fps=None, duration=None, name=None, **extra) -> dict:
    """Build the aeCompCreate spec from phrase words and/or explicit values (explicit wins)."""
    t = (text or "").lower()
    key = P.canon(platform) if platform else None
    if platform and not key:
        raise SkillError(f"unknown platform {platform!r}; use one of {', '.join(P.PLATFORMS)}")
    key = key or _ratio_key(t) or platform_in(t)
    size = (int(width), int(height)) if width and height else size_in(t)
    spec: dict = dict(extra)
    if size:
        spec["width"], spec["height"] = size
        key = key or P.from_size(*size)
    elif key:
        spec["width"], spec["height"] = P.PLATFORMS[key]["width"], P.PLATFORMS[key]["height"]
    f = num(fps) if fps not in (None, "", "match") else fps_in(t)
    if f:
        spec["fps"] = f
    d = num(duration) if duration not in (None, "") else seconds_in(re.sub(r"\d+(?:\.\d+)? ?fps", " ", t))
    if d:
        spec["duration"] = d
    if name:
        spec["name"] = str(name)
    elif key and "from this" not in t and not extra.get("fromSelection"):
        label = P.PLATFORMS[key]["label"]
        spec["name"] = f"{label} {P.ratio(key).replace(':', 'x')}"
    if key and "safe" not in spec and extra.get("safeZones"):
        spec["safe"], spec["safeLabel"] = dict(P.PLATFORMS[key]["safe"]), P.PLATFORMS[key]["label"]
    spec.pop("safeZones", None)
    return spec


def _create(ctx, spec: dict) -> str:
    with ctx.group("new comp"):
        r = ctx.change("aeCompCreate", {"specJson": json.dumps(spec)})
    return _created_sentence(r)


def _created_sentence(r: dict) -> str:
    n = len(r.get("layers") or [])
    fps = f"{r['fps']:.2f}".rstrip("0").rstrip(".")
    s = f"Made {r['name']}, {r['width']}x{r['height']} at {fps} fps, {r['duration']:.2f}".rstrip("0").rstrip(".")
    s += f" s{', ' + str(n) + ' layer' + ('s' if n != 1 else '') if n else ''}"
    return s + ("." if r.get("verified", True) else ". After Effects read back different settings, check the comp.")


@command("ae_comp_from_selection",
         rf"{_VERB} comp(?:osition)? (?:from|with|out of) (?:this|these|the selected|selected|my selected|the selection)"
         r"(?: (?:clips?|footage|items?|files?|videos?|media|shots?))?(?P<seq>(?: (?:end to end|back to back|in a row|one after (?:the )?another|in sequence)))?",
         rf"(?:{_VERB} )?comp(?:osition)? from (?:this|these|selected)(?: (?:clips?|footage|items?|files?|videos?|media|shots?))?(?P<seq2>(?: (?:end to end|back to back|in a row|one after (?:the )?another|in sequence)))?",
         examples=["make a comp from this", "new comp from these clips", "new comp from these clips end to end"], priority=2)
def comp_from_selection(ctx, seq=None, seq2=None):
    return _create(ctx, {"fromSelection": True, "sequence": bool(seq or seq2)})


@command("ae_new_comp",
         rf"(?:{_VERB} )?(?P<spec>{_SPEC}) (?:size )?comp(?:osition)?(?P<tail>{_TAIL})",
         rf"{_VERB} comp(?:osition)?(?P<tail2>{_TAIL})",
         rf"(?P<spec3>{_SPEC}) (?:size )?(?:ka|ki|ke) comp(?:osition)? (?:banao|bana do|bana de|banado|bana)(?P<tail3>{_TAIL})",
         examples=["new 9:16 comp", "9:16 comp 1080x1920 30 fps", "new square comp 10 seconds", "reels size ka comp banao"], priority=1)
def new_comp(ctx, spec=None, tail=None, tail2=None, spec3=None, tail3=None):
    words = " ".join(x for x in (spec, spec3, tail, tail2, tail3) if x)
    if not words.strip():
        raise SkillError("what size: say 9:16, square, reels or 1080x1920")
    return _create(ctx, create_spec(words))


@tool("ae_comp_create",
      "Make a new composition. Give a platform (youtube, shorts, reels, tiktok, story, square, portrait45) or width and height; "
      "fps and duration optional (default 30 fps, 10 s). from_selection builds it from the footage selected in the Project panel "
      "(size, frame rate and length come from that footage unless given; sequence=true lays the clips end to end). "
      "Opens the comp. One undo step.",
      {"name": "str, optional", "platform": "youtube|shorts|reels|tiktok|story|square|portrait45", "width": "int px", "height": "int px",
       "fps": "number 1-99", "duration": "seconds", "from_selection": "bool, use the selected footage", "sequence": "bool, clips end to end",
       "fit": "fit|fill|none, how footage is scaled when sizes differ (default fit)", "background": "black|white|grey|#rrggbb",
       "safe_zones": "bool, add the platform's safe-zone guide", "open": "bool, default true"},
      keywords=["comp", "composition", "new", "create", "9:16", "vertical", "square", "reels", "tiktok", "shorts", "size", "footage", "selected"])
def comp_create_tool(ctx, name=None, platform=None, width=None, height=None, fps=None, duration=None, from_selection=False,
                     sequence=False, fit=None, background=None, safe_zones=False, open=True):
    extra: dict = {}
    if from_selection:
        extra["fromSelection"] = True
    if sequence:
        extra["sequence"] = True
    if fit:
        extra["fit"] = fit
    if background:
        extra["bg"] = color(background)
    if open is False:
        extra["open"] = False
    if safe_zones:
        extra["safeZones"] = True
    spec = create_spec("", platform, width, height, fps, duration, name, **extra)
    with ctx.group("new comp"):
        r = ctx.change("aeCompCreate", {"specJson": json.dumps(spec)})
    return {"summary": _created_sentence(r), **r}


def color(text) -> list[float]:
    if isinstance(text, (list, tuple)) and len(text) == 3:
        return [float(x) for x in text]
    t = str(text).strip().lower()
    if t in _COLORS:
        return list(_COLORS[t])
    m = re.fullmatch(r"#?([0-9a-f]{6})", t)
    if not m:
        raise SkillError("background must be black, white, grey or a #rrggbb colour")
    h = m.group(1)
    return [round(int(h[i:i + 2], 16) / 255, 4) for i in (0, 2, 4)]


# ================================================================ variants

def _source(ctx) -> dict:
    snap = ctx.snapshot(light=True)
    c = snap.get("comp")
    if not c:
        raise SkillError("open the comp you want versions of first")
    return c


def _variants(ctx, keys, method="precomp", mode="fill", blur_fill=None, safe_zones=False) -> dict:
    c = _source(ctx)
    ts = targets_for(keys, (c["width"], c["height"]))
    if not ts:
        raise SkillError(f"{c['name']} is already that size")
    spec = {"targets": ts, "method": "deep" if method == "deep" else "precomp", "mode": "fit" if mode in ("fit", "contain") else "fill",
            "safeZone": bool(safe_zones)}
    if blur_fill is not None:
        spec["blurFill"] = bool(blur_fill)
    with ctx.group("social variants"):
        r = ctx.change("aeCompVariant", {"specJson": json.dumps(spec)}, timeout=60)
    return r


def _variant_sentence(r: dict) -> str:
    vs = r.get("variants") or []
    names = ", ".join(v["name"] for v in vs)
    bad = [v["name"] for v in vs if not v.get("verified", True)]
    warn = [w for v in vs for w in v.get("warnings") or []]
    s = f"Made {len(vs)} version{'s' if len(vs) != 1 else ''}: {names}."
    if bad:
        s += f" After Effects read back a different size for {', '.join(bad)}."
    if warn:
        s += " " + "; ".join(dict.fromkeys(warn)).capitalize() + "."
    return s


def _opts(text: str) -> dict:
    t = (text or "").lower()
    out: dict = {}
    if re.search(r"\b(?:fit|contain|letterbox|bars|blur\w*)\b", t):
        out["mode"] = "fit"
    if re.search(r"\b(?:fill|cover|crop\w*)\b", t):
        out["mode"] = "fill"
    if re.search(r"\b(?:no|without) blur", t):
        out["blur_fill"] = False
    if re.search(r"\bdeep\b|\bduplicate\b", t):
        out["method"] = "deep"
    if re.search(r"\bsafe ?zones?\b", t):
        out["safe_zones"] = True
    return out


@command("ae_make_variants",
         rf"(?:make|create|build|generate)(?: me)?(?: an?| the)? (?P<spec>.+?) (?:versions?|variants?|sizes?|formats?|cuts?)(?: of (?:this|the) comp(?:osition)?)?(?P<rest>(?: (?:with|using|in|as|fit|fill|cover|contain|deep|no|without|and|safe).*)?)",
         examples=["make a vertical version", "make reels and square versions", "make a square version with blurred background"], priority=1)
def make_variants(ctx, spec, rest=None):
    keys = P.parse_list(spec) or P.parse_list(spec.replace("social", ""))
    if not keys:
        raise SkillError("which sizes: vertical, square, reels, portrait, youtube or all social sizes")
    return _variant_sentence(_variants(ctx, keys, **_opts((rest or "") + " " + spec)))


@command("ae_make_all_social",
         r"(?:make|create|build|generate)(?: me)?(?: all| every)?(?: the)? (?:social )?(?:sizes|formats|versions|variants)(?: of (?:this|the) comp(?:osition)?)?(?P<rest>.*)",
         r"(?:make|create|build|generate)(?: me)? all (?:the )?social (?:sizes|formats|versions|variants)?(?P<rest2>.*)",
         r"(?:make|create|build|generate)(?: me)? (?:every|all) size(?P<rest3>.*)",
         examples=["make all social sizes"], priority=2)
def make_all_social(ctx, rest=None, rest2=None, rest3=None):
    return _variant_sentence(_variants(ctx, P.ALL_FORMATS, **_opts(" ".join(x for x in (rest, rest2, rest3) if x))))


@tool("ae_comp_variant",
      "Make social-size versions of the open comp. targets: list of platforms (youtube, shorts, reels, tiktok, story, square, "
      "portrait45) or 'all'. Default method: a new comp per size with the original as one precomp layer, mode 'fill' (cover, crops) "
      "or 'fit' (whole frame, blurred copy behind unless blur_fill=false). method 'deep' duplicates the comp and moves every "
      "layer with one Reframe null. Skips the source's own size. One undo step.",
      {"targets": "list of platform keys, or 'all'", "mode": "fill|fit (default fill)", "method": "precomp|deep (default precomp)",
       "blur_fill": "bool, blurred background for fit (default true)", "safe_zones": "bool, add a safe-zone guide to each version"},
      keywords=["variant", "version", "vertical", "square", "reels", "social", "reframe", "9:16", "resize", "all sizes", "precomp", "fit", "fill"])
def comp_variant_tool(ctx, targets="all", mode="fill", method="precomp", blur_fill=None, safe_zones=False):
    if isinstance(targets, str) and targets.strip().lower() in ("all", "everything"):
        keys = list(P.ALL_FORMATS)
    elif isinstance(targets, str):
        keys = P.parse_list(targets) or ([targets] if P.canon(targets) else [])
    else:
        keys = [P.canon(x) for x in targets or []]
    if not keys or any(k is None for k in keys):
        raise SkillError(f"targets must be platform keys ({', '.join(P.PLATFORMS)}) or 'all'")
    r = _variants(ctx, keys, method, mode, blur_fill, safe_zones)
    return {"summary": _variant_sentence(r), **r}


# ================================================================ safe zones

def _safe(ctx, show, platform=None) -> dict:
    spec: dict = {"show": show}
    if show is not False:
        key = P.canon(platform) if platform else None
        if platform and not key:
            raise SkillError(f"unknown platform {platform!r}")
        if key:
            spec["safe"], spec["label"] = dict(P.PLATFORMS[key]["safe"]), P.PLATFORMS[key]["label"]
        else:
            c = _source(ctx)
            spec["safe"], spec["label"] = default_safe(c["width"], c["height"])
    with ctx.group("safe zones"):
        return ctx.change("aeCompSafeZone", {"specJson": json.dumps(spec)})


def _safe_sentence(r: dict) -> str:
    if not r.get("shown"):
        n = r.get("removed", 0)
        return f"Removed the safe-zone guide from {r.get('comp', 'the comp')}." if n else "No safe-zone guide in this comp."
    b = r["rect"]
    return f"Safe zones on ({r.get('label') or 'custom'}): keep text inside {b['w']}x{b['h']} at {b['x']},{b['y']}."


_PL = r"(?:you ?tube shorts?|yt shorts?|shorts?|insta(?:gram)? reels?|reels?|tik ?tok|insta(?:gram)? stor(?:y|ies)|stor(?:y|ies)|square|portrait|4:5|1:1|9:16|vertical|youtube|16:9)"
_ZONE = r"safe[ -]?(?:zones?|areas?|margins?|guides?)"


@command("ae_safe_zones_show",
         rf"(?:show|display|add|draw|turn on|enable|put)(?: me)?(?: the| my)? (?:(?P<p1>{_PL}) )?{_ZONE}(?: (?:on|for|of|in)(?: the)?(?: this| my)?(?: (?P<p2>{_PL}))?(?: comp(?:osition)?)?)?(?: guides?)?",
         rf"(?:show|display)(?: me)?(?: the)? (?P<p3>{_PL}) {_ZONE}",
         examples=["show safe zones for reels", "show safe zones"], priority=1)
def safe_show(ctx, p1=None, p2=None, p3=None):
    return _safe_sentence(_safe(ctx, True, p1 or p2 or p3))


@command("ae_safe_zones_hide",
         rf"(?:hide|remove|delete|clear|turn off|disable|take off)(?: the| my)?(?: {_PL})? {_ZONE}(?: guides?)?(?: (?:on|from|in) (?:this|the) comp(?:osition)?)?",
         examples=["hide safe zones"], priority=1)
def safe_hide(ctx):
    return _safe_sentence(_safe(ctx, False))


@command("ae_safe_zones_toggle", rf"toggle(?: the)?(?: (?P<p>{_PL}))? {_ZONE}", examples=["toggle safe zones"], priority=1)
def safe_toggle(ctx, p=None):
    return _safe_sentence(_safe(ctx, "toggle", p))


@tool("ae_comp_safe_zones",
      "Show or hide a safe-zone guide in the open comp: a locked, shy guide shape layer (never renders) with the unsafe bands "
      "in red and the safe box outlined. platform picks the margins (default: 9:16 social union for tall comps).",
      {"show": "bool or 'toggle' (default true)", "platform": "youtube|shorts|reels|tiktok|story|square|portrait45, optional"},
      keywords=["safe zone", "safe area", "guide", "margins", "captions", "ui overlay", "reels", "tiktok"])
def safe_tool(ctx, show=True, platform=None):
    r = _safe(ctx, "toggle" if show == "toggle" else bool(show), platform)
    return {"summary": _safe_sentence(r), **r}


# ================================================================ settings

def _settings(ctx, spec: dict) -> str:
    with ctx.group("comp settings"):
        r = ctx.change("aeCompSettings", {"specJson": json.dumps(spec)})
    fps = f"{r['fps']:.2f}".rstrip("0").rstrip(".")
    dur = f"{r['duration']:.2f}".rstrip("0").rstrip(".")
    s = f"{r['name']} is now {r['width']}x{r['height']} at {fps} fps, {dur} s ({', '.join(r.get('changed') or [])} changed)"
    return s + ("." if r.get("verified", True) else ". After Effects read back different values, check the comp.")


_N = r"(?P<n>{num})"


@command("ae_comp_settings_cmd",
         rf"(?:make|set|change)(?: the)? comp(?:osition)?(?: duration| length)?(?: to| be)? {_N} ?(?P<u>mins?|minutes?|secs?|seconds?|s)(?: long)?",
         rf"(?:set|change) (?:the )?comp(?:osition)? (?:duration|length) (?:to )?{_N} ?(?P<u2>mins?|minutes?|secs?|seconds?|s)",
         rf"(?:make|set|change)(?: the)? comp(?:osition)?(?: frame ?rate| fps)?(?: to| at)? (?P<fps>\d+(?:\.\d+)?) ?fps",
         rf"(?:set|change) (?:the )?comp(?:osition)? (?:frame ?rate|fps) (?:to )?(?P<fps2>\d+(?:\.\d+)?)",
         r"(?:make|set|change|resize)(?: the)? comp(?:osition)?(?: size)?(?: to)? (?P<w>\d{3,5}) ?x ?(?P<h>\d{3,5})",
         r"trim(?: the)? comp(?:osition)?(?: to)?(?: the)? work ?area(?P<trim>)",
         r"(?:crop|cut) (?:the )?comp(?:osition)? to (?:the )?work ?area(?P<trim2>)",
         r"(?:set |fit |snap |match )?(?:the )?work ?area to (?:the )?(?:layers?|layer span|layer length|clips?)(?: span| length)?(?P<wa>)",
         r"(?:make|set|change)(?: the)? comp(?:osition)? (?:background|bg)(?: colou?r)?(?: to)? (?P<bg>black|white|gr[ae]y|#?[0-9a-f]{6})",
         examples=["make the comp 15 seconds", "set comp to 60 fps", "trim comp to work area"], priority=1)
def comp_settings_cmd(ctx, n=None, u=None, u2=None, fps=None, fps2=None, w=None, h=None, trim=None, trim2=None, wa=None, bg=None):
    spec: dict = {}
    if n is not None:
        v = num(n)
        if not v:
            raise SkillError("how many seconds?")
        spec["duration"] = v * _UNIT[u or u2]
    if fps or fps2:
        spec["fps"] = float(fps or fps2)
    if w and h:
        spec["width"], spec["height"] = int(w), int(h)
    if trim is not None or trim2 is not None:
        spec["trimToWork"] = True
    if wa is not None:
        spec["workToLayers"] = True
    if bg:
        spec["bg"] = color(bg)
    return _settings(ctx, spec)


@tool("ae_comp_settings",
      "Change the open comp: size, frame rate, duration, background colour, name; set the work area to the layer span; or trim the "
      "comp to its work area (layers shift so the work area starts at 0). One undo step.",
      {"name": "str", "width": "int px", "height": "int px", "fps": "number 1-99", "duration": "seconds", "background": "black|white|grey|#rrggbb",
       "work_to_layers": "bool, work area = span of the layers", "trim_to_work_area": "bool"},
      keywords=["comp", "settings", "duration", "length", "fps", "frame rate", "size", "background", "work area", "trim"])
def comp_settings_tool(ctx, name=None, width=None, height=None, fps=None, duration=None, background=None, work_to_layers=False,
                       trim_to_work_area=False):
    spec: dict = {}
    if name:
        spec["name"] = str(name)
    if width and height:
        spec["width"], spec["height"] = int(width), int(height)
    elif width or height:
        raise SkillError("give width and height together")
    if fps:
        spec["fps"] = float(fps)
    if duration:
        spec["duration"] = float(duration)
    if background:
        spec["bg"] = color(background)
    if work_to_layers:
        spec["workToLayers"] = True
    if trim_to_work_area:
        spec["trimToWork"] = True
    if not spec:
        raise SkillError("nothing to change")
    with ctx.group("comp settings"):
        r = ctx.change("aeCompSettings", {"specJson": json.dumps(spec)})
    return {"summary": _settings_summary(r), **r}


def _settings_summary(r: dict) -> str:
    return f"{r['name']}: {r['width']}x{r['height']}, {r['fps']} fps, {r['duration']} s; changed {', '.join(r.get('changed') or [])}"
