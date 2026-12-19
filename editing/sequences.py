"""Sequences skill: list, inspect, rename, duplicate, switch, new-from-clip, nest, aspect-ratio copies, render previews.

Instant commands (no AI) cover the everyday phrases; the sequences_* tools give the AI the same abilities with
explicit arguments. ExtendScript lives in integrations/premiere/panel/src/host/nimbus/sequences.jsx.

Pure logic (name matching, ratio parsing, scale maths, render-range planning, report text) is at the top and is
unit-tested without Premiere.
"""
from __future__ import annotations

import difflib
import json
import os
import re
from dataclasses import dataclass

from .core import Context, NeedsApproval, SkillError, command, num, tool

# ================================================================ pure logic


@dataclass(frozen=True)
class Ratio:
    num: int
    den: int
    width: int
    height: int
    label: str

    @property
    def key(self) -> str:
        return f"{self.num}x{self.den}"


# Standard social/delivery sizes for the common ratios.
_SIZES = {(9, 16): (1080, 1920), (1, 1): (1080, 1080), (4, 5): (1080, 1350), (16, 9): (1920, 1080),
          (4, 3): (1440, 1080), (3, 4): (1080, 1440), (5, 4): (1350, 1080)}
_LABELS = {(9, 16): "vertical 9:16", (1, 1): "square 1:1", (4, 5): "portrait 4:5", (16, 9): "widescreen 16:9",
           (4, 3): "4:3", (3, 4): "3:4", (5, 4): "5:4"}
_ALIASES = {"vertical": (9, 16), "tiktok": (9, 16), "reel": (9, 16), "reels": (9, 16), "short": (9, 16), "shorts": (9, 16),
            "story": (9, 16), "stories": (9, 16), "instagram story": (9, 16), "youtube shorts": (9, 16),
            "square": (1, 1), "portrait": (4, 5), "instagram": (4, 5), "feed": (4, 5), "instagram feed": (4, 5),
            "horizontal": (16, 9), "landscape": (16, 9), "widescreen": (16, 9), "youtube": (16, 9)}

# The words a spoken ratio can be written with (used by the command regexes).
RATIO_RX = (r"(?:\d{1,2}(?::| by |x|/)\d{1,2}|vertical|portrait|square|horizontal|landscape|widescreen|tiktok|reels?|shorts?|"
            r"stor(?:y|ies)|instagram(?: (?:story|feed))?|youtube(?: shorts)?)")


def parse_ratio(text: str) -> Ratio:
    """'9:16', '9 by 16', 'vertical', 'tiktok', 'square', '4:5' -> Ratio with a standard delivery size."""
    t = re.sub(r"\s+", " ", str(text or "").strip().lower())
    if t in _ALIASES:
        n, d = _ALIASES[t]
    else:
        m = re.fullmatch(r"(\d{1,3})\s*(?::|by|x|/)\s*(\d{1,3})", t)
        if not m:
            raise SkillError(f"I do not know the aspect ratio {text!r}; try 9:16, 1:1, 4:5 or 16:9")
        n, d = int(m.group(1)), int(m.group(2))
        if n <= 0 or d <= 0:
            raise SkillError(f"{text!r} is not a valid aspect ratio")
    from math import gcd
    g = gcd(n, d)
    n, d = n // g, d // g
    if (n, d) in _SIZES:
        w, h = _SIZES[(n, d)]
    elif n >= d:           # landscape: 1080 tall
        h = 1080
        w = int(round(h * n / d / 2.0)) * 2
    else:                  # portrait: 1080 wide
        w = 1080
        h = int(round(w * d / n / 2.0)) * 2
    return Ratio(n, d, w, h, _LABELS.get((n, d), f"{n}:{d}"))


def aspect_label(width: int, height: int) -> str:
    """'1920x1080' -> '16:9' when it is (nearly) a known ratio, else the reduced fraction."""
    if not width or not height:
        return "?"
    r = width / height
    for (n, d) in _SIZES:
        if abs(r - n / d) < 0.012:
            return f"{n}:{d}"
    for n, d in ((21, 9), (2, 3), (3, 2), (2, 1), (1, 2)):
        if abs(r - n / d) < 0.012:
            return f"{n}:{d}"
    return f"{r:.2f}:1"


_NUMBER_WORDS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
                 "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12"}


def name_tokens(s: str) -> list[str]:
    """A sequence name as comparable words: lower case, number words as digits, '01' -> '1'."""
    words = re.findall(r"[a-z0-9]+", str(s).lower().replace("&", " and "))
    out = []
    for w in words:
        w = _NUMBER_WORDS.get(w, w)
        out.append(str(int(w)) if w.isdigit() else w)
    return out


