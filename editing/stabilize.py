"""Stabilization: Warp Stabilizer on the target clips, settings, analysis progress, removal, and clips that cannot take it.

Premiere has no "analysis finished" API. The effect's name changes while it analyses, so we poll that and only say
"finished" when we saw it running and then stop. Otherwise we say it started and could not be tracked.
ExtendScript lives in integrations/premiere/panel/src/host/nimbus/stabilize.jsx.
"""
from __future__ import annotations

import re
import time

from .core import NeedsApproval, SkillError, command, num, tool

BULK = 5            # more clips than this needs a yes: each analysis takes minutes of CPU
BULK_REMOVE = 3     # removing throws analysis away, so ask sooner
MIN_SECONDS = 0.5   # shorter clips give the analyser nothing to work with
STEP = 15           # "smoother" / "less smooth" moves smoothness by this many points

# Drop-down values as Premiere lists them (1-based) and the words we say for them.
RESULT = {"smooth": 1, "none": 2}
METHOD = {"position": 1, "psr": 2, "perspective": 3, "subspace": 4}
FRAMING = {"only": 1, "crop": 2, "autoscale": 3, "synthesize": 4}
RESULT_NAME = {1: "Smooth Motion", 2: "No Motion"}
METHOD_NAME = {1: "Position", 2: "Position, Scale, Rotation", 3: "Perspective", 4: "Subspace Warp"}
FRAMING_NAME = {1: "Stabilize Only", 2: "Stabilize, Crop", 3: "Stabilize, Crop, Auto-scale", 4: "Synthesize Edges"}

_IMAGE = re.compile(r"\.(png|jpe?g|gif|bmp|tiff?|psd|ai|svg|webp)$", re.I)


def _sleep(s: float) -> None:    # tests replace this
    time.sleep(s)


# ================================================================ pure logic (tested without Premiere)

def clamp_smoothness(v, default: int = 50) -> int:
    n = num(v, None)
    if n is None:
        return default
    return int(max(0, min(100, round(n))))


def parse_method(s) -> int | None:
    t = str(s or "").lower().replace("-", " ")
    if not t.strip() or t.strip() in ("default", "none", "auto"):
        return None
    if "subspace" in t or "warp" in t:
        return METHOD["subspace"]
    if "perspective" in t:
        return METHOD["perspective"]
    if "rotation" in t or "scale" in t or "psr" in t:
        return METHOD["psr"]
    if "position" in t:
        return METHOD["position"]
    raise SkillError(f"unknown stabilization method {s!r}: use subspace warp, perspective, position scale rotation or position")


def parse_framing(s) -> int | None:
    t = str(s or "").lower().replace("-", " ")
    if not t.strip() or t.strip() in ("default", "auto"):
        return None
    if "synth" in t or "edge" in t or "no crop" in t or "without crop" in t:
        return FRAMING["synthesize"]
    if "auto" in t or "scale" in t:
        return FRAMING["autoscale"]
    if "only" in t:
        return FRAMING["only"]
    if "crop" in t:
        return FRAMING["crop"]
    raise SkillError(f"unknown framing {s!r}: use crop, auto-scale, synthesize edges or stabilize only")


def parse_result(s) -> int | None:
    t = str(s or "").lower()
    if not t.strip() or t.strip() in ("default", "auto"):
        return None
    if "no motion" in t or "tripod" in t or "locked" in t or t.strip() in ("none", "static"):
        return RESULT["none"]
    if "smooth" in t:
        return RESULT["smooth"]
    raise SkillError(f"unknown result {s!r}: use smooth motion or no motion")


def blocker(clip: dict, track_locked: bool = False) -> str | None:
    """Why this clip cannot be stabilized, or None. Nested sequences are only certain inside Premiere (the jsx checks)."""
    if track_locked:
        return "its track is locked"
    path = str(clip.get("mediaPath") or "")
    if not path:
        return "it has no media file (nested sequence, adjustment layer or graphic)"
    if _IMAGE.search(path):
        return "it is a still image"
    sp = float(clip.get("speed") or 1.0)
    if abs(sp - 1.0) > 0.001:
        return f"its speed is changed ({sp * 100:g}%): nest it, then stabilize the nest"
    if clip.get("enabled") is False:
        return "the clip is disabled"
    if float(clip.get("end", 0)) - float(clip.get("start", 0)) < MIN_SECONDS:
        return "it is too short to analyze"
    return None


