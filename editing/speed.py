"""Speed and time: change a clip's speed, reverse it, fit it to a length, hold a frame, keep the pitch.

  "speed this up twice"         relative: current speed x 2 (a clip at 50% goes to 100%)
  "slow this to 50%"            absolute: the clip plays at 50%
  "make this 2x"                absolute: 200%
  "fit this to 5 seconds"       speed chosen so the clip lasts exactly 5 s
  "reverse this"                flips direction (again = back to forward)
  "freeze frame for 3 seconds"  holds the frame at the playhead, later clips move right
  "reset speed"                 100%, forward

All of it runs in one bridge call (nimbusSpeedApply / nimbusSpeedFreeze in host/nimbus/speed.jsx), which also
changes the linked audio, keeps the audio pitch (unless told not to), ripples the length change, reads
everything back and reports verified numbers. Speed ramps (keyframed time remapping) belong to the keyframes
skill: clips that have one are refused here instead of being flattened.

Plain-Python parts (unit-tested without Premiere): parse_amount, resolve_speed, target_speed, find_overlap, fmt.
"""
from __future__ import annotations

import json
import re

from .core import NeedsApproval, SkillError, command, num, tool

MIN_SPEED, MAX_SPEED = 0.01, 100.0       # Premiere: 1% to 10000%
BIG_JOB = 8                              # changing more clips than this asks first
MAX_FREEZE = 120.0                       # longest hold in one go (seconds)

# ================================================================ pure logic

_EXTRA = {"twice": 2, "double": 2, "triple": 3, "thrice": 3, "fifty": 50, "twenty five": 25, "seventy five": 75,
          "hundred": 100, "one hundred": 100, "two hundred": 200}
AMT = r"(?:{num}|twice|double|triple|thrice|fifty|twenty five|seventy five|(?:one |two )?hundred)"
UNIT = r"(?P<unit>x|times|time|percent|%)"


def parse_amount(v) -> float | None:
    """'2', '2.5', 'two', 'half', 'twice', 'fifty' -> number."""
    if v is None or str(v).strip() == "":
        return None
    s = str(v).strip().lower()
    if s in _EXTRA:
        return float(_EXTRA[s])
    return num(s)


def parse_unit(u) -> str:
    u = (u or "").strip().lower()
    return "%" if u in ("%", "percent") else ("x" if u in ("x", "times", "time") else "")


def _pct(n: float, unit: str, tens_are_percent: bool = True) -> bool:
    """Is this number a percentage? Explicit unit wins; a bare number above 10 is a percentage."""
    if unit:
        return unit == "%"
    return tens_are_percent and n > 10


def resolve_speed(direction: str, amount, unit=None, by_to: str | None = None) -> tuple[str, float]:
    """Turn a spoken request into ("multiply", factor) or ("set", absolute multiplier).

    direction: "up" (speed up), "down" (slow down), "set" (make it exactly this).
    by_to: "by" or None = relative to what the clip does now; "to" = the clip ends up at this speed."""
    n = parse_amount(amount)
    u = parse_unit(unit)
    if n is None:
        if direction == "up":
            return "multiply", 2.0
        if direction == "down":
            return "multiply", 0.5
        raise SkillError("what speed? say for example 'make this 2x' or 'slow this to 50%'")
    if n <= 0:
        raise SkillError("the speed has to be above zero")
    pct = _pct(n, u)
    if direction == "set" or by_to == "to":
        if direction == "down" and not pct and n > 1:
            return "set", 1.0 / n
        return "set", (n / 100.0 if pct else n)
    if direction == "up":
        factor = 1 + n / 100.0 if pct else n
        if factor <= 1:
            raise SkillError("that would not speed it up; try 'speed this up 2x'")
        return "multiply", factor
    if pct:
        if n >= 100:
            raise SkillError("slowing by 100% or more would stop the clip; try 'slow this to 25%'")
        return "multiply", 1 - n / 100.0
    return "multiply", (n if n < 1 else 1.0 / n)


def target_speed(current: float, mode: str, value: float, span: float = 0.0) -> float:
    """Mirror of what nimbusSpeedApply works out per clip. span = source seconds the clip plays."""
    cur = abs(current) or 1.0
    if mode == "multiply":
        return cur * value
    if mode == "fit":
        return span / value if value > 0 else 0.0
    if mode == "keep":
        return cur
    return value