def resolve_sequence(query: str, seqs: list[dict]) -> dict:
    """The one sequence a spoken or typed name means. Tiers: exact, starts with, all words present, substring,
    close spelling. A tie inside a tier is an error that lists the candidates; nothing is guessed."""
    q = name_tokens(query)
    if not q:
        raise SkillError("which sequence?")
    if not seqs:
        raise SkillError("this project has no sequences")
    rows = [(s, name_tokens(s["name"])) for s in seqs]
    qs = " ".join(q)
    tiers = [
        [s for s, t in rows if t == q],
        [s for s, t in rows if t[:len(q)] == q],
        [s for s, t in rows if all(w in t for w in q)],
        [s for s, t in rows if qs in " ".join(t)],
    ]
    for hits in tiers:
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            names = ", ".join(repr(h["name"]) for h in hits[:5])
            raise SkillError(f"more than one sequence matches {query!r}: {names}")
    scored = sorted(((difflib.SequenceMatcher(None, qs, " ".join(t)).ratio(), s) for s, t in rows), key=lambda x: -x[0])
    if scored and scored[0][0] >= 0.72 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
        return scored[0][1]
    names = ", ".join(repr(s["name"]) for s in seqs[:6])
    raise SkillError(f"no sequence called {query!r}; this project has {names}")


def unique_name(base: str, existing: list[str]) -> str:
    """base, or 'base 2', 'base 3'... so it does not clash (case-insensitive)."""
    taken = {e.lower() for e in existing}
    if base.lower() not in taken:
        return base
    i = 2
    while f"{base} {i}".lower() in taken:
        i += 1
    return f"{base} {i}"


def fill_scale(media_w: float, media_h: float, seq_w: float, seq_h: float, fit: str = "fill", par: float = 1.0) -> float:
    """Motion Scale (percent) that makes a picture cover ('fill') or sit inside ('fit') the frame."""
    ew = media_w * (par or 1.0)
    if ew <= 0 or media_h <= 0:
        raise ValueError("no picture size")
    a, b = seq_w / ew, seq_h / media_h
    return round((min(a, b) if fit == "fit" else max(a, b)) * 100.0, 2)


def plan_scales(clips: list[dict], seq_w: int, seq_h: int, fit: str = "fill") -> tuple[list[dict], list[str]]:
    """clips: [{track, index, name, width, height, par}] -> ([{track, index, scale}], names that could not be sized)."""
    entries, skipped = [], []
    for c in clips:
        try:
            s = fill_scale(c.get("width") or 0, c.get("height") or 0, seq_w, seq_h, fit, c.get("par") or 1.0)
        except ValueError:
            skipped.append(c.get("name") or f"V{c.get('track', 0) + 1} clip {c.get('index', 0) + 1}")
            continue
        entries.append({"track": c["track"], "index": c["index"], "scale": s})
    return entries, skipped


def plan_render(tl: dict, scope: str = "auto", start=None, end=None, selected: list[dict] | None = None):
    """Which time range to render previews for: (from, to, whole_sequence, description)."""
    total = float(tl.get("seconds") or 0)
    if total <= 0:
        raise SkillError("the sequence is empty, nothing to render")
    scope = (scope or "auto").lower()
    in_pt, out_pt = float(tl.get("inPoint") or 0), float(tl.get("outPoint") or 0)
    marked = out_pt > in_pt and (in_pt > 0.01 or out_pt < total - 0.05)
    if scope in ("all", "whole", "everything", "sequence", "timeline"):
        return 0.0, total, True, "the whole sequence"
    if scope in ("range", "custom"):
        if start is None or end is None:
            raise SkillError("give a start and an end time to render")
        a, b = max(0.0, float(start)), min(total, float(end))
        if b <= a:
            raise SkillError("the render range is empty")
        return a, b, False, f"{fmt_time(a)} to {fmt_time(b)}"
    if scope == "selection":
        if not selected:
            raise SkillError("select the clips to render first")
        a, b = min(c["start"] for c in selected), max(c["end"] for c in selected)
        return a, b, False, f"the selection ({fmt_time(a)} to {fmt_time(b)})"
    if scope in ("auto", "in_out", "inout", "work_area") and marked:
        return in_pt, out_pt, False, f"the in to out range ({fmt_time(in_pt)} to {fmt_time(out_pt)})"
    return 0.0, total, True, "the whole sequence"


def fmt_time(seconds: float) -> str:
    """12.5 -> '0:12', 754 -> '12:34', 3700 -> '1:01:40'."""
    s = int(round(max(0.0, float(seconds))))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_fps(fps: float) -> str:
    f = round(float(fps or 0), 3)
    return f"{f:g} fps" if f else "unknown fps"


_FIELD = {0: "progressive", 1: "upper field first", 2: "lower field first"}