def split_targets(timeline: dict, clips: list[dict], check: bool = True) -> tuple[list[dict], list[tuple[dict, str]]]:
    """(clips that can be stabilized, [(clip, reason)] that cannot). check=False only drops locked tracks."""
    locked = {t["index"] for t in timeline["tracks"]["video"] if t.get("locked")}
    ok, skipped = [], []
    for c in clips:
        why = blocker(c, c["track"] in locked) if check else ("its track is locked" if c["track"] in locked else None)
        (skipped.append((c, why)) if why else ok.append(c))
    return ok, skipped


def adjust(current, direction: int, step: int = STEP) -> int:
    base = 50 if current is None or current < 0 else current
    return int(max(0, min(100, base + direction * step)))


def _label(c: dict) -> str:
    return f"'{c.get('name') or 'clip'}'"


def skip_text(skipped: list[tuple[dict, str]], limit: int = 3) -> str:
    if not skipped:
        return ""
    parts = [f"{_label(c)} ({why})" for c, why in skipped[:limit]]
    more = f" and {len(skipped) - limit} more" if len(skipped) > limit else ""
    return f"Skipped {len(skipped)}: " + "; ".join(parts) + more + "."


def settings_text(smoothness, result, method, framing) -> str:
    bits = []
    if smoothness is not None:
        bits.append(f"smoothness {smoothness}%")
    if result:
        bits.append(RESULT_NAME[result])
    if method:
        bits.append(METHOD_NAME[method])
    if framing:
        bits.append(FRAMING_NAME[framing])
    return ", ".join(bits)


def plural(n: int, word: str = "clip") -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _refs(clips: list[dict]) -> list[dict]:
    return [{"track": c["track"], "index": c["index"]} for c in clips]


# ================================================================ choosing clips

def _all_video(ctx) -> list[dict]:
    tl = ctx.timeline()
    return [dict(c, track=t["index"], trackType="video") for t in tl["tracks"]["video"] for c in t["clips"]]


def _pick(ctx, scope: str) -> list[dict]:
    if str(scope or "").lower() in ("all", "everything", "sequence"):
        clips = _all_video(ctx)
        if not clips:
            raise SkillError("there are no video clips in this sequence")
        return clips
    return ctx.targets("video")


# ================================================================ polling the analysis

def wait_for_analysis(ctx, clips: list[dict], wait: float, poll: float = 1.0) -> dict:
    """Poll until no clip is analysing or `wait` seconds pass. Returns {"finished": n, "running": n, "untracked": n}.
    finished: we saw it analysing and then stop. untracked: never saw it analysing, so we cannot say."""
    refs = _refs(clips)
    seen: set[tuple] = set()
    deadline = time.monotonic() + max(0.0, wait)
    polls = 0
    last = {}
    while True:
        try:
            rows = ctx.pp("nimbusStabilizeStatus", {"clipsJson": _dumps(refs)}, timeout=20)["clips"]
        except SkillError:
            break                               # stopped by the user
        polls += 1
        running = 0
        for r in rows:
            key = (r["track"], r["index"])
            st = r.get("state") or {}
            if r.get("hasEffect") and st.get("analysis") == "running":
                seen.add(key)
                running += 1
        last = {(r["track"], r["index"]): r for r in rows}
        total = len(rows)
        if running == 0 and (polls >= 2 or len(seen) == total):
            break
        ctx.progress(f"Analyzing {running} of {total} clips" if running else "Waiting for analysis to start")
        if time.monotonic() >= deadline:
            break
        _sleep(poll)
    running = sum(1 for k, r in last.items() if (r.get("state") or {}).get("analysis") == "running")
    finished = sum(1 for k in seen if (last.get(k, {}).get("state") or {}).get("analysis") != "running")
    return {"finished": finished, "running": running, "untracked": max(0, len(last) - finished - running)}


def _dumps(v) -> str:
    import json
    return json.dumps(v)


