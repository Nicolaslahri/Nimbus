"""Fades: fade clips in or out (video opacity + audio volume), dip to black, crossfade the cut under the playhead,
fade every clip on a track, fade the music out at the end of the sequence.

Design
- Plan in plain Python (which clips, how many frames, which keyframes, which cut), apply in ONE bridge call
  (nimbusFadesApply / nimbusFadesTransitions in host/nimbus/fades.jsx), and report only what was read back.
- Keyframe fades work anywhere (no handles needed). Clips with a speed change, and "style=transition", use real
  Premiere transitions instead (Dip to Black / Constant Power), which survive speed changes.
- Durations are whole frames on the sequence grid; "half a second" at 25 fps is 12 frames, said as "0.48 s" honestly.
"""
from __future__ import annotations

import json
import math
import re

from .core import NeedsApproval, SkillError, command, num, tool
from .core import track as parse_track

# ================================================================ pure planning (unit-tested without Premiere)

APPROVAL_OVER = 6          # more clips than this and we ask first
MAX_SECONDS = 120.0
CURVES = {"linear": "linear", "smooth": "smooth", "ease": "smooth", "s-curve": "smooth", "s curve": "smooth",
          "power": "power", "equal power": "power", "constant power": "power"}


def duration_frames(fps: float, amount=None, unit=None, seconds=None, frames=None, default: float = 1.0) -> int:
    """How many whole frames a fade lasts. frames beats seconds beats (amount, unit) beats the default."""
    if frames not in (None, ""):
        n = num(frames)
        if n is None:
            raise SkillError(f"I couldn't read {frames!r} as a number of frames")
        want = n / fps
    elif seconds not in (None, ""):
        s = num(seconds)
        if s is None:
            raise SkillError(f"I couldn't read {seconds!r} as a number of seconds")
        want = s
    elif amount not in (None, ""):
        a = num(amount)
        if a is None:
            raise SkillError(f"I couldn't read {amount!r} as a duration")
        want = a / fps if str(unit or "").lower().startswith("f") else a
    else:
        want = default
    if want <= 0:
        raise SkillError("a fade needs a duration above zero")
    if want > MAX_SECONDS:
        raise SkillError(f"{want:g} s is longer than I'll fade (limit {MAX_SECONDS:g} s)")
    return max(1, int(math.floor(want * fps + 0.5)))     # half a frame rounds up, never to the even frame


def fmt_len(frames: int, fps: float) -> str:
    """'1 s', '0.48 s', '2.5 s'."""
    s = frames / fps
    return f"{s:.2f}".rstrip("0").rstrip(".") + " s"


def fmt_time(t: float) -> str:
    if t >= 60:
        return f"{int(t // 60)}:{t - 60 * int(t // 60):04.1f}"
    return f"{t:.1f} s"


def curve_name(curve, kind: str) -> str:
    if not curve:
        return "smooth" if kind == "audio" else "linear"
    c = CURVES.get(str(curve).strip().lower())
    if not c:
        raise SkillError(f"unknown fade curve {curve!r}: use linear, smooth or power")
    return c


def curve_points(curve: str, edge: str, steps: int = 6) -> list[tuple[float, float]]:
    """[(x, f)] along a fade: x = 0..1 through the fade in time order, f = level as a fraction of normal.
    Fade-in climbs 0 -> 1, fade-out falls 1 -> 0. linear: two keyframes; smooth (S-curve) and power (equal power,
    sin/cos) are sampled so Premiere's linear interpolation between keyframes follows the curve."""
    xs = [0.0, 1.0] if curve == "linear" else [i / steps for i in range(steps + 1)]

    def rise(x: float) -> float:
        if curve == "smooth":
            return x * x * (3 - 2 * x)
        if curve == "power":
            return math.sin(math.pi * x / 2)
        return x

    pts = []
    for x in xs:
        f = rise(x) if edge == "in" else rise(1 - x)
        pts.append((x, min(1.0, max(0.0, round(f, 4)))))
    pts[0] = (0.0, pts[0][1])
    return pts


def fit_frames(length: int, want_in: int, want_out: int) -> tuple[int, int, bool]:
    """Shrink fades so both fit a clip of `length` frames: (in, out, shortened)."""
    if length < 2:
        return 0, 0, bool(want_in or want_out)
    a, b = want_in, want_out
    if a and b and a + b > length:
        scale = length / (a + b)
        a = max(1, int(a * scale))
        b = max(1, min(int(b * scale), length - a))
    a, b = min(a, length), min(b, length)
    return a, b, (a, b) != (want_in, want_out)