def check_range(speed: float) -> None:
    if speed < MIN_SPEED - 1e-9:
        raise SkillError(f"{pct_text(speed)} is below Premiere's 1% minimum")
    if speed > MAX_SPEED + 1e-9:
        raise SkillError(f"{pct_text(speed)} is above Premiere's 10000% maximum")


def pct_text(speed: float) -> str:
    p = speed * 100
    return f"{p:.0f}%" if abs(p - round(p)) < 0.05 else f"{p:.1f}%"


def fmt(seconds: float) -> str:
    """5 -> '5 s', 2.25 -> '2.25 s', 75 -> '1:15'."""
    if seconds >= 60:
        m, s = divmod(round(seconds), 60)
        return f"{m}:{s:02d}"
    t = f"{seconds:.2f}".rstrip("0").rstrip(".")
    return f"{t or '0'} s"


def find_overlap(track_clips: list[dict], clip: dict, new_duration: float, fps: float = 30.0):
    """The next clip on the track that a longer clip would run over (None when it fits)."""
    tol = 0.5 / fps
    new_end = clip["start"] + new_duration
    if new_end <= clip["end"] + tol:
        return None
    nxt = [c for c in track_clips if c is not clip and c.get("nodeId") != clip.get("nodeId")
           and c["start"] >= clip["end"] - tol]
    nxt.sort(key=lambda c: c["start"])
    if nxt and nxt[0]["start"] < new_end - tol:
        return nxt[0]
    return None


def parse_opts(text: str | None) -> dict:
    """The tail of a spoken request: 'and keep the pitch', 'and let the pitch change', 'without rippling'."""
    t = (text or "").lower()
    out = {"keep_pitch": True, "ripple": True}
    if re.search(r"(?:let|allow) (?:the )?(?:pitch|audio) (?:change|shift)", t):
        out["keep_pitch"] = False
    if re.search(r"(?:keep|maintain|preserve) (?:the )?(?:audio )?pitch", t):
        out["keep_pitch"] = True
    if re.search(r"without rippl|no ripple|don't ripple", t):
        out["ripple"] = False
    return out


def _truthy(v, default=True) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "no", "0", "off", "")
    return bool(v)


# ================================================================ finding the clips

def _locked(tl: dict, kind: str, index: int) -> bool:
    for t in tl["tracks"][kind]:
        if t["index"] == index:
            return bool(t.get("locked"))
    return False


def _spec(c: dict) -> dict:
    return {"nodeId": c.get("nodeId", ""), "trackType": c["trackType"], "trackIndex": c["track"],
            "clipIndex": c["index"], "start": c["start"], "name": c.get("name", "")}


def _targets(ctx) -> list[dict]:
    """The selected clips (video and audio), else the clip under the playhead. Locked tracks are left alone."""
    tl = ctx.timeline()
    items = ctx.selected("video") + ctx.selected("audio")
    if not items:
        head = float(tl.get("playhead") or 0)
        c = ctx.clip_at(head, "video") or ctx.clip_at(head, "audio")
        if not c:
            raise SkillError("select a clip or put the playhead over one")
        items = [c]
    free = [c for c in items if not _locked(tl, c["trackType"], c["track"])]
    if not free:
        t = items[0]
        raise SkillError(f"{'V' if t['trackType'] == 'video' else 'A'}{t['track'] + 1} is locked; unlock it first")
    return free


def _leads(items: list[dict]) -> list[dict]:
    """One clip per picture/sound pair: videos first, audio only when it has no video partner selected."""
    vids = [c for c in items if c["trackType"] == "video"]
    out = list(vids)
    for a in items:
        if a["trackType"] != "audio":
            continue
        if not any(abs(v["start"] - a["start"]) < 0.002 and abs(v["end"] - a["end"]) < 0.002 for v in vids):
            out.append(a)
    return out


def _name(c: dict) -> str:
    return c.get("name") or "clip"


# ================================================================ the shared apply