def describe_sequence(info: dict) -> str:
    """The settings report: one readable paragraph from nimbusSequencesInfo."""
    w, h = info.get("width", 0), info.get("height", 0)
    parts = [f"{info.get('name', 'Sequence')}: {w}x{h} ({aspect_label(w, h)}), {fmt_fps(info.get('fps', 0))}"]
    par = info.get("pixelAspect", 1) or 1
    parts.append("square pixels" if abs(par - 1) < 0.001 else f"pixel aspect {par:g}")
    if info.get("fieldType") in _FIELD:
        parts.append(_FIELD[info["fieldType"]])
    if info.get("audioSampleRate"):
        parts.append(f"audio {info['audioSampleRate'] / 1000:g} kHz")
    text = ", ".join(parts) + "."
    text += (f" {info.get('videoTracks', 0)} video and {info.get('audioTracks', 0)} audio tracks,"
             f" {info.get('videoClips', 0)} video and {info.get('audioClips', 0)} audio clips,"
             f" {fmt_time(info.get('seconds', 0))} long")
    if info.get("markers"):
        text += f", {info['markers']} marker{'s' if info['markers'] != 1 else ''}"
    text += "."
    in_pt, out_pt = info.get("inPoint", 0) or 0, info.get("outPoint", 0) or 0
    if out_pt > in_pt and (in_pt > 0.01 or out_pt < info.get("seconds", 0) - 0.05):
        text += f" In {fmt_time(in_pt)}, out {fmt_time(out_pt)}."
    flags = []
    if "maxRenderQuality" in info:
        flags.append("max render quality " + ("on" if info["maxRenderQuality"] else "off"))
    if "maxBitDepth" in info:
        flags.append("max bit depth " + ("on" if info["maxBitDepth"] else "off"))
    if flags:
        text += " " + ", ".join(flags).capitalize() + "."
    return text


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ================================================================ helpers that talk to Premiere

def _cased(ctx: Context, slot: str | None) -> str | None:
    """Commands see lower-case text; recover the name as the user said it from ctx.text when possible."""
    if not slot:
        return None
    slot = slot.strip().strip("\"'“”").strip()
    found = None
    for m in re.finditer(re.escape(slot), ctx.text or "", re.I):
        found = m.group(0)
    return (found or slot).strip()


def _sequences(ctx: Context) -> list[dict]:
    r = ctx.pp("nimbusSequencesList", {})
    seqs = r.get("sequences", []) if isinstance(r, dict) else []
    if not seqs:
        raise SkillError("this project has no sequences")
    return seqs


def _pick(ctx: Context, query: str | None, seqs: list[dict] | None = None) -> dict:
    """The sequence named by query, or the active one."""
    seqs = seqs if seqs is not None else _sequences(ctx)
    if query:
        return resolve_sequence(query, seqs)
    act = [s for s in seqs if s.get("active")]
    if not act:
        raise SkillError("no sequence is open in the timeline")
    return act[0]


def _result(message: str, **data) -> dict:
    return {"ok": True, "message": message, **data}


# ================================================================ operations (return {"message", ...})

def op_list(ctx: Context) -> dict:
    seqs = _sequences(ctx)
    lines = [f"{s['name']}{' (open)' if s.get('active') else ''} {s['width']}x{s['height']} {fmt_time(s.get('seconds', 0))}" for s in seqs]
    names = "; ".join(lines)
    return _result(f"{_plural(len(seqs), 'sequence')}: {names}.", sequences=seqs)


def op_info(ctx: Context, sequence: str | None = None) -> dict:
    target = _pick(ctx, sequence)
    info = ctx.pp("nimbusSequencesInfo", {"sequenceID": target["id"]})
    return _result(describe_sequence(info), info=info)


def op_switch(ctx: Context, name: str | None = None, direction: str | None = None) -> dict:
    seqs = _sequences(ctx)
    if direction:
        d = direction.lower()
        if len(seqs) < 2:
            raise SkillError("there is only one sequence in this project")
        cur = next((i for i, s in enumerate(seqs) if s.get("active")), 0)
        target = seqs[(cur + (1 if d == "next" else -1)) % len(seqs)]
    else:
        target = resolve_sequence(name or "", seqs)
    if target.get("active"):
        return _result(f"{target['name']} is already open.", id=target["id"], name=target["name"])
    r = ctx.pp("nimbusSequencesOpen", {"sequenceID": target["id"]})
    ctx.stale()
    if not r.get("verified"):
        raise SkillError(f"Premiere did not open {target['name']}")
    return _result(f"Opened {r.get('name') or target['name']}.", id=r["id"], name=r.get("name"))