def _analysis_text(w: dict | None) -> str:
    if not w:
        return "Analysis runs in the background in Premiere."
    bits = []
    if w["finished"]:
        bits.append(f"analysis finished on {plural(w['finished'])}")
    if w["running"]:
        bits.append(f"{plural(w['running'])} still analyzing in Premiere (it finishes in the background)")
    if w["untracked"]:
        bits.append(f"analysis started on {plural(w['untracked'])} but Premiere does not report its progress")
    return ("; ".join(bits)[:1].upper() + "; ".join(bits)[1:] + ".") if bits else ""


# ================================================================ the operations

def _apply(ctx, clips, smoothness=None, result=None, method=None, framing=None, only_existing=False,
           wait: float = 0, label: str = "Stabilize") -> str:
    tl = ctx.timeline()
    ok, skipped = split_targets(tl, clips, check=not only_existing)
    if not ok:
        raise SkillError("Nothing to stabilize. " + skip_text(skipped))
    if len(ok) > BULK and not ctx.approved and not only_existing:
        raise NeedsApproval(f"Stabilize {len(ok)} clips? Each analysis takes a while and uses a lot of CPU.",
                            [f"{_label(c)} on V{c['track'] + 1}" for c in ok[:12]])
    n_set = sum(v is not None for v in (smoothness, result, method, framing))
    with ctx.group(label):
        r = ctx.change("nimbusStabilizeApply",
                       {"clipsJson": _dumps(_refs(ok)), "smoothness": smoothness, "result": result, "method": method,
                        "framing": framing, "onlyExisting": bool(only_existing)},
                       undo_steps=max(1, len(ok) * (1 + n_set)), timeout=60)
    rows = r["clips"]
    good = [x for x in rows if x.get("applied")]
    bad = [(x, x.get("error") or "unknown error") for x in rows if not x.get("applied")]
    if not good:
        raise SkillError("Could not stabilize: " + "; ".join(f"{_label(x)} ({why})" for x, why in bad[:3]))
    unverified = [x for x in good if not x.get("verified")]
    parts = []
    verb = "Updated stabilization on" if only_existing else "Added Warp Stabilizer to"
    st = settings_text(smoothness, result, method, framing)
    parts.append(f"{verb} {plural(len(good))}" + (f" ({st})" if st and not unverified else "") + ".")
    if unverified:
        probs = sorted({p for x in unverified for p in x.get("problems", [])})
        parts.append(f"Could not confirm every setting on {plural(len(unverified))}: {'; '.join(probs[:3])}.")
    waited = None
    if wait and wait > 0 and not only_existing:
        waited = wait_for_analysis(ctx, [c for c in ok if any(x["track"] == c["track"] and x["index"] == c["index"] for x in good)], wait)
        parts.append(_analysis_text(waited))
    elif not only_existing:
        parts.append(_analysis_text(None))
    parts.extend([skip_text(skipped + [(dict(x), why) for x, why in bad])] if (skipped or bad) else [])
    return " ".join(p for p in parts if p)


def _remove(ctx, clips) -> str:
    if len(clips) > BULK_REMOVE and not ctx.approved:
        raise NeedsApproval(f"Remove stabilization from up to {len(clips)} clips? The analysis is lost and takes time to redo.",
                            [f"{_label(c)} on V{c['track'] + 1}" for c in clips[:12]])
    st = ctx.pp("nimbusStabilizeStatus", {"clipsJson": _dumps(_refs(clips))}, timeout=20)["clips"]
    have = [c for c, s in zip(clips, st) if s.get("hasEffect")]
    if not have:
        raise SkillError("None of those clips has Warp Stabilizer on it")
    with ctx.group("Remove stabilization"):
        r = ctx.change("nimbusStabilizeRemove", {"clipsJson": _dumps(_refs(have))}, undo_steps=len(have))
    rows = r["clips"]
    gone = [x for x in rows if x.get("removed")]
    stuck = [x for x in rows if x.get("hadEffect") and not x.get("removed")]
    if not gone:
        raise SkillError("Could not remove stabilization: " + (stuck[0].get("error") if stuck else "Premiere refused"))
    msg = f"Removed stabilization from {plural(len(gone))}."
    if stuck:
        msg += f" {plural(len(stuck))} still has it: {stuck[0].get('error') or 'Premiere refused'}."
    return msg