def _apply(ctx, label: str, mode: str, value: float, reverse: str = "keep", keep_pitch: bool = True,
           ripple: bool = True, linked: bool = True) -> list[dict]:
    """Plan, ask when risky, change, and return the per-clip results from Premiere (verified)."""
    items = _targets(ctx)
    leads = _leads(items)
    tl = ctx.timeline()
    fps = ctx.fps
    if len(leads) > BIG_JOB and not ctx.approved:
        raise NeedsApproval(f"{label} on {len(leads)} clips?", [f"{_name(c)}" for c in leads[:12]])
    overruns = []
    for c in leads:
        span = c["outPoint"] - c["inPoint"]
        want = target_speed(c.get("speed") or 1.0, mode, value, span)
        if mode != "keep":
            check_range(want)
        if not ripple and want > 0 and mode != "keep":
            row = next((t for t in tl["tracks"][c["trackType"]] if t["index"] == c["track"]), None)
            hit = find_overlap(row["clips"], c, span / want, fps) if row else None
            if hit:
                overruns.append(f"{_name(c)} would run over {_name(hit)}")
    if overruns and not ctx.approved:
        raise NeedsApproval("Slowing without rippling covers the next clip; go ahead?", overruns)
    with ctx.group(label):
        r = ctx.change("nimbusSpeedApply", {
            "itemsJson": json.dumps([_spec(c) for c in items]), "mode": mode, "speed": value, "reverse": reverse,
            "pitch": bool(keep_pitch), "ripple": bool(ripple), "linked": bool(linked), "force": False,
        }, undo_steps=0, timeout=60)
        ctx.steps += int(r.get("mutations") or 0)
    return r.get("results", [])


def _report(verb: str, results: list[dict], keep_pitch: bool, ripple: bool, what: str = "") -> str:
    """One honest sentence from Premiere's read-back."""
    good = [r for r in results if r.get("ok")]
    bad = [r for r in results if not r.get("ok")]
    if not good:
        why = bad[0].get("error") if bad else "nothing changed"
        raise SkillError(f"couldn't change the speed: {why}" + (f" ({_name(bad[0])})" if bad and bad[0].get("name") else ""))
    leads = [r for r in good if r.get("trackType") == "video"] or good
    done = [r for r in leads if r.get("changed")]
    if not done:
        r = leads[0]
        return f"{_name(r)} is already {pct_text(r['speed'])}" + (" and reversed" if r.get("reversed") else "") + ", nothing to change"
    names = f"'{_name(done[0])}'" if len(done) == 1 else f"{len(done)} clips"
    before = sum(r["before"]["duration"] for r in done)
    after = sum(r["after"]["duration"] for r in done)
    speeds = sorted({round(r["speed"], 4) for r in done})
    parts = [f"{verb} {names}"]
    if what:
        parts[0] += f" {what}"
    elif len(speeds) == 1:
        parts[0] += f" to {pct_text(speeds[0])}"
    if abs(after - before) > 0.004:
        parts[0] += f": {fmt(before)} -> {fmt(after)}"
    extra = []
    has_audio = any(r.get("trackType") == "audio" and r.get("changed") for r in good)
    if has_audio and keep_pitch:
        extra.append("pitch kept")
    elif has_audio:
        extra.append("pitch follows the speed")
    rippled = [r for r in done if r.get("trailing")]
    if ripple and rippled and all(r.get("rippled") for r in rippled):
        extra.append(f"later clips moved {'left' if after < before else 'right'}")
    warns = [w for r in good for w in r.get("warnings", [])]
    msg = parts[0] + (f" ({', '.join(extra)})" if extra else "")
    if warns:
        msg += ". Heads up: " + "; ".join(sorted(set(warns)))
    if bad:
        msg += f". {len(bad)} could not be changed: {bad[0].get('error')}"
    return msg


# ================================================================ commands and tools

OPTS = r"(?P<opts>(?: and)?(?: (?:keep|maintain|preserve) (?:the )?(?:audio )?pitch| (?:let|allow) (?:the )?(?:pitch|audio) (?:change|shift)| (?:without|no) rippl(?:e|ing)| don't ripple)*)"
THIS = r"(?:this|it|that|the clip|this clip|the selected clips?|these|them)"
TAIL = r"(?:(?: (?P<by>by|to))? (?P<amount>" + AMT + r")(?: ?" + UNIT + r")?)?"


def _go(ctx, direction, amount, unit, by, opts, label, verb):
    o = parse_opts(opts)
    mode, value = resolve_speed(direction, amount, unit, by)
    res = _apply(ctx, label, mode, value, "keep", o["keep_pitch"], o["ripple"])
    return _report(verb, res, o["keep_pitch"], o["ripple"])