def op_rename(ctx: Context, name: str, sequence: str | None = None) -> dict:
    name = (name or "").strip()
    if not name:
        raise SkillError("what should the sequence be called?")
    seqs = _sequences(ctx)
    target = _pick(ctx, sequence, seqs)
    if target["name"] == name:
        return _result(f"It is already called {name}.", id=target["id"], name=name)
    clash = [s for s in seqs if s["name"].lower() == name.lower() and s["id"] != target["id"]]
    with ctx.group("Rename sequence"):
        r = ctx.change("nimbusSequencesRename", {"sequenceID": target["id"], "newName": name})
    if not r.get("verified"):
        raise SkillError(f"Premiere kept the name {r.get('newName')!r} instead of {name!r}")
    note = " Another sequence already has that name." if clash else ""
    return _result(f"Renamed {target['name']} to {r['newName']}.{note}", id=target["id"], old=target["name"], name=r["newName"])


def op_duplicate(ctx: Context, name: str | None = None, sequence: str | None = None, suffix: str = "copy",
                 open_it: bool = False) -> dict:
    seqs = _sequences(ctx)
    target = _pick(ctx, sequence, seqs)
    new_name = unique_name((name or "").strip() or f"{target['name']} {suffix}", [s["name"] for s in seqs])
    with ctx.group("Duplicate sequence"):
        r = ctx.change("nimbusSequencesDuplicate", {"sequenceID": target["id"], "newName": new_name,
                                                    "activate": bool(open_it)})
    if not r.get("verified"):
        raise SkillError("the copy was made but " + "; ".join(r.get("problems") or ["it could not be checked"]))
    return _result(f"Duplicated {target['name']} as {r['name']}" + (" and opened it." if open_it else ". You are still in the original."),
                   id=r["id"], name=r["name"], source=target["id"])


def op_new_from_clips(ctx: Context, name: str | None = None, source: str = "auto") -> dict:
    if source not in ("auto", "project", "timeline"):
        raise SkillError("source must be auto, project or timeline")
    if not name:
        try:
            sel = ctx.selected("video")
            name = os.path.splitext(sel[0]["name"])[0] if sel else None
        except SkillError:
            name = None   # no sequence open: the project panel selection decides
    name = name or "New Sequence"
    with ctx.group("New sequence from clips"):
        r = ctx.change("nimbusSequencesFromClips", {"name": name, "source": source})
    if not r.get("verified"):
        raise SkillError("the sequence was made but " + "; ".join(r.get("problems") or ["its name did not stick"]))
    return _result(f"Created {r['name']} ({r['width']}x{r['height']}, {fmt_fps(r.get('fps', 0))}) from "
                   f"{_plural(r['items'], 'clip')} in the {r['from']}.", id=r["id"], name=r["name"])


PRESETS = {"720p": (1280, 720), "1080p": (1920, 1080), "hd": (1920, 1080), "4k": (3840, 2160), "uhd": (3840, 2160),
           "vertical": (1080, 1920), "square": (1080, 1080)}


def op_new(ctx: Context, name: str | None = None, preset: str | None = None, width: int | None = None,
           height: int | None = None, fps: float | None = None) -> dict:
    if preset:
        p = PRESETS.get(preset.lower())
        if not p:
            raise SkillError(f"unknown preset {preset!r}; use one of {', '.join(PRESETS)}")
        width, height = width or p[0], height or p[1]
    if not (width and height and fps):
        try:    # default to the sequence you are in
            tl = ctx.timeline()
            width, height, fps = width or tl.get("width") or 1920, height or tl.get("height") or 1080, fps or tl.get("fps") or 30
        except SkillError:
            width, height, fps = width or 1920, height or 1080, fps or 30
    listed = ctx.pp("nimbusSequencesList", {})
    existing = [s["name"] for s in listed.get("sequences", [])] if isinstance(listed, dict) else []
    new_name = unique_name((name or "").strip() or "New Sequence", existing)
    with ctx.group("New sequence"):
        r = ctx.change("createSequence", {"name": new_name, "width": int(width), "height": int(height), "fps": float(fps)})
    if not r.get("verified"):
        raise SkillError("Premiere made the sequence but could not confirm its settings")
    return _result(f"Created empty sequence {r['name']} ({r['width']}x{r['height']}, {fmt_fps(r.get('fps', 0))}).",
                   id=r.get("sequenceID"), name=r["name"])


NEST_APPROVAL_OVER = 6