def plan_group(edge: str, start: float, end: float, frames: int, fps: float, curve: str) -> dict:
    """One edge's keyframes in timeline seconds. fullAt = where to read the clip's normal level."""
    d = frames / fps
    t0, t1 = (start, start + d) if edge == "in" else (end - d, end)
    keys = [{"t": round(t0 + x * d, 6), "f": f} for x, f in curve_points(curve, edge)]
    return {"edge": edge, "fullAt": round(t1 if edge == "in" else t0, 6), "window": [round(t0, 6), round(t1, 6)],
            "keys": keys}


def _who(r: dict) -> str:
    return f"{r.get('name') or 'clip'} ({'V' if r['trackType'] == 'video' else 'A'}{r['track'] + 1})"


def plan_fades(rows: list[dict], edges: list[str], in_f: int, out_f: int, fps: float, curve=None,
               style: str = "auto", vtrans: str = "Dip to Black", atrans: str = "Constant Power") -> dict:
    """Turn clips + wishes into keyframe items and transition items. Never touches Premiere."""
    keys, trans, skipped, notes = [], [], [], []
    for r in rows:
        kind = r["trackType"]
        if r.get("locked"):
            skipped.append((_who(r), "its track is locked"))
            continue
        if not r.get("enabled", True):
            skipped.append((_who(r), "the clip is disabled"))
            continue
        length = int(round((r["end"] - r["start"]) * fps))
        a, b, short = fit_frames(length, in_f if "in" in edges else 0, out_f if "out" in edges else 0)
        if not (a or b):
            skipped.append((_who(r), "too short to fade"))
            continue
        if short:
            notes.append(f"{_who(r)}: fades shortened to fit")
        retimed = abs(float(r.get("speed", 1.0)) - 1.0) > 1e-6
        if style == "transition" or retimed:
            if retimed and style != "transition":
                notes.append(f"{_who(r)}: speed-changed clip, used transitions")
            for edge, n in (("in", a), ("out", b)):
                if n:
                    trans.append({"kind": kind, "track": r["track"], "clip": r["index"], "atEnd": edge == "out",
                                  "transition": atrans if kind == "audio" else vtrans, "seconds": n / fps,
                                  "edge": edge, "who": _who(r)})
            continue
        cv = curve_name(curve, kind)
        groups = [plan_group(e, r["start"], r["end"], n, fps, cv) for e, n in (("in", a), ("out", b)) if n]
        keys.append({"kind": kind, "track": r["track"], "clip": r["index"], "start": r["start"], "end": r["end"],
                     "groups": groups, "who": _who(r)})
    return {"keys": keys, "trans": trans, "skipped": skipped, "notes": notes}


# ---- reading the timeline

def _rows(tl: dict, kind: str) -> list[dict]:
    out = []
    for t in tl["tracks"].get(kind, []):
        for c in t["clips"]:
            out.append(dict(c, track=t["index"], trackType=kind, locked=bool(t.get("locked")),
                            trackName=t.get("name", "")))
    return out


def linked_audio(tl: dict, row: dict, fps: float) -> list[dict]:
    """Audio clips that belong to a video clip: same span (within a frame) and the same name or media file."""
    tol = 1.5 / fps
    out = []
    for a in _rows(tl, "audio"):
        if abs(a["start"] - row["start"]) <= tol and abs(a["end"] - row["end"]) <= tol and (
                a.get("name") == row.get("name") or (a.get("mediaPath") and a.get("mediaPath") == row.get("mediaPath"))):
            out.append(a)
    return out


def clip_at(tl: dict, t: float, kind: str) -> dict | None:
    rows = [r for r in _rows(tl, kind) if r["start"] - 1e-6 <= t < r["end"] - 1e-6 and r.get("enabled", True)]
    if not rows:
        return None
    return max(rows, key=lambda r: r["track"]) if kind == "video" else min(rows, key=lambda r: r["track"])


def _expand(tl: dict, base: list[dict], what: str, fps: float) -> list[dict]:
    """base clips (video and/or audio) -> the clips to fade: a video clip brings its linked audio along."""
    got: dict = {}
    for r in base:
        if r["trackType"] == "video":
            if what in ("both", "video"):
                got[("video", r["track"], r["index"])] = r
            if what in ("both", "audio"):
                for a in linked_audio(tl, r, fps):
                    got[("audio", a["track"], a["index"])] = a
        elif what in ("both", "audio"):
            got[("audio", r["track"], r["index"])] = r
    return [got[k] for k in sorted(got)]


