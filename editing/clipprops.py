"""Clip properties: opacity, blend mode, rotation, flip, crop, scale-to-frame, enable/disable, rename, label, reset.

Every change is one bridge call (nimbusClipPropsApply in host/nimbus/clipprops.jsx) that sets the values and reads
them back, so the reply only claims what Premiere confirmed. "This" means the selected clips, else the clip under
the playhead (ctx.targets).
"""
from __future__ import annotations

import json
import re

from .core import NeedsApproval, SkillError, command, num, tool, track as parse_track

MANY = 30  # more clips than this at once: ask first

# ---------------------------------------------------------------- names

BLEND_MODES = ["Normal", "Darken", "Multiply", "Color Burn", "Linear Burn", "Lighten", "Screen", "Color Dodge",
               "Linear Dodge (Add)", "Overlay", "Soft Light", "Hard Light", "Vivid Light", "Linear Light", "Pin Light",
               "Hard Mix", "Difference", "Exclusion", "Hue", "Saturation", "Color", "Luminosity"]
_BLEND_ALIASES = {"add": "Linear Dodge (Add)", "linear dodge": "Linear Dodge (Add)", "additive": "Linear Dodge (Add)",
                  "dodge": "Color Dodge", "burn": "Color Burn", "none": "Normal", "default": "Normal",
                  "softlight": "Soft Light", "hardlight": "Hard Light"}

# Premiere's default label colours, in index order (set by the user in Preferences, so names can differ).
LABEL_COLORS = ["Violet", "Iris", "Caribbean", "Lavender", "Cerulean", "Forest", "Rose", "Mango", "Purple", "Blue",
                "Teal", "Magenta", "Tan", "Green", "Brown", "Yellow"]
_LABEL_ALIASES = {"red": "Rose", "pink": "Rose", "orange": "Mango", "cyan": "Caribbean", "aqua": "Caribbean",
                  "turquoise": "Teal", "dark green": "Forest", "light green": "Green", "lime": "Green",
                  "light blue": "Cerulean", "violet": "Violet", "lilac": "Lavender", "beige": "Tan"}