def op_nest(ctx: Context, name: str | None = None, replace: bool = True) -> dict:
    sel = ctx.selected("video") + ctx.selected("audio")
    if not sel:
        raise SkillError("select the clips to nest first")
    if replace and len(sel) > NEST_APPROVAL_OVER and not ctx.approved:
        raise NeedsApproval(f"Nest {len(sel)} selected clips into one sequence and replace them on the timeline.",
                            [f"{c['name']} (V{c['track'] + 1})" if c.get("trackType") == "video" else f"{c['name']} (A{c['track'] + 1})"
                             for c in sel[:12]])
    with ctx.group("Nest clips"):
        r = ctx.change("nimbusSequencesNest", {"name": name or "", "replace": bool(replace)}, undo_steps=len(sel) + 2)
    problems = "; ".join(r.get("problems") or [])
    if r.get("subClips") != len(sel):
        return _result(f"Made sub-sequence {r.get('subName')} but it holds {r.get('subClips')} clips, not the {len(sel)} selected, "
                       f"so I left the timeline alone.", verified=False, **{k: r.get(k) for k in ("subId", "subName")})
    if not replace:
        return _result(f"Made sub-sequence {r['subName']} from {_plural(len(sel), 'clip')}; the timeline is unchanged.",
                       verified=bool(r.get("verified")), subId=r["subId"], subName=r["subName"])
    if not r.get("replaced"):
        raise SkillError(f"made sub-sequence {r.get('subName')} but could not place it ({problems or 'unknown reason'}); undo to restore the clips")
    msg = f"Nested {_plural(len(sel), 'clip')} into {r['subName']} on V{r['placedTrack'] + 1} at {fmt_time(r['placedStart'])}."
    if abs((r.get("placedEnd") or 0) - (r.get("expectedEnd") or 0)) > 0.1:
        msg += f" The nest ends at {fmt_time(r['placedEnd'])} instead of {fmt_time(r['expectedEnd'])}; check the timeline."
    if problems:
        msg += " Warnings: " + problems + "."
    return _result(msg, verified=bool(r.get("verified")), subId=r["subId"], subName=r["subName"])


def _clip_sizes(ctx: Context) -> list[dict]:
    """Picture size of each video clip; ask ffmpeg for any the project metadata could not give."""
    clips = ctx.pp("nimbusSequencesClipSizes", {}, timeout=60)["clips"]
    for c in clips:
        if (c.get("width") or 0) > 0 and (c.get("height") or 0) > 0:
            continue
        path = c.get("mediaPath") or ""
        if not path or not os.path.isfile(path):
            continue
        try:
            import video
            p = video.probe(path)
        except Exception:  # noqa: BLE001 - ffmpeg missing or unreadable file: the clip is reported as skipped
            continue
        if p.get("has_video") and p.get("width"):
            c["width"], c["height"] = p["width"], p["height"]
    return clips


def op_aspect_copy(ctx: Context, ratio: str = "9:16", mode: str = "auto", fit: str = "fill", name: str | None = None,
                   motion: str = "default") -> dict:
    """A copy of the open sequence at another aspect ratio. mode auto: Premiere's Auto Reframe (tracks the subject),
    falling back to a centre crop; mode scale: copy the sequence, resize it, scale every clip to fill (or fit)."""
    r = parse_ratio(ratio)
    mode, fit = (mode or "auto").lower(), (fit or "fill").lower()
    if mode not in ("auto", "scale"):
        raise SkillError("mode must be auto or scale")
    if fit not in ("fill", "fit"):
        raise SkillError("fit must be fill or fit")
    if motion not in ("slower", "default", "faster"):
        raise SkillError("motion must be slower, default or faster")
    tl = ctx.timeline(fresh=True)
    sw, sh = int(tl.get("width") or 0), int(tl.get("height") or 0)
    if sw and sh and abs(sw / sh - r.num / r.den) < 0.01:
        raise SkillError(f"{tl['name']} is already {r.num}:{r.den} ({sw}x{sh})")
    if not any(t["clips"] for t in tl["tracks"]["video"]):
        raise SkillError("the sequence has no video clips to reframe")
    seqs = _sequences(ctx)
    new_name = unique_name((name or "").strip() or f"{tl['name']} - {r.key}", [s["name"] for s in seqs])
    note = ""
    with ctx.group(f"{r.num}:{r.den} copy"):
        if mode == "auto":
            try:
                ctx.progress("Auto Reframe is analysing the footage")
                a = ctx.change("autoReframeSequence", {"numerator": r.num, "denominator": r.den, "motionPreset": motion,
                                                       "sourceSequenceID": tl["id"], "newName": new_name,
                                                       "useNestedSequences": False}, timeout=1800)
                if a.get("verified"):
                    return _result(f"Made {a['sequenceName']} ({a['frameSizeHorizontal']}x{a['frameSizeVertical']}, {r.label}) with "
                                   f"Auto Reframe, which follows the subject. The original is untouched.",
                                   id=a["sequenceID"], name=a["sequenceName"], method="auto_reframe")
                note = "Auto Reframe could not be verified, so I used a centre crop instead. "
            except SkillError as e:
                note = f"Auto Reframe was not available ({e}), so I used a centre crop instead. "
        d = ctx.change("nimbusSequencesDuplicate", {"sequenceID": tl["id"], "newName": new_name, "activate": True,
                                                    "width": r.width, "height": r.height})
        if not d.get("verified"):
            raise SkillError("the copy was made but " + "; ".join(d.get("problems") or ["it could not be checked"]))
        entries, skipped = plan_scales(_clip_sizes(ctx), d["width"], d["height"], fit)
        done, failed = 0, []
        if entries:
            s = ctx.change("nimbusSequencesApplyScale", {"entriesJson": json.dumps(entries)}, undo_steps=len(entries), timeout=120)
            done, failed = s.get("done", 0), s.get("failed", [])
    how = "scaled to fill the frame (centre crop)" if fit == "fill" else "scaled to fit inside the frame (black bars)"
    msg = f"{note}Made {d['name']} ({d['width']}x{d['height']}, {r.label}): {_plural(done, 'clip')} {how}."
    if skipped:
        msg += f" Could not read the picture size of {_plural(len(skipped), 'clip')} ({', '.join(skipped[:3])}); check those by hand."
    if failed:
        msg += f" Premiere would not scale {_plural(len(failed), 'clip')}: {failed[0]}."
    return _result(msg, id=d["id"], name=d["name"], method="scale", scaled=done, skipped=skipped, failed=failed,
                   verified=not failed and not skipped)