def sequence_end(tl: dict) -> float:
    ends = [r["end"] for k in ("video", "audio") for r in _rows(tl, k) if r.get("enabled", True)]
    return max(ends) if ends else float(tl.get("seconds") or 0)


def targets(ctx, what: str = "both") -> list[dict]:
    """'this': the selected clips, else the clip under the playhead."""
    tl, fps = ctx.timeline(), ctx.fps
    sel = [r for k in ("video", "audio") for r in _rows(tl, k) if r.get("selected")]
    if not sel:
        ph = float(tl.get("playhead") or 0)
        c = clip_at(tl, ph, "video") or clip_at(tl, ph, "audio")
        if not c:
            raise SkillError("select a clip or put the playhead over one")
        sel = [c]
    rows = _expand(tl, sel, what, fps)
    if not rows:
        raise SkillError(f"nothing to fade: no {what} clips in the selection")
    return rows


def track_rows(ctx, track_spec: str, what: str = "both") -> list[dict]:
    tr = parse_track(track_spec) if isinstance(track_spec, str) else None
    if not tr:
        raise SkillError(f"I couldn't tell which track {track_spec!r} is: say something like V1 or A2")
    kind, idx = tr
    tl = ctx.timeline()
    tracks = tl["tracks"].get(kind, [])
    if idx >= len(tracks):
        raise SkillError(f"there is no {kind} track {idx + 1} (the sequence has {len(tracks)})")
    base = [r for r in _rows(tl, kind) if r["track"] == idx and r.get("enabled", True)]
    if not base:
        raise SkillError(f"{kind} track {idx + 1} has no clips")
    rows = _expand(tl, base, what if kind == "video" else "audio", ctx.fps)
    if not rows:
        raise SkillError(f"nothing to fade on {kind} track {idx + 1} for {what}")
    return rows


def end_rows(ctx, what: str = "both") -> list[dict]:
    """Clips that finish at the end of the sequence (within 1.5 frames)."""
    tl, fps = ctx.timeline(), ctx.fps
    end = sequence_end(tl)
    out = [r for k in ("video", "audio") if what in ("both", k) for r in _rows(tl, k)
           if r.get("enabled", True) and r["end"] >= end - 1.5 / fps]
    if not out:
        raise SkillError("nothing reaches the end of the sequence")
    return out


_MUSIC = re.compile(r"music|song|bgm|score|soundtrack|underscore|background", re.I)


def music_track(tl: dict, track_idx: int | None = None) -> tuple[dict, str]:
    """The audio track that carries the music, and why we think so."""
    tracks = [t for t in tl["tracks"].get("audio", []) if any(c.get("enabled", True) for c in t["clips"])]
    if not tracks:
        raise SkillError("there are no audio clips in the sequence")
    if track_idx is not None:
        for t in tracks:
            if t["index"] == track_idx:
                return t, "the track you named"
        raise SkillError(f"audio track {track_idx + 1} has no clips")
    named = [t for t in tracks if _MUSIC.search(str(t.get("name", "")))]
    if named:
        return max(named, key=lambda t: max(c["end"] for c in t["clips"])), "a track named like music"
    if len(tracks) == 1:
        return tracks[0], "the only audio track"
    longest = max(tracks, key=lambda t: (max(c["end"] - c["start"] for c in t["clips"]), t["index"]))
    return longest, "the audio track with the longest clip"


def find_cuts(tl: dict, kind: str, fps: float) -> list[dict]:
    """Every cut: two enabled clips on one track that touch (within 1.5 frames). t = where the second starts."""
    tol = 1.5 / fps
    cuts = []
    for t in tl["tracks"].get(kind, []):
        clips = sorted((c for c in t["clips"] if c.get("enabled", True)), key=lambda c: c["start"])
        for a, b in zip(clips, clips[1:]):
            if abs(a["end"] - b["start"]) <= tol:
                cuts.append({"track": t["index"], "locked": bool(t.get("locked")), "a": a, "b": b, "t": b["start"],
                             "trackName": t.get("name", "")})
    return cuts