def _status(ctx, clips) -> str:
    tl = ctx.timeline()
    ok, skipped = split_targets(tl, clips)
    rows = ctx.pp("nimbusStabilizeStatus", {"clipsJson": _dumps(_refs(clips))}, timeout=20)["clips"]
    on = [r for r in rows if r.get("hasEffect")]
    running = [r for r in on if (r.get("state") or {}).get("analysis") == "running"]
    parts = [f"{plural(len(on))} of {len(clips)} stabilized."]
    if on:
        s = on[0].get("state") or {}
        if s.get("smoothness") is not None and s["smoothness"] >= 0:
            parts.append(f"Smoothness {s['smoothness']:g}%" + (f", {METHOD_NAME.get(int(s['method']))}" if s.get("method") in METHOD_NAME else "") + ".")
    if running:
        parts.append(f"{plural(len(running))} still analyzing.")
    elif on:
        parts.append("None analyzing right now.")
    cannot = [(c, why) for c, why in skipped if not any(r.get("hasEffect") and r["track"] == c["track"] and r["index"] == c["index"] for r in rows)]
    if cannot:
        parts.append("Cannot be stabilized: " + "; ".join(f"{_label(c)} ({why})" for c, why in cannot[:4]) + ".")
    return " ".join(parts)


# ================================================================ instant commands

_THIS = r"(?: (?:this|it|that|this clip|the clip|that clip|selected clips?|the selected clips?))?"
_PCT = r"(?: (?:at|with|to) (?P<pct>{num})(?: ?%| percent)?(?: smoothness)?)?"


@command("stabilize_run",
         r"(?:warp )?stabili[sz]e" + _THIS + _PCT,
         r"add (?:the )?warp stabili[sz]er" + _THIS + _PCT,
         r"steady (?:this|it|this clip|the clip) up" ,
         examples=["stabilize this", "stabilize this clip at 40%", "warp stabilize it", "add warp stabilizer"])
def stabilize_run(ctx, pct=None):
    return _apply(ctx, ctx.targets("video"), smoothness=clamp_smoothness(pct) if pct else 50, wait=45)


@command("stabilize_all",
         r"stabili[sz]e (?:all|every|all of the|everything)(?: (?:the )?clips)?(?: in (?:the|this) (?:timeline|sequence))?",
         examples=["stabilize all clips", "stabilize everything in the timeline"])
def stabilize_all(ctx):
    return _apply(ctx, _pick(ctx, "all"), smoothness=50, wait=0)


@command("stabilize_nocrop",
         r"stabili[sz]e" + _THIS + r" (?:without|with no) crop(?:ping)?",
         r"stabili[sz]e" + _THIS + r" (?:with|using) synthesi[sz]ed edges",
         examples=["stabilize this without cropping", "stabilize it with synthesized edges"])
def stabilize_nocrop(ctx):
    return _apply(ctx, ctx.targets("video"), smoothness=50, framing=FRAMING["synthesize"], wait=45)


@command("stabilize_tripod",
         r"stabili[sz]e" + _THIS + r" (?:like|as) (?:a )?tripod",
         r"lock (?:this|it|this clip) (?:off )?(?:like|as) (?:a )?tripod",
         examples=["stabilize this like a tripod", "stabilize it like a tripod"])
def stabilize_tripod(ctx):
    return _apply(ctx, ctx.targets("video"), smoothness=50, result=RESULT["none"], wait=45)


@command("stabilize_smoother",
         r"make (?:the )?stabili[sz](?:ation|er) (?P<dir>smoother|stronger|less smooth|weaker|gentler|softer)",
         r"(?P<dir>smoother|less smooth|stronger|weaker) stabili[sz]ation",
         examples=["make the stabilization smoother", "make stabilization less smooth", "smoother stabilization"])
def stabilize_smoother(ctx, dir="smoother"):
    clips = ctx.targets("video")
    rows = ctx.pp("nimbusStabilizeStatus", {"clipsJson": _dumps(_refs(clips))}, timeout=20)["clips"]
    cur = next(((r.get("state") or {}).get("smoothness") for r in rows if r.get("hasEffect")), None)
    if not any(r.get("hasEffect") for r in rows):
        raise SkillError("that clip is not stabilized yet: say 'stabilize this' first")
    up = dir in ("smoother", "stronger")
    new = adjust(cur, 1 if up else -1)
    msg = _apply(ctx, clips, smoothness=new, only_existing=True, label="Stabilization smoothness")
    return msg + " Re-analysis is not needed for smoothness."