def op_render(ctx: Context, scope: str = "auto", start: float | None = None, end: float | None = None) -> dict:
    tl = ctx.timeline(fresh=True)
    selected = ctx.selected("video") + ctx.selected("audio") if (scope or "").lower() == "selection" else None
    a, b, whole, label = plan_render(tl, scope, start, end, selected)
    ctx.progress(f"Rendering previews for {label}")
    r = ctx.pp("nimbusSequencesRender", {"inSeconds": a, "outSeconds": b, "whole": whole}, timeout=3600)
    ctx.stale()
    msg = f"Rendered previews for {label} ({fmt_time(b - a)}); Premiere reported no errors."
    if not r.get("restoredInOut", True):
        msg += " I could not put your in and out points back, so check them."
    return _result(msg, start=a, end=b, whole=whole)


# ================================================================ instant commands

R = RATIO_RX


@command("sequences_list",
         r"(?:list|show)(?: me)?(?: all)?(?: my| the)? sequences",
         r"what sequences (?:do i have|are there|are in (?:this|the) project)",
         r"how many sequences(?: do i have| are there)?",
         examples=["list my sequences", "what sequences do i have", "show all sequences"], priority=2)
def sequences_list_cmd(ctx):
    return op_list(ctx)["message"]


@command("sequences_info",
         r"(?:what(?:'s| is| are) )?(?:the )?(?:current |this |active )?sequence (?:settings|info|details|specs)",
         r"(?:show|give me)(?: the)? (?:current |this |active )?sequence (?:settings|info|details)",
         r"what(?:'s| is) (?:the |this )?sequence (?:resolution|size|frame ?rate|fps|format)",
         r"what (?:resolution|frame ?rate|fps|size) is (?:this|the|my) (?:sequence|timeline)(?: set to| in)?",
         examples=["sequence settings", "what are the sequence settings", "what resolution is this sequence",
                   "what is the sequence frame rate"], priority=2)
def sequences_info_cmd(ctx):
    return op_info(ctx)["message"]


@command("sequences_step",
         r"(?:(?:go|switch|jump|move) to |open |show )?(?:the )?(?P<direction>next|previous|prev|last) sequence",
         r"(?:go )?back to the (?P<direction>previous) sequence",
         examples=["next sequence", "switch to the previous sequence", "go back to the previous sequence"], priority=3)
def sequences_step_cmd(ctx, direction):
    return op_switch(ctx, direction="next" if direction == "next" else "previous")["message"]


_NOT_NAME = r"(?!(?:settings|info|details|specs|list|next|previous|prev|last)\b)"


@command("sequences_switch",
         rf"(?:switch|go|jump|change|cut) to (?:the )?sequence {_NOT_NAME}(?P<name>.+)",
         rf"(?:switch|go|jump|change) to (?:the )?{_NOT_NAME}(?P<name>.+?) sequence",
         rf"(?:open|show|activate) (?:the )?sequence {_NOT_NAME}(?P<name>.+)",
         rf"(?:open|activate) (?:the )?{_NOT_NAME}(?P<name>.+?) sequence",
         examples=["switch to sequence interview", "go to the main edit sequence", "open sequence final cut", "open the b roll sequence"])
def sequences_switch_cmd(ctx, name):
    return op_switch(ctx, name=name)["message"]


@command("sequences_rename",
         r"rename (?:the )?sequence (?!to\b)(?!(?:this|current|active)\b)(?P<old>.+?) (?:to|as) (?P<name>.+)",
         r"rename (?:this |the |current |active |my )?(?:sequence|timeline)(?: to| as)? (?P<name>.+)",
         r"(?:call|name) (?:this|the current|the active) (?:sequence|timeline) (?P<name>.+)",
         examples=["rename this sequence to final cut", "rename sequence interview to interview v2",
                   "call this sequence main edit", "rename the timeline to rough cut"], priority=1)  # beats "call this clip X"