def parse_blend(text: str) -> str:
    """'multiply', 'Linear Dodge', 'add' -> Premiere's blend-mode name."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower()).replace(" mode", "").replace(" blend", "").strip()
    for m in BLEND_MODES:
        if m.lower() == t:
            return m
    if t in _BLEND_ALIASES:
        return _BLEND_ALIASES[t]
    for m in BLEND_MODES:  # 'linear dodge' style prefixes
        if m.lower().startswith(t) and len(t) >= 4:
            return m
    raise SkillError(f"I don't know the blend mode {text!r}. Try: " + ", ".join(BLEND_MODES[:12]) + ", ...")


def parse_label(text) -> tuple[int, str]:
    """'red', 'blue', 'mango', 6 -> (label index, colour name)."""
    if isinstance(text, (int, float)) or str(text).strip().isdigit():
        i = int(float(text))
        if 0 <= i < len(LABEL_COLORS):
            return i, LABEL_COLORS[i]
        raise SkillError("label numbers go from 0 to 15")
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    name = _LABEL_ALIASES.get(t)
    for i, c in enumerate(LABEL_COLORS):
        if c.lower() == t or c == name:
            return i, c
    raise SkillError(f"I don't know the label colour {text!r}. Try: " + ", ".join(LABEL_COLORS) + ", or red/orange/pink")


# ---------------------------------------------------------------- pure logic

def fit_scale(mode: str, seq_w: float, seq_h: float, src_w: float, src_h: float) -> float | tuple[float, float]:
    """Motion scale (%) that makes a source fit (letterbox), fill (crop overflow) or stretch to the frame."""
    kx, ky = seq_w / src_w, seq_h / src_h
    if mode == "fill":
        return round(max(kx, ky) * 100, 2)
    if mode == "stretch":
        return round(kx * 100, 2), round(ky * 100, 2)
    return round(min(kx, ky) * 100, 2)


def pct(v, what: str, lo: float = 0.0, hi: float = 100.0) -> float:
    n = num(v)
    if n is None:
        raise SkillError(f"{what}: I need a number")
    if not lo <= n <= hi:
        raise SkillError(f"{what} must be between {lo:g} and {hi:g}")
    return n


def _fmt(n) -> str:
    return f"{float(n):.2f}".rstrip("0").rstrip(".")


def _clips(n: int) -> str:
    return "1 clip" if n == 1 else f"{n} clips"


_REASONS = {"animated": "has keyframes on it", "nosource": "I could not find its source size",
            "clip not found": "the clip moved or was deleted"}


def tally(results: list[dict], op: str) -> dict:
    """How one op went across the clips: ok (confirmed), unverified (Premiere did not echo the value), failed reasons."""
    ok = unverified = 0
    failed: dict[str, int] = {}
    for r in results:
        rows = [x for x in r.get("ops", []) if x.get("op") == op]
        if r.get("error") and not rows:
            failed[_REASONS.get(r["error"], r["error"])] = failed.get(_REASONS.get(r["error"], r["error"]), 0) + 1
        for x in rows:
            if not x.get("ok"):
                why = _REASONS.get(x.get("reason", ""), x.get("reason") or "failed")
                failed[why] = failed.get(why, 0) + 1
            elif x.get("verified"):
                ok += 1
            else:
                unverified += 1
    return {"ok": ok, "unverified": unverified, "failed": failed}


def report(results: list[dict], done: list[tuple[str, str]], verb: str = "Set") -> str:
    """done: [(op, phrase)] e.g. [("opacity", "opacity to 50%")]. Builds the honest one-line answer."""
    phrases, problems, count = [], [], 0
    for op, phrase in done:
        t = tally(results, op)
        if t["ok"]:
            phrases.append(phrase)
            count = max(count, t["ok"])
        for why, n in t["failed"].items():
            problems.append(f"{_clips(n)} skipped ({why})")
        if t["unverified"]:
            problems.append(f"could not confirm {phrase} on {_clips(t['unverified'])}: Premiere did not take the value")
    if not phrases:
        raise SkillError("; ".join(problems) or "nothing changed")
    what = " and ".join(p for p in phrases if p)
    msg = f"{verb} {what} on {_clips(count)}" if what else f"{verb} {_clips(count)}"
    return msg + ("; " + "; ".join(problems) if problems else "")


# ---------------------------------------------------------------- targets and the one bridge call

def _row(c: dict, kind: str | None = None) -> dict:
    return {"kind": kind or c.get("trackType", "video"), "track": c["track"], "clip": c["index"], "name": c.get("name", "")}


def _targets(ctx, kinds: str = "video", scope: str | None = None) -> list[dict]:
    """The clips to change. scope: None/'selected' = selection or playhead clip; 'all' = every video clip;
    'v2' / 'a1' = every clip on that track. kinds: 'video' or 'both' (video + audio: enable, rename, label).
    Clips on locked tracks are left out, and it is an error when that leaves nothing."""
    rows = _targets_any(ctx, kinds, scope)
    tl = ctx.timeline()
    locked = {(k, t["index"]) for k in ("video", "audio") for t in tl["tracks"][k] if t.get("locked")}
    kept = [r for r in rows if (r["kind"], r["track"]) not in locked]
    if rows and not kept:
        raise SkillError("those clips are on a locked track; unlock it first")
    return kept


def _targets_any(ctx, kinds: str = "video", scope: str | None = None) -> list[dict]:
    s = (scope or "selected").strip().lower()
    if s in ("selected", "this", "playhead", ""):
        if kinds == "both":
            sel = ctx.selected("video") + ctx.selected("audio")
            if sel:
                return [_row(c) for c in sel]
        return [_row(c, "video") for c in ctx.targets("video")]
    tl = ctx.timeline()
    if s == "all":
        return [_row(dict(c, track=t["index"]), "video") for t in tl["tracks"]["video"] for c in t["clips"]]
    tr = parse_track(s)
    if not tr:
        raise SkillError(f"scope {scope!r}: use selected, all, or a track like v2 or a1")
    kind, idx = tr
    tracks = tl["tracks"][kind]
    if idx >= len(tracks):
        raise SkillError(f"there is no {kind} track {idx + 1}")
    return [_row(dict(c, track=idx), kind) for c in tracks[idx]["clips"]]


def _guard(ctx, n: int, what: str) -> None:
    if n == 0:
        raise SkillError("no clips there to change")
    if n > MANY and not ctx.approved:
        raise NeedsApproval(f"{what} on {n} clips?", [f"{n} clips will change; Undo takes it back"])


def _apply(ctx, targets: list[dict], ops, timeout: float = 40.0) -> list[dict]:
    """One round trip. ops: a dict for every clip, or fn(target) -> dict. Counts the real undo steps."""
    spec = {"targets": [dict(t, ops=ops(t) if callable(ops) else ops) for t in targets]}
    r = ctx.change("nimbusClipPropsApply", {"specJson": json.dumps(spec)}, undo_steps=0, timeout=timeout)
    ctx.steps += int(r.get("steps", 0))
    return r.get("results", [])


def _run(ctx, label: str, targets, ops: dict, done: list[tuple[str, str]], verb: str = "Set") -> str:
    _guard(ctx, len(targets), label)
    with ctx.group(label):
        results = _apply(ctx, targets, ops)
        return report(results, done, verb)


# ---------------------------------------------------------------- handlers

def opacity(ctx, value, scope=None):
    v = pct(value, "opacity")
    return _run(ctx, f"Opacity {_fmt(v)}", _targets(ctx, "video", scope), {"opacity": v}, [("opacity", f"opacity to {_fmt(v)}%")])


def set_blend(ctx, mode, scope=None):
    m = parse_blend(mode)
    return _run(ctx, f"Blend {m}", _targets(ctx, "video", scope), {"blend": m}, [("blend", f"blend mode to {m}")])


def set_rotation(ctx, degrees=None, by=None, scope=None):
    if by is not None:
        d = num(by)
        if d is None:
            raise SkillError("rotation: I need a number of degrees")
        return _run(ctx, "Rotate", _targets(ctx, "video", scope), {"rotateBy": d},
                    [("rotateBy", f"{_fmt(abs(d))} degrees {'clockwise' if d >= 0 else 'counterclockwise'}")], verb="Rotated by")
    d = num(degrees)
    if d is None:
        raise SkillError("rotation: I need a number of degrees")
    return _run(ctx, "Rotation", _targets(ctx, "video", scope), {"rotation": d}, [("rotation", f"rotation to {_fmt(d)} degrees")])


def flip(ctx, axis="horizontal", scope=None):
    a = "vertical" if str(axis or "").lower().startswith("v") else "horizontal"
    key = "flipV" if a == "vertical" else "flipH"
    targets = _targets(ctx, "video", scope)
    _guard(ctx, len(targets), f"Flip {a}")
    with ctx.group(f"Flip {a}"):
        results = _apply(ctx, targets, {key: True})
        t = tally(results, key)
        already = sum(1 for r in results for x in r.get("ops", []) if x.get("op") == key and x.get("already"))
        fresh = t["ok"] - already
        if not t["ok"]:
            raise SkillError("; ".join(t["failed"]) or "the flip did not apply")
        msg = f"Flipped {_clips(fresh)} {a}ly" if fresh else f"Already flipped {a}ly"
        if already and fresh:
            msg += f"; {_clips(already)} already were"
        if already:
            msg += " (to undo a flip, remove the effect in Effect Controls)"
        return msg


def crop(ctx, sides: dict, scope=None):
    clean = {k: pct(v, f"crop {k}") for k, v in sides.items() if v is not None and k in ("left", "right", "top", "bottom")}
    if not clean:
        raise SkillError("crop: tell me which edge and how many percent")
    if clean.get("left", 0) + clean.get("right", 0) >= 100 or clean.get("top", 0) + clean.get("bottom", 0) >= 100:
        raise SkillError("those crops would remove the whole picture")
    phrase = ", ".join(f"{k} {_fmt(v)}%" for k, v in clean.items())
    return _run(ctx, "Crop", _targets(ctx, "video", scope), {"crop": clean}, [("crop", f"crop to {phrase}")])


def uncrop(ctx, scope=None):
    targets = _targets(ctx, "video", scope)
    _guard(ctx, len(targets), "Reset crop")
    with ctx.group("Reset crop"):
        results = _apply(ctx, targets, {"cropReset": True})
        if not tally(results, "crop")["ok"]:
            raise SkillError("; ".join(tally(results, "crop")["failed"]) or "could not reset the crop")
        return f"Crop reset on {_clips(tally(results, 'crop')['ok'])}"


def fit(ctx, mode="fit", scope=None):
    """Scale clips to the sequence frame: fit (letterbox), fill (crop the overflow) or stretch."""
    mode = mode if mode in ("fit", "fill", "stretch") else "fit"
    tl = ctx.timeline()
    seq_w, seq_h = float(tl.get("width") or 0), float(tl.get("height") or 0)
    if not (seq_w and seq_h):
        raise SkillError("I could not read the sequence frame size")
    targets = _targets(ctx, "video", scope)
    _guard(ctx, len(targets), "Scale to frame")
    base = {"mode": mode, "seqW": seq_w, "seqH": seq_h}
    with ctx.group("Scale to frame"):
        results = _apply(ctx, targets, {"fit": base})
        # Clips whose source size Premiere would not tell us: read the file with ffmpeg and try again.
        media = {(t["index"], c["index"]): c.get("mediaPath", "") for t in tl["tracks"]["video"] for c in t["clips"]}
        retry: dict = {}
        for t, r in zip(targets, results):
            if any(x.get("op") == "fit" and x.get("reason") == "nosource" for x in r.get("ops", [])):
                size = _probe_size(media.get((t["track"], t["clip"]), ""))
                if size:
                    retry[(t["track"], t["clip"])] = dict(base, srcW=size[0], srcH=size[1])
        if retry:
            again = [t for t in targets if (t["track"], t["clip"]) in retry]
            sub = _apply(ctx, again, lambda t: {"fit": retry[(t["track"], t["clip"])]})
            by_clip = {(t["track"], t["clip"]): s for t, s in zip(again, sub)}
            results = [by_clip.get((r["track"], r["clip"]), r) for r in results]
        t = tally(results, "fit")
        if not t["ok"] and not t["unverified"]:
            raise SkillError("; ".join(t["failed"]) or "nothing was scaled")
        word = {"fit": "fit inside the frame", "fill": "filling the frame", "stretch": "stretched to the frame"}[mode]
        msg = f"Scaled {_clips(t['ok'])} to {word} ({int(seq_w)}x{int(seq_h)})"
        extra = [f"{_clips(n)} skipped ({why})" for why, n in t["failed"].items()]
        if t["unverified"]:
            extra.append(f"could not confirm {_clips(t['unverified'])}")
        return msg + ("; " + "; ".join(extra) if extra else "")


def _probe_size(path: str):
    """(width, height) of a media file via ffmpeg, or None."""
    if not path:
        return None
    try:
        import video
        info = video.probe(path)
        if info.get("has_video") and info.get("width"):
            return info["width"], info["height"]
    except Exception:
        return None
    return None


def set_enabled(ctx, enabled: bool, scope=None):
    word = "Enabled" if enabled else "Disabled"
    return _run(ctx, word + " clip", _targets(ctx, "both", scope), {"enabled": bool(enabled)}, [("enabled", "")], verb=word)


def rename(ctx, name: str, scope=None):
    name = (name or "").strip()
    if not name:
        raise SkillError("rename: what should it be called?")
    # One name for one clip; several clips get numbered so they stay distinguishable.
    targets = [t for t in _targets(ctx, "both", scope)]
    vids = [t for t in targets if t["kind"] == "video"]
    targets = vids or targets
    _guard(ctx, len(targets), "Rename")
    with ctx.group("Rename"):
        results = _apply(ctx, targets, lambda t: {"name": name if len(targets) == 1 else f"{name} {targets.index(t) + 1:02d}"})
        t = tally(results, "name")
        if not t["ok"]:
            raise SkillError("; ".join(t["failed"]) or "Premiere would not rename it")
        return f"Renamed {_clips(t['ok'])} to {name}" if len(targets) == 1 else f"Renamed {_clips(t['ok'])} {name} 01, 02, ..."


def label(ctx, color, scope=None):
    idx, cname = parse_label(color)
    targets = _targets(ctx, "both", scope)
    _guard(ctx, len(targets), f"Label {cname}")
    with ctx.group(f"Label {cname}"):
        results = _apply(ctx, targets, {"label": idx})
        t = tally(results, "label")
        if not t["ok"]:
            raise SkillError("; ".join(t["failed"]) or "the label did not stick")
        return f"Labelled {_clips(t['ok'])} {cname} (the label is on the source clip, so other uses of it change too)"


def reset(ctx, what="motion", scope=None):
    """what: motion (position, scale, rotation, anchor), opacity (opacity + blend), crop, or all."""
    what = (what or "motion").lower()
    if what not in ("motion", "opacity", "crop", "all"):
        raise SkillError("reset what? motion, opacity, crop or all")
    targets = _targets(ctx, "video", scope)
    _guard(ctx, len(targets), f"Reset {what}")
    ops = {}
    done = []
    if what in ("motion", "all"):
        ops["resetMotion"] = True
        done.append(("resetMotion", "motion"))
    if what in ("opacity", "all"):
        ops["resetOpacity"] = True
        done.append(("resetOpacity", "opacity and blend"))
    if what in ("crop", "all"):
        ops["cropReset"] = True
        done.append(("crop", "crop"))
    # Resetting removes keyframes: look first, and ask before throwing animation away.
    probe = _apply(ctx, targets, {"probeAnimated": True})
    animated = [r for r in probe if any(x.get("op") == "animated" and x.get("value") for x in r.get("ops", []))]
    if animated and not ctx.approved:
        raise NeedsApproval(f"{_clips(len(animated))} have keyframes. Resetting {what} removes them. Go ahead?",
                            [r.get("name", "") for r in animated][:10])
    with ctx.group(f"Reset {what}"):
        results = _apply(ctx, targets, dict(ops, clearKeyframes=bool(animated)))
        ok = max(tally(results, op)["ok"] for op, _ in done)
        bad = [w for op, _ in done for w in tally(results, op)["failed"]]
        if not ok:
            raise SkillError("; ".join(dict.fromkeys(bad)) or "nothing was reset")
        return f"Reset {', '.join(p for _, p in done)} on {_clips(ok)}" + (f"; some skipped ({'; '.join(dict.fromkeys(bad))})" if bad else "")


def info(ctx, scope=None):
    targets = _targets(ctx, "video", scope)[:6]
    r = ctx.pp("nimbusClipPropsRead", {"specJson": json.dumps({"targets": targets})})
    lines = []
    for c in r.get("clips", []):
        if c.get("error"):
            lines.append(f"{c.get('name', '?')}: {c['error']}")
            continue
        bits = [f"opacity {_fmt(c.get('opacity') or 0)}%", f"blend {c.get('blend')}", f"scale {_fmt(c.get('scale') or 0)}%",
                f"rotation {_fmt(c.get('rotation') or 0)} deg"]
        if c.get("crop"):
            bits.append("crop " + "/".join(_fmt(c["crop"].get(k) or 0) for k in ("left", "right", "top", "bottom")) + " (l/r/t/b %)")
        if c.get("flipH") or c.get("flipV"):
            bits.append("flipped " + ("H" if c.get("flipH") else "") + ("V" if c.get("flipV") else ""))
        if not c.get("enabled", True):
            bits.append("disabled")
        lines.append(f"{c.get('name')}: " + ", ".join(bits))
    return "\n".join(lines) or "no clips"


# ---------------------------------------------------------------- instant commands (no AI)

_PCT = r"(?: ?%| percent| per cent)?"
_OBJ = r"(?:it|this|the clip|this clip|the selected clip|selected clip|clip)"
_THIS = r"(?:(?:it|this|the clip|this clip|the selected clip|selected clip|clip) )?"


@command("clipprops_opacity",
         rf"(?:set )?(?:the )?opacity(?: of {_THIS})?(?: to| at)? (?P<value>{{num}}){_PCT}",
         rf"make {_THIS}(?P<value>{{num}}){_PCT} opaque",
         examples=["set opacity to 50", "opacity 80 percent", "make it 30% opaque"])
def _opacity(ctx, value):
    return opacity(ctx, value)


@command("clipprops_transparent",
         rf"make {_THIS}(?P<value>{{num}}){_PCT} transparent",
         examples=["make it 40% transparent", "make this clip 25 percent transparent"])
def _transparent(ctx, value):
    return opacity(ctx, 100 - pct(value, "transparency"))


@command("clipprops_rotate",
         rf"rotate {_THIS}(?:by )?(?P<deg>{{num}}) degrees?(?: (?P<dir>clockwise|counter ?clockwise|anti ?clockwise))?",
         rf"rotate {_THIS}(?P<side>left|right)",
         examples=["rotate it 90 degrees", "rotate this clip 15 degrees counterclockwise", "rotate right"])
def _rotate(ctx, deg=None, dir=None, side=None):
    if side:
        return set_rotation(ctx, by=90 if side == "right" else -90)
    d = num(deg)
    if d is None:
        raise SkillError("rotate by how many degrees?")
    return set_rotation(ctx, by=-d if dir and ("counter" in dir or "anti" in dir) else d)


@command("clipprops_rotation",
         rf"(?:set )?(?:the )?rotation(?: of {_THIS})?(?: to| at)? (?P<deg>-?{{num}})(?: degrees?)?",
         examples=["set rotation to 45", "rotation 0 degrees"])
def _rotation(ctx, deg):
    return set_rotation(ctx, degrees=deg)


@command("clipprops_flip",
         rf"(?:flip|mirror) {_THIS}(?P<axis>horizontal(?:ly)?|vertical(?:ly)?)",
         rf"(?:flip|mirror)(?: (?:it|this|this clip|the clip|clip))?",
         examples=["flip it horizontally", "flip this vertically", "mirror this clip"])
def _flip(ctx, axis="horizontal"):
    return flip(ctx, axis)


_SIDE = r"(?P<side>left|right|top|bottom)"
_VAL = rf"(?P<value>{{num}}){_PCT}"


@command("clipprops_crop",
         rf"crop {_THIS}(?:the )?{_SIDE}(?: edge)?(?: by)? {_VAL}",
         rf"crop {_THIS}{_VAL} (?:off |from |on )(?:the )?{_SIDE}(?: edge)?",
         examples=["crop left 10 percent", "crop the top by 5%", "crop 10 percent off the bottom"])
def _crop(ctx, side, value):
    return crop(ctx, {side: value})


@command("clipprops_crop_all",
         rf"crop {_THIS}{_VAL} (?:off |on )?(?:all )?(?:four )?(?:sides|edges)",
         examples=["crop 5 percent on all sides"])
def _crop_all(ctx, value):
    return crop(ctx, {k: value for k in ("left", "right", "top", "bottom")})


@command("clipprops_uncrop",
         rf"(?:reset|remove|clear|undo) {_THIS}(?:the )?crop",
         examples=["reset crop", "remove the crop"])
def _uncrop(ctx):
    return uncrop(ctx)


@command("clipprops_fit",
         rf"(?:scale|set|fit) {_THIS}to (?:the )?(?:frame|frame size|sequence size|sequence)",
         rf"fit {_THIS}(?:in|inside|to) (?:the )?(?:frame|screen)",
         r"scale to fit",
         examples=["scale to frame size", "set to frame size", "fit it to the frame"])
def _fit(ctx):
    return fit(ctx, "fit")


@command("clipprops_fill",
         rf"(?:fill|scale to fill) (?:the )?(?:frame|screen)?",
         rf"(?:scale|set|fit) {_THIS}to fill(?: the)?(?: frame| screen)?",
         rf"make {_THIS}fill (?:the )?(?:frame|screen)",
         examples=["fill the frame", "scale to fill", "make it fill the screen"])
def _fill(ctx):
    return fit(ctx, "fill")


@command("clipprops_disable",
         rf"(?:disable|hide|turn off)(?: {_OBJ})?",
         rf"turn {_THIS}off",
         examples=["disable this clip", "hide it", "turn off the clip"])
def _disable(ctx):
    return set_enabled(ctx, False)


@command("clipprops_enable",
         rf"(?:enable|show|unhide|turn on)(?: {_OBJ})?",
         rf"turn {_THIS}on",
         examples=["enable this clip", "turn it on"])
def _enable(ctx):
    return set_enabled(ctx, True)


@command("clipprops_rename",
         r"rename (?:it |this |the |this clip |the clip |the selected clip |clip )?(?:to|as) (?P<name>.+)",
         r"call (?:this|it|the clip|this clip) (?P<name>.+)",
         examples=["rename this clip to Interview A", "rename it to intro shot", "call this clip hero"])
def _rename(ctx, name):
    # The matcher lower-cases text; take the name from the original wording so capitals survive.
    m = re.search(re.escape(name) + r"\s*[.!?]*\s*$", ctx.text or "", re.I)
    return rename(ctx, ctx.text[m.start():m.end()].rstrip(" .!?") if m else name)


_COLORS = "|".join(sorted([c.lower() for c in LABEL_COLORS] + list(_LABEL_ALIASES), key=len, reverse=True))


@command("clipprops_label",
         rf"(?:label|colou?r) {_THIS}(?:as |with |in )?(?P<color>{_COLORS})(?: label)?",
         rf"set (?:the )?label(?: colou?r)? to (?P<color>{_COLORS})",
         examples=["label this clip blue", "color it green", "set label to mango"], priority=-1)
def _label(ctx, color):
    return label(ctx, color)


@command("clipprops_blend",
         r"(?:set )?(?:the )?blend(?:ing)?(?: mode)?(?: of (?:it|this|this clip))?(?: to)? (?P<mode>[a-z ()]+)",
         rf"(?:set |change |make )?{_THIS}(?:to )?(?P<mode>{'|'.join(m.lower().replace('(', r'\(').replace(')', r'\)') for m in BLEND_MODES if m != 'Normal')}) (?:mode|blend)",
         r"blend mode (?:back )?(?:to )?(?P<mode>normal)",
         examples=["set blend mode to multiply", "blend mode screen", "make it overlay mode"])
def _blend(ctx, mode):
    return set_blend(ctx, mode)


@command("clipprops_reset_motion",
         rf"reset {_THIS}(?:the |its )?(?:motion|transform|position and scale|position|scale|rotation|anchor point)",
         examples=["reset motion", "reset the transform", "reset the position"])
def _reset_motion(ctx):
    return reset(ctx, "motion")


@command("clipprops_reset_opacity",
         rf"reset {_THIS}(?:the |its )?(?:opacity|blend mode)",
         examples=["reset opacity"])
def _reset_opacity(ctx):
    return reset(ctx, "opacity")


@command("clipprops_reset_all",
         rf"reset {_THIS}(?:all )?(?:clip )?(?:properties|settings|everything)",
         examples=["reset all properties", "reset clip settings"])
def _reset_all(ctx):
    return reset(ctx, "all")


# ---------------------------------------------------------------- AI tools

@tool("clipprops_set",
      "Change properties of timeline clips in one verified step: opacity, blend mode, rotation, scale, flip, crop edges, "
      "enable/disable, rename, label colour. Reads every value back. Targets the selected clips (else the clip at the playhead).",
      {"opacity": "0-100 percent", "blend": "Premiere blend mode name, e.g. Multiply, Screen, Overlay, Normal",
       "rotation": "absolute degrees", "rotate_by": "degrees to add to the current rotation (negative = counterclockwise)",
       "scale": "uniform Motion scale in percent", "flip": "horizontal|vertical (adds the Flip effect)",
       "crop_left": "0-100 percent", "crop_right": "0-100", "crop_top": "0-100", "crop_bottom": "0-100",
       "enabled": "true/false: enable or disable the clip", "name": "new clip name (several clips get numbered)",
       "label": "label colour name (e.g. Blue, Rose, Mango, Green) or 0-15",
       "scope": "selected (default) | all (every video clip) | a track like v2 or a1"},
      keywords=["opacity", "transparency", "blend", "rotate", "flip", "mirror", "crop", "rename", "label", "colour", "disable", "enable", "scale"])
def clipprops_set(ctx, opacity=None, blend=None, rotation=None, rotate_by=None, scale=None, flip=None, crop_left=None,
                  crop_right=None, crop_top=None, crop_bottom=None, enabled=None, name=None, label=None, scope=None):
    ops: dict = {}
    done: list[tuple[str, str]] = []
    if opacity is not None:
        v = pct(opacity, "opacity")
        ops["opacity"] = v
        done.append(("opacity", f"opacity to {_fmt(v)}%"))
    if blend is not None:
        m = parse_blend(blend)
        ops["blend"] = m
        done.append(("blend", f"blend mode to {m}"))
    if rotation is not None:
        d = num(rotation)
        if d is None:
            raise SkillError("rotation: I need a number")
        ops["rotation"] = d
        done.append(("rotation", f"rotation to {_fmt(d)} degrees"))
    if rotate_by is not None:
        d = num(rotate_by)
        if d is None:
            raise SkillError("rotate_by: I need a number")
        ops["rotateBy"] = d
        done.append(("rotateBy", f"rotation by {_fmt(d)} degrees"))
    if scale is not None:
        s = num(scale)
        if s is None or s <= 0 or s > 10000:
            raise SkillError("scale must be a percent above 0")
        ops["scale"] = s
        done.append(("scale", f"scale to {_fmt(s)}%"))
    if flip:
        key = "flipV" if str(flip).lower().startswith("v") else "flipH"
        ops[key] = True
        done.append((key, "flip " + ("vertical" if key == "flipV" else "horizontal")))
    sides = {k: v for k, v in (("left", crop_left), ("right", crop_right), ("top", crop_top), ("bottom", crop_bottom)) if v is not None}
    if sides:
        clean = {k: pct(v, f"crop {k}") for k, v in sides.items()}
        if clean.get("left", 0) + clean.get("right", 0) >= 100 or clean.get("top", 0) + clean.get("bottom", 0) >= 100:
            raise SkillError("those crops would remove the whole picture")
        ops["crop"] = clean
        done.append(("crop", "crop " + ", ".join(f"{k} {_fmt(v)}%" for k, v in clean.items())))
    if enabled is not None:
        ops["enabled"] = str(enabled).lower() not in ("false", "0", "no", "off")
        done.append(("enabled", "clip " + ("on" if ops["enabled"] else "off")))
    if name is not None:
        if not str(name).strip():
            raise SkillError("name is empty")
        ops["name"] = str(name).strip()
        done.append(("name", f"name to {ops['name']}"))
    if label is not None:
        idx, cname = parse_label(label)
        ops["label"] = idx
        done.append(("label", f"label to {cname}"))
    if not ops:
        raise SkillError("nothing to change: give at least one property")
    kinds = "both" if set(ops) <= {"enabled", "label"} else "video"
    targets = _targets(ctx, kinds, scope)
    if "name" in ops and len(targets) > 1:
        base, vids = ops.pop("name"), [t for t in targets if t["kind"] == "video"]
        targets = vids or targets
        _guard(ctx, len(targets), "Clip properties")
        with ctx.group("Clip properties"):
            results = _apply(ctx, targets, lambda t: dict(ops, name=f"{base} {targets.index(t) + 1:02d}"))
            return report(results, done)
    return _run(ctx, "Clip properties", targets, ops, done)


@tool("clipprops_fit", "Scale clips to the sequence frame (the 'Set to Frame Size' job): fit inside, fill the frame, or stretch. "
      "Uses each clip's own source size, so mixed footage all lands right.",
      {"mode": "fit (default, letterbox) | fill (crop the overflow) | stretch", "scope": "selected (default) | all | v2 etc."},
      keywords=["frame size", "fit", "fill", "scale to frame", "set to frame size", "resize footage"])
def clipprops_fit(ctx, mode="fit", scope=None):
    return fit(ctx, mode, scope)


@tool("clipprops_reset", "Reset clip properties to defaults: motion (position, scale, rotation, anchor), opacity and blend, crop, or all.",
      {"what": "motion (default) | opacity | crop | all", "scope": "selected (default) | all | v2 etc."},
      keywords=["reset", "default", "clear transform", "remove crop"])
def clipprops_reset(ctx, what="motion", scope=None):
    return reset(ctx, what, scope)


@tool("clipprops_info", "Read the current opacity, blend mode, scale, rotation, crop, flip and enabled state of the selected clips.",
      {"scope": "selected (default) | all | v2 etc."}, keywords=["properties", "what is the opacity", "read clip"])
def clipprops_info(ctx, scope=None):
    return info(ctx, scope)