def nearest_cut(cuts: list[dict], playhead: float, fps: float, max_dist: float = 2.0) -> dict:
    ok = [c for c in cuts if abs(c["t"] - playhead) <= max_dist]
    if not ok:
        raise SkillError(f"no cut within {max_dist:g} s of the playhead: move it closer to the cut")
    # nearest wins; on a tie the higher track (what you see) wins
    return min(ok, key=lambda c: (round(abs(c["t"] - playhead) * fps), -c["track"]))


# ================================================================ running a plan

def _edge_word(edges) -> str:
    return " and ".join(e for e in ("in", "out") if e in edges)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun} clip" + ("" if n == 1 else "s")


def _approve(ctx, rows: list[dict], what_text: str) -> None:
    n = len(rows)
    if n > APPROVAL_OVER and not ctx.approved:
        raise NeedsApproval(f"{what_text} on {n} clips?", [_who(r) for r in rows[:8]] + (["..."] if n > 8 else []))


def _execute(ctx, plan: dict, label: str) -> tuple[list[dict], list[dict]]:
    """Apply a plan inside one undo group: at most two bridge calls (keyframes, transitions)."""
    fps = ctx.fps
    key_res: list[dict] = []
    tr_res: list[dict] = []
    with ctx.group(label):
        if plan["keys"]:
            spec = {"timeBase": "source", "tol": round(0.51 / fps, 6),
                    "items": [{k: v for k, v in it.items() if k != "who"} for it in plan["keys"]]}
            data = ctx.change("nimbusFadesApply", {"specJson": json.dumps(spec)}, undo_steps=0, timeout=60)
            key_res = data.get("results", [])
            ctx.steps += sum(1 for r in key_res if r.get("changed"))      # count only what really changed
        if plan["trans"]:
            spec = {"items": [{k: v for k, v in it.items() if k not in ("who", "edge")} for it in plan["trans"]]}
            data = ctx.change("nimbusFadesTransitions", {"specJson": json.dumps(spec)}, undo_steps=0, timeout=60)
            tr_res = data.get("results", [])
            ctx.steps += sum(1 for r in tr_res if r.get("changed"))
    return key_res, tr_res


def _report(plan: dict, key_res: list[dict], tr_res: list[dict], verb: str, tail: str = "",
            show_clips: bool = True) -> dict:
    """Say what was verified, and say plainly what was not."""
    done, odd, bad, existing = set(), [], [], []
    for res, items in ((key_res, plan["keys"]), (tr_res, plan["trans"])):
        for it, r in zip(items, res):
            who = it["who"]
            if r.get("skipped"):
                existing.append(f"{who}: {r['skipped']}")
            elif r.get("ok") and r.get("verified"):
                done.add((it["kind"], it["track"], it["clip"]))
            elif r.get("ok"):
                odd.append(f"{who}: {r.get('error') or 'could not read it back'}")
            else:
                bad.append(f"{who}: {r.get('error') or 'failed'}")
    nv = sum(1 for d in done if d[0] == "video")
    na = sum(1 for d in done if d[0] == "audio")
    parts = [p for p in (_count(nv, "video") if nv else "", _count(na, "audio") if na else "") if p]
    if not done:
        reasons = bad + odd + existing + [f"{w}: {why}" for w, why in plan["skipped"]]
        if existing and not (bad or odd):
            return {"say": "Nothing to add: " + "; ".join(existing[:3]) + ".", "changed": 0}
        raise SkillError("couldn't do that: " + ("; ".join(reasons[:3]) or "no clips to work on"))
    msg = f"{verb} {' and '.join(parts)}{tail}." if show_clips else f"{verb}{tail}."
    if show_clips and any(r.get("ok") and r.get("verified") for r in tr_res):
        msg = msg[:-1] + " (with transitions)."
    extra = [f"{len(odd)} applied but not confirmed ({odd[0]})" if odd else "",
             f"{len(bad)} failed ({bad[0]})" if bad else "",
             f"{len(existing)} already had a transition" if existing else "",
             f"skipped {len(plan['skipped'])} ({plan['skipped'][0][0]}: {plan['skipped'][0][1]})" if plan["skipped"] else ""]
    extra = [e for e in extra if e]
    if extra:
        msg += " " + "; ".join(extra).capitalize() + "."
    return {"say": msg, "changed": len(done), "notes": plan["notes"][:4]}