def sequences_rename_cmd(ctx, name, old=None):
    return op_rename(ctx, _cased(ctx, name), sequence=old)["message"]


@command("sequences_duplicate",
         r"(?:duplicate|copy|clone) (?:this |the |current |active |my )?(?:sequence|timeline)(?: (?:as|called|named|to) (?P<name>.+))?",
         r"(?:make|create) (?:a )?(?:copy|duplicate) of (?:this|the current|the active)(?: sequence| timeline)?(?: (?:as|called|named) (?P<name>.+))?",
         examples=["duplicate this sequence", "duplicate the sequence as rough cut v2", "make a copy of this sequence",
                   "clone the timeline"])
def sequences_duplicate_cmd(ctx, name=None):
    return op_duplicate(ctx, name=_cased(ctx, name))["message"]


@command("sequences_backup",
         r"back ?up (?:this|the current|the active|my) (?:sequence|timeline)",
         r"(?:make|save|create) (?:a )?(?:backup|backup copy|snapshot) of (?:this|the current|the active|the|my)(?: sequence| timeline)?",
         examples=["back up this sequence", "make a backup of this sequence", "save a snapshot of the timeline"])
def sequences_backup_cmd(ctx):
    return op_duplicate(ctx, suffix="backup")["message"]


@command("sequences_new_from_clip",
         r"(?:(?:make|create|start|build) (?:me )?(?:a )?)?(?:new )?sequence from (?:this|that|these|those|the|my|selected)(?: selected)?"
         r"(?: clips?| selection| footage| shots?| media| files?)?(?: (?:called|named|as) (?P<name>.+))?",
         examples=["new sequence from this clip", "make a sequence from the selected clips", "create a sequence from the selection called rough cut",
                   "sequence from this footage"])
def sequences_new_from_clip_cmd(ctx, name=None):
    return op_new_from_clips(ctx, name=_cased(ctx, name))["message"]


@command("sequences_new",
         r"(?:make|create|start|add) (?:me )?(?:a )?(?:new )?(?:blank |empty )?(?:(?P<preset>1080p|720p|4k|vertical|square) )?sequence (?:called|named) (?P<name>.+)",
         examples=["create a new sequence called interview", "make a 4k sequence called master", "start a vertical sequence named reel"])
def sequences_new_cmd(ctx, name, preset=None):
    return op_new(ctx, name=_cased(ctx, name), preset=preset)["message"]


@command("sequences_nest",
         r"nest (?:this|these|them|it|the selection|(?:the )?selected(?: clips?)?|(?:these |those |the )?clips)(?: (?:as|called|named|into) (?P<name>.+))?",
         r"(?:make|create) (?:a )?(?:nest|nested sequence)(?: from (?:this|these|the selection|(?:the )?selected clips?))?(?: (?:called|named|as) (?P<name>.+))?",
         examples=["nest this", "nest the selected clips", "nest the selection as intro", "make a nested sequence from the selection"])
def sequences_nest_cmd(ctx, name=None):
    return op_nest(ctx, name=_cased(ctx, name))["message"]


@command("sequences_aspect",
         rf"(?:make|create|give me|build)(?: me)? (?:a |an |the )?(?P<ratio>{R}) (?:version|copy|sequence|cut|edit|duplicate)"
         r"(?: of (?:this|the|it|my)(?: sequence| timeline| edit)?)?",
         rf"reframe (?:this |the )?(?:sequence |timeline |edit )?(?:for|to|as|into) (?:a |an )?(?P<ratio>{R})(?: version| format| video)?",
         examples=["make a vertical copy", "make a 9:16 version of this sequence", "make a square version", "make a 4:5 copy",
                   "reframe this sequence for tiktok"])
def sequences_aspect_cmd(ctx, ratio):
    return op_aspect_copy(ctx, ratio=ratio)["message"]


@command("sequences_render",
         r"(?:render|build)(?: all)?(?: the)? (?:previews?|preview files|timeline previews?)",
         r"pre-?render(?: the)? (?:timeline|sequence)",
         examples=["render previews", "render the preview files", "prerender the timeline"])  # "work area / in to out" belong to marks_render
def sequences_render_cmd(ctx):
    return op_render(ctx)["message"]


@command("sequences_render_all",
         r"render(?: the)? (?:whole|entire|full|all of the) (?:timeline|sequence)(?: previews?)?",
         r"render (?:everything|all previews)",
         examples=["render the whole timeline", "render everything"])
def sequences_render_all_cmd(ctx):
    return op_render(ctx, scope="all")["message"]


# ================================================================ AI tools