@command("stabilize_set_smoothness",
         r"(?:set )?stabili[sz](?:ation|er) smoothness (?:to |at )?(?P<pct>{num})(?: ?%| percent)?",
         r"set (?:the )?smoothness (?:to |at )?(?P<pct>{num})(?: ?%| percent)?",
         examples=["set stabilization smoothness to 30", "stabilizer smoothness 80%"])
def stabilize_set_smoothness(ctx, pct):
    return _apply(ctx, ctx.targets("video"), smoothness=clamp_smoothness(pct), only_existing=True, label="Stabilization smoothness")


@command("stabilize_off",
         r"(?:remove|delete|take off|clear|turn off) (?:the )?(?:warp )?stabili[sz](?:ation|er)(?: (?:from|on))?" + _THIS,
         r"unstabili[sz]e" + _THIS,
         examples=["remove stabilization", "remove the warp stabilizer from this clip", "unstabilize this", "turn off stabilization"])
def stabilize_off(ctx):
    return _remove(ctx, ctx.targets("video"))


@command("stabilize_check",
         r"(?:is )?(?:the )?stabili[sz](?:ation|er) (?:done|finished|ready|status)",
         r"(?:how is|check) (?:the )?stabili[sz](?:ation|er)(?: going)?",
         examples=["is the stabilization done", "stabilizer status", "check stabilization"])
def stabilize_check(ctx):
    return _status(ctx, ctx.targets("video"))


# ================================================================ tools for the AI

_COMMON = {
    "scope": "selected (default: selected clips, else the clip under the playhead) | all (every video clip)",
}


@tool("stabilize_apply",
      "Add Warp Stabilizer to clips and optionally wait for the analysis. Reports clips that cannot be stabilized "
      "(nested sequences, speed changes, stills, locked tracks).",
      {**_COMMON, "smoothness": "0-100, default 50 (higher = smoother, more crop)",
       "result": "smooth motion | no motion (tripod look)",
       "method": "subspace warp | perspective | position scale rotation | position (default: leave Premiere's)",
       "framing": "stabilize only | crop | auto-scale | synthesize edges (default: leave Premiere's)",
       "wait": "seconds to wait for analysis, 0 = do not wait (default 45)"},
      keywords=["warp stabilizer", "shaky", "steady", "camera shake", "handheld", "smooth footage"])
def stabilize_apply(ctx, scope="selected", smoothness=50, result=None, method=None, framing=None, wait=45):
    return _apply(ctx, _pick(ctx, scope), smoothness=clamp_smoothness(smoothness), result=parse_result(result),
                  method=parse_method(method), framing=parse_framing(framing), wait=float(num(wait, 45)))


@tool("stabilize_set",
      "Change Warp Stabilizer settings on clips that already have it (no new analysis needed).",
      {**_COMMON, "smoothness": "0-100", "result": "smooth motion | no motion", "method": "subspace warp | perspective | position scale rotation | position",
       "framing": "stabilize only | crop | auto-scale | synthesize edges"},
      keywords=["stabilizer settings", "smoothness", "crop edges", "synthesize edges"])
def stabilize_set(ctx, scope="selected", smoothness=None, result=None, method=None, framing=None):
    sm = clamp_smoothness(smoothness) if smoothness not in (None, "") else None
    r, m, f = parse_result(result), parse_method(method), parse_framing(framing)
    if sm is None and not (r or m or f):
        raise SkillError("say what to change: smoothness, result, method or framing")
    return _apply(ctx, _pick(ctx, scope), smoothness=sm, result=r, method=m, framing=f, only_existing=True,
                  label="Stabilization settings")


@tool("stabilize_remove", "Remove Warp Stabilizer (and its analysis) from clips.", dict(_COMMON),
      keywords=["unstabilize", "remove warp stabilizer", "turn off stabilization"])
def stabilize_remove(ctx, scope="selected"):
    return _remove(ctx, _pick(ctx, scope))


@tool("stabilize_status",
      "Which clips are stabilized, whether analysis is still running, and which clips cannot be stabilized and why.",
      dict(_COMMON), keywords=["stabilization progress", "analysis done", "cannot stabilize"])
def stabilize_status(ctx, scope="selected"):
    return _status(ctx, _pick(ctx, scope))