def _do_fade(ctx, rows: list[dict], edges: list[str], in_f: int, out_f: int, curve=None, style="auto",
             vtrans="Dip to Black", atrans="Constant Power", label=None) -> dict:
    fps = ctx.fps
    _approve(ctx, rows, f"Fade {_edge_word(edges)}")
    plan = plan_fades(rows, edges, in_f, out_f, fps, curve, style, vtrans, atrans)
    key_res, tr_res = _execute(ctx, plan, label or f"Fade {_edge_word(edges)}")
    if len(edges) == 2 and in_f != out_f:
        tail = f" ({fmt_len(in_f, fps)} in, {fmt_len(out_f, fps)} out)"
    else:
        tail = f" over {fmt_len(max(in_f, out_f), fps)}"
    return _report(plan, key_res, tr_res, f"Faded {_edge_word(edges)}", tail)


def _what(v) -> str:
    v = str(v or "both").strip().lower()
    return {"sound": "audio", "picture": "video", "image": "video", "audio": "audio", "video": "video"}.get(v, "both")


def _edges(v) -> list[str]:
    v = str(v or "out").strip().lower()
    if v in ("in", "out"):
        return [v]
    if v in ("both", "in and out", "in+out", "inout"):
        return ["in", "out"]
    raise SkillError(f"edge must be in, out or both, not {v!r}")


def _frames(ctx, amount=None, unit=None, seconds=None, frames=None, default=1.0) -> int:
    return duration_frames(ctx.fps, amount, unit, seconds, frames, default)


# ================================================================ cut transitions

def _do_cut(ctx, kind: str, amount=None, unit=None, seconds=None, frames=None, default=1.0,
            vtrans="Cross Dissolve", atrans="Constant Power", label="Crossfade") -> dict:
    tl, fps = ctx.timeline(), ctx.fps
    ph = float(tl.get("playhead") or 0)
    n = _frames(ctx, amount, unit, seconds, frames, default)
    primary = "video" if kind in ("both", "video") else "audio"
    cuts = find_cuts(tl, primary, fps)
    if not cuts and kind == "both":
        primary, cuts = "audio", find_cuts(tl, "audio", fps)
    cut = nearest_cut(cuts, ph, fps)
    if cut["locked"]:
        raise SkillError(f"{primary} track {cut['track'] + 1} is locked")
    items, who = [], []
    if primary == "video" and kind in ("both", "video"):
        items.append({"kind": "video", "track": cut["track"], "clip": cut["a"]["index"], "atEnd": True,
                      "transition": vtrans, "seconds": 0, "who": _who(dict(cut["a"], trackType="video", track=cut["track"]))})
        who.append(vtrans)
    if kind in ("both", "audio"):
        for c in find_cuts(tl, "audio", fps):
            if abs(c["t"] - cut["t"]) <= 1.5 / fps and not c["locked"]:
                items.append({"kind": "audio", "track": c["track"], "clip": c["a"]["index"], "atEnd": True,
                              "transition": atrans, "seconds": 0,
                              "who": _who(dict(c["a"], trackType="audio", track=c["track"]))})
        if any(i["kind"] == "audio" for i in items):
            who.append(atrans)
    if not items:
        raise SkillError("no clips on this cut to put a transition on")
    # a centred transition needs frames on both clips: never longer than the shorter one
    short = min(int(round((cut["a"]["end"] - cut["a"]["start"]) * fps)), int(round((cut["b"]["end"] - cut["b"]["start"]) * fps)))
    n = max(1, min(n, short))
    for i in items:
        i["seconds"] = n / fps
    plan = {"keys": [], "trans": items, "skipped": [], "notes": []}
    _, tr_res = _execute(ctx, plan, label)
    return _report(plan, [], tr_res, "Added " + " + ".join(who) + " at " + fmt_time(cut["t"]),
                   f" over {fmt_len(n, fps)}", show_clips=False)


# ================================================================ commands: plain spoken phrases

_TARGET = r"(?:this|that|it|the clip|this clip|that clip|these|these clips|the clips|the selected clips?|selected clips?|the selection)"
_DUR = (r"(?:\s+(?:(?:over|for|in|by|with)\s+)?(?P<amount>{num})\s?(?:a\s+)?(?P<unit>seconds?|secs?|s|frames?)"
        r"(?:\s+long)?)?")
_ALL = r"(?:every|each|all(?: of)?(?: the)?)"
_END = r"(?: of the (?:sequence|video|timeline|edit|project))?"