@tool("sequences_list", "List every sequence in the project (name, size, length, which one is open).", {},
      keywords=["sequences", "timelines", "project", "which"])
def sequences_list_tool(ctx):
    return op_list(ctx)


@tool("sequences_info", "Settings report for a sequence: resolution, aspect ratio, frame rate, audio rate, tracks, clip counts, length, in/out, render quality.",
      {"sequence": "optional name of the sequence; default the open one"}, keywords=["settings", "resolution", "frame rate", "fps", "specs"])
def sequences_info_tool(ctx, sequence=None):
    return op_info(ctx, sequence)


@tool("sequences_switch", "Open a sequence in the timeline by name (fuzzy: 'main edit', 'interview 2'), or step to the next or previous one.",
      {"name": "sequence name or part of it", "direction": "next|previous instead of a name"}, keywords=["open", "go to", "activate", "change sequence"])
def sequences_switch_tool(ctx, name=None, direction=None):
    if not name and direction not in ("next", "previous"):
        raise SkillError("give a sequence name, or direction next or previous")
    return op_switch(ctx, name, direction)


@tool("sequences_rename", "Rename a sequence (the open one unless 'sequence' names another).",
      {"name": "the new name", "sequence": "optional: current name of the sequence to rename"}, keywords=["rename", "call", "title"])
def sequences_rename_tool(ctx, name, sequence=None):
    return op_rename(ctx, name, sequence)


@tool("sequences_duplicate", "Copy a sequence (backup before big changes). The copy gets a unique name; the original stays open unless open=true.",
      {"name": "optional name of the copy", "sequence": "optional: sequence to copy, default the open one", "open": "true to open the copy"},
      keywords=["duplicate", "backup", "clone", "version", "snapshot"])
def sequences_duplicate_tool(ctx, name=None, sequence=None, open=False):  # noqa: A002 - tool argument name
    return op_duplicate(ctx, name, sequence, "copy", bool(open))


@tool("sequences_new_from_clips", "Create a new sequence matching the selected clip(s): uses the Project panel selection, else the selected timeline clips.",
      {"name": "optional sequence name", "source": "auto|project|timeline"}, keywords=["new sequence", "create sequence", "from clip", "match settings"])
def sequences_new_from_clips_tool(ctx, name=None, source="auto"):
    return op_new_from_clips(ctx, name, source)


@tool("sequences_new", "Create an empty sequence from a preset or explicit size (needs at least one video or audio clip imported in the project).",
      {"name": "sequence name", "preset": "720p|1080p|4k|vertical|square", "width": "pixels", "height": "pixels", "fps": "frames per second; default the open sequence's"},
      keywords=["new sequence", "blank", "empty", "create", "preset"])
def sequences_new_tool(ctx, name=None, preset=None, width=None, height=None, fps=None):
    return op_new(ctx, name, preset, int(width) if width else None, int(height) if height else None, num(fps))


@tool("sequences_nest", "Nest the selected clips into a sub-sequence and put the nest back where they were (replace=false keeps the clips and only makes the sub-sequence).",
      {"name": "optional name for the nested sequence", "replace": "true (default) or false"}, keywords=["nest", "nested", "compound", "group clips", "subsequence"])
def sequences_nest_tool(ctx, name=None, replace=True):
    return op_nest(ctx, name, replace is not False and str(replace).lower() != "false")


@tool("sequences_aspect_copy", "Make a copy of the open sequence at another aspect ratio (9:16 vertical, 1:1 square, 4:5, 16:9). Uses Premiere Auto Reframe to follow the subject, or a centre crop. The original is never changed.",
      {"ratio": "9:16|1:1|4:5|16:9|vertical|square|tiktok|reels|...", "mode": "auto (default, Auto Reframe then fallback) | scale (centre crop)",
       "fit": "fill (default, crop to cover) | fit (black bars)", "name": "optional name of the copy", "motion": "slower|default|faster (Auto Reframe tracking)"},
      keywords=["vertical", "square", "reframe", "tiktok", "reels", "shorts", "9:16", "aspect ratio", "social"])
def sequences_aspect_copy_tool(ctx, ratio="9:16", mode="auto", fit="fill", name=None, motion="default"):
    return op_aspect_copy(ctx, ratio, mode, fit, name, motion)


@tool("sequences_render_previews", "Render preview files (the red/yellow bar) for the whole sequence, the in-to-out range, the selection or a time range, so playback is smooth. In and out points are restored afterwards.",
      {"scope": "auto (in/out if set, else all) | all | selection | range", "start": "seconds, for range", "end": "seconds, for range"},
      keywords=["render", "preview", "work area", "prerender", "smooth playback", "red bar"])
def sequences_render_previews_tool(ctx, scope="auto", start=None, end=None):
    return op_render(ctx, scope, num(start), num(end))