@command("speed_up",
         r"speed(?: " + THIS + r")? up(?: " + THIS + r")?" + TAIL + OPTS,
         r"(?:make " + THIS + r" )?faster" + OPTS,
         examples=["speed this up twice", "speed up by 50%", "speed it up 3x and keep the pitch", "make this faster"])
def speed_up(ctx, amount=None, unit=None, by=None, opts=None):
    return _go(ctx, "up", amount, unit, by, opts, "Speed up", "Sped up")


@command("speed_slow",
         r"slow(?:" + r" down)?(?: " + THIS + r")?(?: down)?" + TAIL + OPTS,
         r"make " + THIS + r" (?:slower|slow ?mo(?:tion)?|slow motion)" + OPTS,
         examples=["slow this to 50%", "slow down by half", "slow it down twice", "slow this down to 25% without rippling",
                   "make this slow motion"])
def speed_slow(ctx, amount=None, unit=None, by=None, opts=None):
    return _go(ctx, "down", amount, unit, by, opts, "Slow down", "Slowed")


@command("speed_to",
         r"(?:set|change|make)(?: the)? (?:clip )?speed(?: (?:of|on) " + THIS + r")? (?:to|at) (?P<amount>" + AMT + r")(?: ?" + UNIT + r")?" + OPTS,
         r"make " + THIS + r"(?: play)?(?: at)? (?P<amount>" + AMT + r") ?" + UNIT + r"(?: speed)?" + OPTS,
         r"(?:play|run) " + THIS + r" at (?P<amount>" + AMT + r")(?: ?" + UNIT + r")?(?: speed)?" + OPTS,
         r"(?:make " + THIS + r" )?(?P<amount>" + AMT + r")(?: ?" + UNIT + r")? speed" + OPTS,
         examples=["make this 2x", "set the speed to 150%", "play it at half speed", "double speed", "set speed to 50 percent and keep the pitch"])
def speed_to(ctx, amount=None, unit=None, opts=None):
    return _go(ctx, "set", amount, unit, None, opts, "Set speed", "Set")


@command("speed_as_fast",
         r"make " + THIS + r" (?P<amount>" + AMT + r") as (?P<dir>fast|slow)" + OPTS,
         examples=["make this twice as fast", "make it half as fast", "make this twice as slow"])
def speed_as_fast(ctx, amount, dir="fast", opts=None):
    n = parse_amount(amount)
    if not n or n <= 0:
        raise SkillError("how fast? say 'make this twice as fast'")
    value = n if dir == "fast" else (1.0 / n if n >= 1 else n)
    o = parse_opts(opts)
    res = _apply(ctx, "Set speed", "set", value, "keep", o["keep_pitch"], o["ripple"])
    return _report("Set", res, o["keep_pitch"], o["ripple"])


@command("speed_reset_cmd",
         r"(?:reset|restore|clear|remove)(?: the)? (?:clip )?speed(?: (?:of|on|for) " + THIS + r")?",
         r"(?:set |put |make )?" + THIS + r" (?:back )?(?:to|at) (?:normal|regular|original|default) speed",
         r"(?:back to )?(?:normal|regular|original) speed",
         examples=["reset the speed", "restore speed on this clip", "put it back to normal speed"])
def speed_reset_cmd(ctx):
    return reset_tool(ctx)


@command("speed_reverse_cmd",
         r"reverse " + THIS + r"(?: clip)?",
         r"reverse the (?:clip|playback|direction)",
         r"(?:play|run) " + THIS + r" (?:backwards?|in reverse)",
         r"make " + THIS + r" (?:play )?(?:backwards?|reversed?|in reverse)",
         examples=["reverse this", "reverse the clip", "play it backwards", "make this play in reverse"])
def speed_reverse_cmd(ctx):
    return reverse_tool(ctx, "toggle")


@command("speed_forward_cmd",
         r"(?:un-?reverse|play) " + THIS + r"(?: clip)? (?:forwards?|normally|the right way)",
         r"un-?reverse " + THIS,
         examples=["unreverse this", "play it forwards"])
def speed_forward_cmd(ctx):
    return reverse_tool(ctx, "off")


DUR = r"(?: (?:for|of) (?P<secs>{num}) (?:seconds?|secs?))?"