@command("fades_edge",
         r"fade (?:" + _TARGET + r" )?(?P<edge>in|out)" + _DUR,
         r"fade (?P<edge>in|out) " + _TARGET + _DUR,
         r"add (?:a )?fade[- ]?(?P<edge>in|out)" + _DUR,
         r"fade (?:the )?(?P<what>audio|sound|video|picture) (?P<edge>in|out)" + _DUR,
         r"fade (?P<edge>in|out) (?:the )?(?P<what>audio|sound|video|picture)" + _DUR,
         r"(?P<what>audio|video) fade[- ](?P<edge>in|out)" + _DUR,
         examples=["fade this out", "fade out over 2 seconds", "fade it in over half a second", "add a fade out",
                   "fade the audio out", "fade in 12 frames"])
def fades_edge(ctx, edge="out", amount=None, unit=None, what=None):
    n = _frames(ctx, amount, unit)
    return _do_fade(ctx, targets(ctx, _what(what)), _edges(edge), n, n)["say"]


@command("fades_both",
         r"fade (?:" + _TARGET + r" )?in and (?:fade )?out" + _DUR,
         r"add (?:a )?fades?(?: in and out| both ways| on both ends)?" + _DUR,
         examples=["fade this in and out", "fade in and fade out over 1 second", "add fades"])
def fades_both(ctx, amount=None, unit=None):
    n = _frames(ctx, amount, unit)
    return _do_fade(ctx, targets(ctx), ["in", "out"], n, n)["say"]


@command("fades_to_black",
         r"fade (?:" + _TARGET + r" )?(?:to|into|out to) black" + _DUR,
         examples=["fade to black", "fade this to black over 2 seconds"])
def fades_to_black(ctx, amount=None, unit=None):
    n = _frames(ctx, amount, unit)
    return _do_fade(ctx, targets(ctx), ["out"], n, n)["say"]


@command("fades_from_black",
         r"(?:fade|dip) (?:" + _TARGET + r" )?(?:from|up from|in from) black" + _DUR,
         examples=["fade from black", "fade this in from black over 1 second"])
def fades_from_black(ctx, amount=None, unit=None):
    n = _frames(ctx, amount, unit)
    return _do_fade(ctx, targets(ctx), ["in"], n, n)["say"]


@command("fades_crossfade",
         r"cross ?fade(?: (?:here|at the cut|at the playhead|on the cut|the cut|between (?:these|the) clips))?" + _DUR,
         examples=["crossfade", "cross fade here", "crossfade the cut over half a second"])
def fades_crossfade(ctx, amount=None, unit=None):
    return _do_cut(ctx, "both", amount, unit)["say"]


@command("fades_audio_crossfade",
         r"audio cross ?fade(?: here| at the cut)?" + _DUR,
         r"cross ?fade (?:the )?audio(?: here| at the cut)?" + _DUR,
         examples=["audio crossfade here", "crossfade the audio here", "crossfade the audio over 10 frames"])
def fades_audio_crossfade(ctx, amount=None, unit=None):
    return _do_cut(ctx, "audio", amount, unit, default=0.5, label="Audio crossfade")["say"]


@command("fades_music_out",
         r"fade (?:out )?(?:the )?(?:background )?(?:music|song|soundtrack|bgm|score)(?: out)?"
         r"(?: at the end" + _END + r")?" + _DUR,
         examples=["fade the music out", "fade out the music at the end", "fade the soundtrack out at the end of the video",
                   "fade out the music over 5 seconds"])
def fades_music_out_cmd(ctx, amount=None, unit=None):
    return _music_out(ctx, _frames(ctx, amount, unit, default=3.0))["say"]


@command("fades_end",
         r"fade (?:everything |it all |all of it )?out at the end" + _END + _DUR,
         r"fade to black at the end" + _END + _DUR,
         r"fade (?:out )?the (?:ending|end)(?: out)?" + _END + _DUR,
         r"end (?:the (?:video|sequence) )?with a fade(?: out| to black)?" + _DUR,
         examples=["fade to black at the end", "fade out the ending", "fade everything out at the end over 3 seconds"])
def fades_end_cmd(ctx, amount=None, unit=None):
    n = _frames(ctx, amount, unit, default=2.0)
    return _do_fade(ctx, end_rows(ctx), ["out"], n, n, label="Fade out the ending")["say"]