@command("speed_freeze_cmd",
         r"(?:freeze|hold)(?: (?:the|this))? frame(?: here| there| at the playhead)?" + DUR,
         r"(?:add|make|insert|create|do|put in) (?:a )?(?:freeze|hold)[ -]?frame(?: here| there| at the playhead)?" + DUR,
         r"freeze (?:here|this|it|the playhead)" + DUR,
         examples=["freeze frame", "freeze frame for 3 seconds", "hold this frame for two seconds", "add a freeze frame",
                   "freeze here for 5 secs"])
def speed_freeze_cmd(ctx, secs=None):
    return freeze_tool(ctx, num(secs, 2.0))


@command("speed_fit_cmd",
         r"(?:fit|stretch|squeeze|retime|squash)(?: " + THIS + r")? (?:to|into|so it(?:'s| is)) (?P<secs>{num}) (?:seconds?|secs?)(?: long)?" + OPTS,
         r"(?:fit|stretch|squeeze|retime|squash)(?: " + THIS + r")? to fit (?P<secs>{num}) (?:seconds?|secs?)" + OPTS,
         examples=["stretch this to 5 seconds", "fit this clip to 10 seconds", "squeeze it to 3 secs and keep the pitch"])
def speed_fit_cmd(ctx, secs, opts=None):
    o = parse_opts(opts)
    return fit_tool(ctx, num(secs), o["keep_pitch"], o["ripple"])


@command("speed_info_cmd",
         r"what(?:'s| is) (?:the )?speed(?: of " + THIS + r")?",
         r"what speed is " + THIS + r"(?: at)?",
         r"how fast is " + THIS,
         r"how fast does " + THIS + r" play",
         examples=["what's the speed", "how fast is this clip", "what speed is it at"])
def speed_info_cmd(ctx):
    return info_tool(ctx)


# ---------------------------------------------------------------- tools

@tool("speed_set", "Change clip speed (selected clips, else the clip at the playhead). Changes linked audio too, keeps "
      "pitch, ripples the length change, reports the new duration. Not for speed ramps (use keyframes).",
      {"speed": "number: 2 = 2x, 0.5 = half speed (or percent when unit=percent: 200 = 2x)",
       "unit": "x|percent (default auto: a bare number above 10 counts as percent)",
       "relative": "true = multiply the clip's current speed ('speed up 2x'); false = set exactly (default)",
       "keep_pitch": "true (default) keeps the audio pitch; false lets it rise/fall",
       "ripple": "true (default) moves later clips; false leaves a gap or overwrites the next clip",
       "linked": "true (default) also changes the clip's linked audio/video"},
      keywords=["speed up", "slow down", "slow motion", "faster", "slower", "rate", "percent", "2x", "time"])
def set_tool(ctx, speed, unit="auto", relative=False, keep_pitch=True, ripple=True, linked=True):
    n = parse_amount(speed)
    if n is None or n <= 0:
        raise SkillError("speed must be a number above zero")
    pct = _pct(n, parse_unit(unit))
    if _truthy(relative, False):
        mode, value = "multiply", (1 + n / 100.0 if pct else n)
    else:
        mode, value = "set", (n / 100.0 if pct else n)
    kp, rp = _truthy(keep_pitch), _truthy(ripple)
    res = _apply(ctx, "Set speed", mode, value, "keep", kp, rp, _truthy(linked))
    return _report("Set", res, kp, rp)


@tool("speed_fit", "Change the speed so the clip lasts exactly this many seconds (stretch or squeeze to fit a gap or "
      "a beat). Keeps pitch, ripples, reports the speed used.",
      {"seconds": "number: the clip's new duration on the timeline", "keep_pitch": "true (default)", "ripple": "true (default)"},
      keywords=["fit", "duration", "length", "stretch", "squeeze", "retime", "exactly seconds"])
def fit_tool(ctx, seconds, keep_pitch=True, ripple=True):
    n = parse_amount(seconds)
    if n is None or n <= 0:
        raise SkillError("how many seconds long?")
    n = max(n, 1.0 / ctx.fps)
    n = ctx.snap(n)
    kp, rp = _truthy(keep_pitch), _truthy(ripple)
    res = _apply(ctx, "Fit to length", "fit", n, "keep", kp, rp)
    return _report("Fitted", res, kp, rp, what=f"to {fmt(n)}")


@tool("speed_reverse", "Play the clip backwards (or forwards again). Same length, linked audio follows.",
      {"direction": "toggle (default) | on | off"},
      keywords=["reverse", "backwards", "rewind", "play backward"])