@command("fades_track",
         r"fade " + _ALL + r" clips? on (?P<track>{track})(?: (?P<edge>in and out|in|out))?" + _DUR,
         r"fade (?P<edge>in and out|in|out) " + _ALL + r" clips? on (?P<track>{track})" + _DUR,
         r"add fades to " + _ALL + r" clips? on (?P<track>{track})" + _DUR,
         examples=["fade every clip on v1", "fade all the clips on a2 out", "fade in every clip on video 2 over 10 frames"])
def fades_track_cmd(ctx, track="v1", edge="in and out", amount=None, unit=None):
    n = _frames(ctx, amount, unit, default=0.5)
    return _do_fade(ctx, track_rows(ctx, track), _edges(edge), n, n, label="Fade clips on a track")["say"]


@command("fades_remove",
         r"(?:remove|clear|delete|take off) (?:the |all |those )?fades?"
         r"(?: (?:from|on|off) " + _TARGET + r")?",
         r"(?:remove|clear|delete|take off) (?:the )?fade[- ](?P<edge>in|out)(?: (?:from|on|off) " + _TARGET + r")?",
         r"unfade (?:this|it|that)",
         examples=["remove the fades", "remove the fade out", "clear fades from this clip"])
def fades_remove_cmd(ctx, edge="both"):
    return _remove(ctx, targets(ctx), _edges(edge))["say"]


# ================================================================ operations used by commands and tools

def _music_out(ctx, n: int, track_idx: int | None = None, curve=None) -> dict:
    tl, fps = ctx.timeline(), ctx.fps
    t, why = music_track(tl, track_idx)
    clips = [c for c in t["clips"] if c.get("enabled", True)]
    last = max(clips, key=lambda c: c["end"])
    row = dict(last, track=t["index"], trackType="audio", locked=bool(t.get("locked")), trackName=t.get("name", ""))
    res = _do_fade(ctx, [row], ["out"], 0, n, curve, label="Fade out the music")
    gap = sequence_end(tl) - last["end"]
    where = f"A{t['index'] + 1}" + (f" ({t['name']})" if t.get("name") and t["name"] != f"A{t['index'] + 1}" else "")
    res["say"] = res["say"].replace("Faded out 1 audio clip", f"Faded out the music on {where}", 1)
    if why != "the track you named" and why != "a track named like music":
        res["say"] += f" I picked {where} as {why}; say 'fade out audio track 1' for another."
    if gap > 0.5:
        res["say"] += f" That clip ends {gap:.1f} s before the end of the sequence."
    return res


def _remove(ctx, rows: list[dict], edges: list[str]) -> dict:
    fps = ctx.fps
    _approve(ctx, rows, "Remove fades")
    rows = [r for r in rows if not r.get("locked") and r.get("enabled", True)]
    if not rows:
        raise SkillError("those clips are locked or disabled")
    spec = {"timeBase": "source", "tol": round(0.51 / fps, 6),
            "items": [{"kind": r["trackType"], "track": r["track"], "clip": r["index"], "edges": edges} for r in rows]}
    with ctx.group("Remove fades"):
        data = ctx.change("nimbusFadesRemove", {"specJson": json.dumps(spec)}, undo_steps=0, timeout=60)
        results = data.get("results", [])
        ctx.steps += sum(1 for r in results if r.get("changed"))
    removed = sum(1 for r in results if r.get("found"))
    bad = [r for r in results if not r.get("ok") or not r.get("verified")]
    if bad and not removed:
        raise SkillError("couldn't remove the fades: " + str(bad[0].get("error") or "unknown error"))
    if not removed:
        return {"say": "No fades found on " + ("that clip." if len(rows) == 1 else "those clips."), "changed": 0}
    msg = f"Removed {_edge_word(edges)} fades from {removed} clip{'s' if removed != 1 else ''}."
    if bad:
        msg += f" {len(bad)} could not be confirmed ({bad[0].get('error')})."
    return {"say": msg, "changed": removed}


# ================================================================ tools: what the AI can ask for

@tool("fades_apply",
      "Fade clips in and/or out: video opacity and audio volume keyframes (or Premiere transitions). Targets the selected "
      "clips, the clip under the playhead, a whole track, every clip, or the clips at the end of the sequence. "
      "A video clip's linked audio fades with it. Frame-exact, verified.",
      {"edge": "in|out|both", "seconds": "fade length in seconds (default 1)", "frames": "fade length in frames (beats seconds)",
       "scope": "selected (default; else the clip at the playhead)|track|sequence|end",
       "track": "for scope=track: V1, A2, ...", "what": "both|video|audio",
       "curve": "linear|smooth|power (default linear for video, smooth for audio)",
       "style": "auto (keyframes)|transition (Dip to Black / Constant Power transitions)",
       "video_transition": "name when style=transition, default Dip to Black",
       "audio_transition": "name when style=transition, default Constant Power"},
      keywords=["fade", "fade in", "fade out", "dip to black", "opacity", "volume", "fade to black", "ease", "fades"])