def reverse_tool(ctx, direction="toggle"):
    d = str(direction or "toggle").lower()
    d = {"true": "on", "backward": "on", "backwards": "on", "reverse": "on", "false": "off", "forward": "off",
         "forwards": "off"}.get(d, d)
    if d not in ("toggle", "on", "off"):
        raise SkillError("direction is toggle, on or off")
    res = _apply(ctx, "Reverse", "keep", 1.0, d, True, False)
    good = [r for r in res if r.get("ok") and r.get("trackType") == "video"] or [r for r in res if r.get("ok")]
    if not good:
        raise SkillError(f"couldn't reverse: {res[0].get('error') if res else 'nothing changed'}")
    names = f"'{_name(good[0])}'" if len(good) == 1 else f"{len(good)} clips"
    back = all(r.get("reversed") for r in good)
    fwd = not any(r.get("reversed") for r in good)
    if not any(r.get("changed") for r in good):
        return f"{names} already plays {'backwards' if back else 'forwards'}"
    return f"{names} now plays {'backwards' if back else 'forwards' if fwd else 'in mixed directions'}"


@tool("speed_reset", "Put clips back to normal speed (100%, forward).", {}, keywords=["normal speed", "100%", "undo speed"])
def reset_tool(ctx):
    res = _apply(ctx, "Reset speed", "set", 1.0, "off", True, True)
    return _report("Reset", res, True, True, what="to normal speed")


@tool("speed_freeze", "Hold the frame under the playhead for some seconds: splits the clip there and inserts the held "
      "frame (later clips move right). The held frame is silent. Works on video clips.",
      {"seconds": "number: how long to hold (default 2)"},
      keywords=["freeze frame", "hold frame", "still", "pause", "stop frame"])
def freeze_tool(ctx, seconds=2.0):
    n = parse_amount(seconds)
    if n is None or n <= 0:
        raise SkillError("how many seconds should the frame hold?")
    if n > MAX_FREEZE:
        raise SkillError(f"a hold longer than {int(MAX_FREEZE)} seconds is too long; use a still image")
    tl = ctx.timeline()
    head = ctx.snap(float(tl.get("playhead") or 0))
    cand = [c for c in ctx.selected("video") if c["start"] - 1e-6 <= head < c["end"] - 1e-6]
    clip = cand[0] if cand else ctx.clip_at(head, "video")
    if not clip:
        raise SkillError("put the playhead over a video clip")
    if _locked(tl, "video", clip["track"]):
        raise SkillError(f"V{clip['track'] + 1} is locked; unlock it first")
    n = max(ctx.snap(n), 1.0 / ctx.fps)
    with ctx.group("Freeze frame"):
        r = ctx.change("nimbusSpeedFreeze", {"nodeId": clip.get("nodeId", ""), "trackIndex": clip["track"],
                                             "clipIndex": clip["index"], "at": head, "seconds": n},
                       undo_steps=0, timeout=90)
        ctx.steps += int(r.get("mutations") or 1)
    if not r.get("verified"):
        w = "; ".join(r.get("warnings", [])) or "the length did not match"
        raise SkillError(f"held the frame but could not verify it ({w}); check the timeline, undo once if it looks wrong")
    msg = f"Held the frame at {fmt(head)} of '{_name(clip)}' for {fmt(n)}; later clips moved {fmt(n)} right"
    if r.get("warnings"):
        msg += ". Heads up: " + "; ".join(r["warnings"])
    return msg


@tool("speed_info", "Read the speed, direction and length of the selected clips (or the clip at the playhead).",
      {}, keywords=["how fast", "current speed", "what speed", "speed of clip"])
def info_tool(ctx):
    items = _targets(ctx)
    r = ctx.pp("nimbusSpeedRead", {"itemsJson": json.dumps([_spec(c) for c in _leads(items)])})
    rows = [c for c in r.get("clips", []) if c.get("found")]
    if not rows:
        raise SkillError("could not read those clips")
    out = []
    for c in rows[:6]:
        bit = f"'{_name(c)}': {pct_text(c['speed'])}{' backwards' if c.get('reversed') else ''}, {fmt(c['duration'])} on the timeline"
        if c.get("ramped"):
            bit += " (has a speed ramp)"
        out.append(bit)
    more = f" (+{len(rows) - 6} more)" if len(rows) > 6 else ""
    return "; ".join(out) + more