def fades_apply(ctx, edge="out", seconds=None, frames=None, scope="selected", track=None, what="both", curve=None,
                style="auto", video_transition="Dip to Black", audio_transition="Constant Power"):
    w, scope = _what(what), str(scope or "selected").lower()
    edges = _edges(edge)
    n = _frames(ctx, seconds=seconds, frames=frames, default=0.5 if scope in ("track", "sequence") else
               (2.0 if scope == "end" else 1.0))
    if scope == "track":
        if not track:
            raise SkillError("which track? say V1, A2, ...")
        rows = track_rows(ctx, str(track), w)
    elif scope == "sequence":
        tl = ctx.timeline()
        rows = [r for k in ("video", "audio") if w in ("both", k) for r in _rows(tl, k)]
    elif scope == "end":
        rows = end_rows(ctx, w)
    elif scope in ("selected", "playhead"):
        rows = targets(ctx, w)
    else:
        raise SkillError(f"scope must be selected, track, sequence or end, not {scope!r}")
    return _do_fade(ctx, rows, edges, n, n, curve, str(style or "auto").lower(), str(video_transition),
                    str(audio_transition))


@tool("fades_crossfade",
      "Add a crossfade at the cut nearest the playhead (within 2 s): a video transition and an audio crossfade at the same "
      "cut. Use video_transition 'Dip to Black' for a dip to black.",
      {"kind": "both|video|audio", "seconds": "length in seconds (default 1; 0.5 for audio only)", "frames": "length in frames",
       "video_transition": "default Cross Dissolve", "audio_transition": "Constant Power|Constant Gain|Exponential Fade"},
      keywords=["crossfade", "cross dissolve", "dissolve", "transition", "dip to black", "cut", "audio crossfade"])
def fades_crossfade_tool(ctx, kind="both", seconds=None, frames=None, video_transition="Cross Dissolve",
                         audio_transition="Constant Power"):
    k = _what(kind)
    return _do_cut(ctx, k, seconds=seconds, frames=frames, default=0.5 if k == "audio" else 1.0,
                   vtrans=str(video_transition), atrans=str(audio_transition))


@tool("fades_music_out",
      "Fade the music out at the end of the sequence: finds the music track (named music/song/bgm, else the audio "
      "track with the longest clip) and fades its last clip over the given time.",
      {"seconds": "fade length in seconds (default 3)", "frames": "length in frames", "track": "optional audio track, e.g. A2",
       "curve": "linear|smooth|power (default smooth)"},
      keywords=["music", "fade out", "end", "outro", "soundtrack", "song", "background music"])
def fades_music_out_tool(ctx, seconds=None, frames=None, track=None, curve=None):
    idx = None
    if track:
        tr = parse_track(str(track))
        if not tr or tr[0] != "audio":
            raise SkillError("the music is on an audio track: say A1, A2, ...")
        idx = tr[1]
    return _music_out(ctx, _frames(ctx, seconds=seconds, frames=frames, default=3.0), idx, curve)


@tool("fades_remove",
      "Remove the fade-in/fade-out keyframes Nimbus (or you) added at clip edges and put the clip back to its normal level. "
      "Only edge ramps are touched; other keyframes stay.",
      {"edge": "in|out|both", "scope": "selected (default; else the clip at the playhead)|track|sequence",
       "track": "for scope=track: V1, A2, ...", "what": "both|video|audio"},
      keywords=["remove fade", "clear fade", "unfade", "reset opacity", "reset volume"])
def fades_remove_tool(ctx, edge="both", scope="selected", track=None, what="both"):
    w, scope = _what(what), str(scope or "selected").lower()
    if scope == "track":
        if not track:
            raise SkillError("which track? say V1, A2, ...")
        rows = track_rows(ctx, str(track), w)
    elif scope == "sequence":
        tl = ctx.timeline()
        rows = [r for k in ("video", "audio") if w in ("both", k) for r in _rows(tl, k)]
    else:
        rows = targets(ctx, w)
    return _remove(ctx, rows, _edges(edge))
