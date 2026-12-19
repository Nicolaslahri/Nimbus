"""J-cuts and L-cuts: let dialogue audio lead or trail the picture edit, frame-exact, with handle checks.

  J-cut  the INCOMING audio starts N frames BEFORE its picture ("hear the next person before you see them").
  L-cut  the OUTGOING audio runs N frames AFTER the picture cut ("keep hearing them over the next shot").

How it works
  * A cut is a spot where one video clip ends and the next one starts (butted). "Dialogue" audio at a cut is the
    audio clip linked to that video clip (same media / same name), or the tracks you name (a1, a2).
  * J: the incoming audio clip moves its start N frames earlier (its in point moves too, so the sound stays in sync).
    L: the outgoing audio clip moves its end N frames later (its out point moves too).
  * Handles: a J-cut needs N frames of source before the audio's in point; an L-cut needs N frames after its out
    point. Short of handles -> that clip is skipped and the reason is said.
  * Overlaps: audio clips cannot overlap on one track. If the neighbouring clip on the SAME track is in the way
    (typical when both speakers share A1) its edge is rolled back by N frames, so the audio edit moves with no
    gap and no overlap. A clip that would be swallowed completely stops the edit. Audio on OTHER tracks is left alone.
  * Everything is planned in plain Python (class Plan, unit-tested without Premiere), then written in ONE bridge call
    (nimbusJlcutsApply in host/nimbus/jlcuts.jsx) which checks first, verifies after, and puts everything back
    if Premiere does not end up exactly where the plan says.
  * One cut at the playhead runs at once. Many cuts (every cut / selected / in-out range) ask first.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .core import NeedsApproval, SkillError, command, num, tool
from .core import track as parse_track

DEFAULT_SECONDS = 0.5        # when no amount is given
MAX_SECONDS = 30.0
NEAR_FRAMES = 1              # video end and next start within this many frames still count as one cut
FIND_SECONDS = 2.0           # how far from the playhead "here" looks for a cut
MIN_LEFT = 1                 # a shortened neighbour keeps at least this many frames
SHOW = 6                     # how many skipped items we spell out


# ================================================================ small pure helpers

def fr(fps: float, seconds: float) -> int:
    return int(round(seconds * fps + 1e-9))


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def timecode(frames: int, fps: float) -> str:
    base = max(1, int(round(fps)))
    s, f = divmod(max(0, frames), base)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def amount_text(frames: int, fps: float) -> str:
    if frames >= fps:
        return f"{plural(frames, 'frame')} ({round(frames / fps, 2):g} s)"
    return plural(frames, "frame")


def kind_of(word: str | None) -> str:
    w = (word or "").strip().lower()
    if w in ("j", "jay", "jcut", "j-cut"):
        return "j"
    if w in ("l", "el", "lcut", "l-cut"):
        return "l"
    raise SkillError("kind must be j (incoming audio early) or l (outgoing audio late)")


def to_frames(fps: float, n=None, unit: str | None = None, frames=None, seconds=None) -> int:
    """Any way of saying an amount -> whole frames (>= 1). Nothing given -> half a second."""
    if frames is not None and num(frames) is not None:
        v = num(frames)
        out = int(round(v))
        if v <= 0 or abs(v - out) > 0.01:
            raise SkillError("frames must be a whole number above zero")
    elif seconds is not None and num(seconds) is not None:
        out = int(round(num(seconds) * fps))
    elif n is not None and num(n) is not None:
        v = num(n)
        u = (unit or "frames").lower()
        if u.startswith("fr"):
            out = int(round(v))
            if abs(v - out) > 0.01:
                raise SkillError("frames must be a whole number")
        elif u.startswith(("ms", "milli")):
            out = int(round(v * fps / 1000))
        else:
            out = int(round(v * fps))
    else:
        out = int(round(DEFAULT_SECONDS * fps))
    if out < 1:
        raise SkillError("that is less than one frame")
    if out > MAX_SECONDS * fps:
        raise SkillError(f"{MAX_SECONDS:g} seconds is the most a J or L cut can lead or trail")
    return out


def parse_tracks(spec) -> set[int]:
    """'a1', 'a1 and a2', 'audio 2', '1, 2', [0, 1], 3 -> zero-based audio track indexes."""
    if spec is None or spec == "":
        return set()
    if isinstance(spec, int):
        return {spec - 1} if spec > 0 else set()
    parts = list(spec) if isinstance(spec, (list, tuple)) else re.split(r"\s*(?:,|\+|&|\band\b)\s*", str(spec).lower().strip())
    out: set[int] = set()
    for p in parts:
        if isinstance(p, int):
            out.add(p - 1)
            continue
        p = str(p).strip()
        if not p:
            continue
        if p.isdigit():
            out.add(int(p) - 1)
            continue
        t = parse_track(p)
        if not t or t[0] != "audio":
            raise SkillError(f"'{p}' is not an audio track: say a1, a2 ...")
        out.add(t[1])
    return {i for i in out if i >= 0}


# ================================================================ the timeline model

def _clip_row(c: dict, track_index: int, fps: float) -> dict:
    sp = c.get("speed") or 1.0
    try:
        sp = float(sp)
    except (TypeError, ValueError):
        sp = 1.0
    if abs(sp) > 10:           # Premiere sometimes reports percent
        sp /= 100.0
    return {"track": track_index, "index": c.get("index", 0), "name": c.get("name") or "clip",
            "start": float(c["start"]), "end": float(c["end"]),
            "inPoint": float(c.get("inPoint") or 0.0), "outPoint": float(c.get("outPoint") or 0.0),
            "rate": sp if sp > 0 else 1.0, "media": c.get("mediaPath") or "", "node": c.get("nodeId") or "",
            "enabled": c.get("enabled", True), "selected": bool(c.get("selected"))}


def linked(a: dict, v: dict) -> bool:
    """Is audio clip a the sound of video clip v? Same project item, same file, or same name."""
    if a["node"] and a["node"] == v["node"]:
        return True
    if a["media"] and a["media"] == v["media"]:
        return True
    return bool(a["name"]) and a["name"] == v["name"]


@dataclass
class Cut:
    frame: int
    vin: list = field(default_factory=list)      # video clips starting here (on tracks that have a cut here)
    vout: list = field(default_factory=list)     # video clips ending here


def find_cuts(tl: dict) -> list[Cut]:
    """Every picture cut: a video clip ends and the next one on the same track starts (within a frame)."""
    fps = float(tl.get("fps") or 30)
    cuts: dict[int, Cut] = {}
    for t in tl["tracks"]["video"]:
        rows = sorted((_clip_row(c, t["index"], fps) for c in t["clips"] if c.get("enabled", True)), key=lambda r: r["start"])
        for a, b in zip(rows, rows[1:]):
            ea, sb = fr(fps, a["end"]), fr(fps, b["start"])
            if abs(ea - sb) <= NEAR_FRAMES:
                cut = cuts.setdefault(sb, Cut(sb))
                cut.vout.append(a)
                cut.vin.append(b)
    return [cuts[k] for k in sorted(cuts)]


def nearest_cut(cuts: list[Cut], frame: int, fps: float, max_seconds: float = FIND_SECONDS) -> Cut | None:
    best = None
    for c in cuts:
        d = abs(c.frame - frame)
        if d <= max_seconds * fps and (best is None or d < abs(best.frame - frame)):
            best = c
    return best


def pick_cuts(tl: dict, cuts: list[Cut], scope: str) -> list[Cut]:
    """scope all | selected | range -> the cuts to work on."""
    fps = float(tl.get("fps") or 30)
    scope = (scope or "all").lower()
    if scope in ("all", "every", "everything", "sequence"):
        return cuts
    if scope in ("selected", "selection"):
        edges = set()
        for kind in ("video", "audio"):
            for t in tl["tracks"][kind]:
                for c in t["clips"]:
                    if c.get("selected"):
                        edges.add(fr(fps, c["start"]))
                        edges.add(fr(fps, c["end"]))
        got = [c for c in cuts if any(abs(c.frame - e) <= NEAR_FRAMES for e in edges)]
        if not edges:
            raise SkillError("select the clips first, or say every cut")
        return got
    if scope in ("range", "inout", "in/out", "in to out"):
        a, b = float(tl.get("inPoint") or 0), float(tl.get("outPoint") or 0)
        whole = a <= 0.001 and abs(b - float(tl.get("seconds") or 0)) < 0.05
        if b <= a + 1e-6 or whole:
            raise SkillError("set in and out points first (I and O), or say every cut")
        fa, fb = fr(fps, a), fr(fps, b)
        return [c for c in cuts if fa <= c.frame <= fb]
    raise SkillError("scope is all, selected or range")


# ================================================================ the plan: pure timeline maths

class Plan:
    """A scratch copy of the audio tracks plus the list of clip changes needed. Every operation updates the copy, so
    the next cut in a batch sees the result of the one before it."""

    def __init__(self, tl: dict):
        self.fps = float(tl.get("fps") or 30)
        self.tracks = []
        for t in tl["tracks"]["audio"]:
            rows = sorted((_clip_row(c, t["index"], self.fps) for c in t["clips"]), key=lambda r: r["start"])
            self.tracks.append({"index": t["index"], "name": t.get("name") or f"A{t['index'] + 1}",
                                "locked": bool(t.get("locked")), "muted": bool(t.get("muted")), "clips": rows})
        self.changes: list[dict] = []
        self._touched: set = set()

    # ---- reading
    def label(self, ti: int) -> str:
        return self.tracks[ti]["name"]

    def pos(self, ti: int, index: int) -> int:
        """Position in the sorted list of the clip Premiere calls `index`."""
        for p, c in enumerate(self.tracks[ti]["clips"]):
            if c["index"] == index:
                return p
        raise SkillError("clip not found")

    def sf(self, c) -> int:
        return fr(self.fps, c["start"])

    def ef(self, c) -> int:
        return fr(self.fps, c["end"])

    # ---- recording a change
    def _record(self, c: dict, was: dict, tail: dict | None = None) -> None:
        key = (c["track"], c["index"])
        self.changes.append({"kind": "audio", "track": c["track"], "index": c["index"], "name": c["name"],
                             "fresh": key not in self._touched, "was": was,
                             "to": {k: c[k] for k in ("start", "end", "inPoint", "outPoint")}})
        self._touched.add(key)

    @staticmethod
    def _snap(c: dict) -> dict:
        return {k: c[k] for k in ("start", "end", "inPoint", "outPoint")}

    def writes(self) -> int:
        return sum(sum(1 for f in ch["to"] if abs(ch["to"][f] - ch["was"][f]) > 1e-6) for ch in self.changes)

    # ---- J: incoming audio earlier
    def pull_earlier(self, ti: int, p: int, n: int) -> dict:
        """Move the start of clip p on audio track ti n frames earlier. Returns {ok, why?, shrunk}."""
        fps = self.fps
        clips = self.tracks[ti]["clips"]
        b = clips[p]
        head = int(b["inPoint"] * fps / b["rate"] + 1e-4)
        if head < n:
            return {"ok": False, "why": f"'{b['name']}' has only {plural(head, 'frame')} of source before its start"
                                        f" (needs {n}); use a shorter lead"}
        new_s = self.sf(b) - n
        if new_s < 0:
            return {"ok": False, "why": f"'{b['name']}' would start before the beginning of the sequence"}
        victims = []
        j = p - 1
        while j >= 0 and self.ef(clips[j]) > new_s:
            v = clips[j]
            if self.ef(v) > self.sf(b) + NEAR_FRAMES:
                return {"ok": False, "why": f"'{v['name']}' overlaps '{b['name']}' on {self.label(ti)}"}
            if new_s - self.sf(v) < MIN_LEFT:
                return {"ok": False, "why": f"it would run over all of '{v['name']}' on {self.label(ti)}"
                                            f" (only {plural(max(0, self.sf(b) - self.sf(v)), 'frame')} long)"}
            victims.append(v)
            j -= 1
        shrunk = []
        for v in victims:                                  # shrink the neighbour first so nothing overlaps
            was = self._snap(v)
            new_end = new_s / fps
            v["outPoint"] -= (v["end"] - new_end) * v["rate"]
            v["end"] = new_end
            self._record(v, was)
            shrunk.append(v["name"])
        was = self._snap(b)
        b["start"] = new_s / fps
        b["inPoint"] -= n / fps * b["rate"]
        self._record(b, was)
        return {"ok": True, "shrunk": shrunk}

    # ---- L: outgoing audio later
    def push_later(self, ti: int, p: int, n: int, tail: int | None) -> dict:
        """Move the end of clip p on audio track ti n frames later. tail = frames of source left after it (None = unknown)."""
        fps = self.fps
        clips = self.tracks[ti]["clips"]
        a = clips[p]
        if tail is not None and tail < n:
            return {"ok": False, "why": f"'{a['name']}' has only {plural(tail, 'frame')} of source after its end"
                                        f" (needs {n}); use a shorter tail"}
        new_e = self.ef(a) + n
        victims = []
        j = p + 1
        while j < len(clips) and self.sf(clips[j]) < new_e:
            v = clips[j]
            if self.sf(v) < self.ef(a) - NEAR_FRAMES:
                return {"ok": False, "why": f"'{v['name']}' overlaps '{a['name']}' on {self.label(ti)}"}
            if self.ef(v) - new_e < MIN_LEFT:
                return {"ok": False, "why": f"it would run over all of '{v['name']}' on {self.label(ti)}"
                                            f" (only {plural(max(0, self.ef(v) - self.sf(v)), 'frame')} long)"}
            victims.append(v)
            j += 1
        shrunk = []
        for v in victims:
            was = self._snap(v)
            new_start = new_e / fps
            v["inPoint"] += (new_start - v["start"]) * v["rate"]
            v["start"] = new_start
            self._record(v, was)
            shrunk.append(v["name"])
        was = self._snap(a)
        a["end"] = new_e / fps
        a["outPoint"] += n / fps * a["rate"]
        self._record(a, was)
        return {"ok": True, "shrunk": shrunk}


# ---- which audio clips a cut moves

def targets_for(plan: Plan, cut: Cut, kind: str, tracks: set[int]) -> tuple[list[tuple[int, int]], list[str]]:
    """-> ([(audio track index, position)], [reasons nothing was found / skipped]). Explicit tracks win; otherwise the
    audio linked to the incoming (J) or outgoing (L) video clips."""
    want = cut.vin if kind == "j" else cut.vout
    found, why = [], []
    for ti, t in enumerate(plan.tracks):
        if tracks and t["index"] not in tracks:
            continue
        for p, c in enumerate(t["clips"]):
            edge = plan.sf(c) if kind == "j" else plan.ef(c)
            if abs(edge - cut.frame) > NEAR_FRAMES or not c["enabled"]:
                continue
            if not tracks and not any(linked(c, v) for v in want):
                continue
            if t["locked"]:
                why.append(f"{t['name']} is locked")
            elif t["muted"] and not tracks:
                why.append(f"{t['name']} is muted")
            else:
                found.append((ti, p))
    for t in tracks:
        if t >= len(plan.tracks):
            why.append(f"there is no audio track A{t + 1}")
    return found, why


def explain_missing(plan: Plan, cut: Cut, kind: str, tracks: set[int]) -> str:
    side = "starts" if kind == "j" else "ends"
    if tracks:
        names = ", ".join(f"A{t + 1}" for t in sorted(tracks))
        return f"no audio clip {side} at the cut on {names}"
    return f"no dialogue audio {side} at the cut (name the track, for example a1)"


# ================================================================ planning one request

@dataclass
class Result:
    plan: Plan
    n: int
    kind: str
    done: list[dict] = field(default_factory=list)      # {cut, track, name, shrunk}
    skipped: list[dict] = field(default_factory=list)   # {cut, why}
    cuts: list[Cut] = field(default_factory=list)


def collect(plan: Plan, cuts: list[Cut], kind: str, tracks: set[int]):
    """All (cut, ti, pos) the request wants, plus skip reasons for cuts that have none."""
    todo, skipped = [], []
    for cut in cuts:
        found, why = targets_for(plan, cut, kind, tracks)
        for ti, p in found:
            todo.append((cut, ti, p))
        if not found:
            skipped.append({"cut": cut.frame, "why": "; ".join(why) if why else explain_missing(plan, cut, kind, tracks)})
        else:
            for w in why:
                skipped.append({"cut": cut.frame, "why": w})
    return todo, skipped


def make_plan(tl: dict, cuts: list[Cut], kind: str, n: int, tracks: set[int], tails: dict | None = None,
              todo=None, skipped=None) -> Result:
    """Plan every cut. tails: {(track index, clip index): frames of source after the clip} for L-cuts (missing = unknown)."""
    plan = Plan(tl)
    res = Result(plan, n, kind, cuts=cuts)
    if todo is None:
        todo, skipped = collect(plan, cuts, kind, tracks)
    res.skipped = list(skipped or [])
    # clips are resolved by (track, index) so positions stay right after neighbours change
    for cut, ti, p in todo:
        clip = plan.tracks[ti]["clips"][p]
        key = (clip["track"], clip["index"])
        if kind == "j":
            r = plan.pull_earlier(ti, plan.pos(ti, key[1]), n)
        else:
            tail = (tails or {}).get(key)
            if isinstance(tail, str):                    # an error from the host
                res.skipped.append({"cut": cut.frame, "why": f"'{clip['name']}': {tail}"})
                continue
            r = plan.push_later(ti, plan.pos(ti, key[1]), n, tail)
        if r["ok"]:
            res.done.append({"cut": cut.frame, "track": plan.label(ti), "name": clip["name"], "shrunk": r["shrunk"],
                             "tracki": ti})
        else:
            res.skipped.append({"cut": cut.frame, "why": f"{plan.label(ti)}: {r['why']}"})
    return res


# ================================================================ wording

def _skips(res: Result) -> str:
    fps = res.plan.fps
    seen, parts = set(), []
    for s in res.skipped:
        line = f"at {timecode(s['cut'], fps)}: {s['why']}"
        if line not in seen:
            seen.add(line)
            parts.append(line)
    if not parts:
        return ""
    shown = parts[:SHOW] + ([f"and {len(parts) - SHOW} more"] if len(parts) > SHOW else [])
    return "Skipped " + "; ".join(shown) + "."


def say(res: Result, verified: bool = True) -> str:
    fps, n = res.plan.fps, res.n
    name = "J-cut" if res.kind == "j" else "L-cut"
    amount = amount_text(n, fps)
    cuts_done = sorted({d["cut"] for d in res.done})
    if len(cuts_done) == 1:
        c = cuts_done[0]
        bits = ", ".join(f"{d['track']} '{d['name']}'" for d in res.done)
        if res.kind == "j":
            head = f"J-cut at {timecode(c, fps)}: the incoming audio ({bits}) now starts {amount} before the picture cut."
        else:
            head = f"L-cut at {timecode(c, fps)}: the outgoing audio ({bits}) now runs {amount} past the picture cut."
    else:
        head = (f"Made {plural(len(cuts_done), name)} of {amount} on {plural(len(res.done), 'audio clip')}"
                f" (first at {timecode(cuts_done[0], fps)}, last at {timecode(cuts_done[-1], fps)}).")
    shrunk = sorted({f"{d['track']} '{s}'" for d in res.done for s in d["shrunk"]})
    extra = ""
    if shrunk:
        side = "previous" if res.kind == "j" else "next"
        extra = f" Rolled back the {side} clip on the same track to make room: {', '.join(shrunk[:SHOW])}" \
                + (" and more" if len(shrunk) > SHOW else "") + "."
    tail = _skips(res)
    return " ".join(x for x in (head + extra, "Verified." if verified else "", tail) if x)


def say_preview(res: Result) -> list[str]:
    fps = res.plan.fps
    lines = [f"{timecode(d['cut'], fps)}  {d['track']} '{d['name']}'" +
             (f"  (rolls back {', '.join(d['shrunk'])})" if d["shrunk"] else "") for d in res.done]
    return lines


# ================================================================ talking to Premiere

def _fetch_tails(ctx, plan: Plan, todo) -> dict:
    """Frames of source after each outgoing audio clip (one bridge call). Errors come back as the error text."""
    refs, keys = [], []
    for _cut, ti, p in todo:
        c = plan.tracks[ti]["clips"][p]
        k = (c["track"], c["index"])
        if k not in keys:
            keys.append(k)
            refs.append({"track": k[0], "index": k[1]})
    if not refs:
        return {}
    r = ctx.pp("nimbusJlcutsHandles", {"refsJson": json.dumps(refs)})
    out: dict = {}
    for k, h in zip(keys, r.get("handles", [])):
        out[k] = h["error"] if h.get("error") else h.get("tail")
    return out


def _prepare(ctx, kind: str, n: int, scope: str, tracks: set[int], at: float | None):
    """Plan the request. Returns (Result, label)."""
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    if not tl["tracks"]["audio"]:
        raise SkillError("there are no audio tracks in this sequence")
    all_cuts = find_cuts(tl)
    if not all_cuts:
        raise SkillError("there are no picture cuts in this sequence")
    if scope == "here":
        ph = fr(fps, at if at is not None else float(tl.get("playhead") or 0))
        cut = nearest_cut(all_cuts, ph, fps)
        if not cut:
            raise SkillError("no cut within two seconds of the playhead: move the playhead next to a cut")
        cuts = [cut]
    else:
        cuts = pick_cuts(tl, all_cuts, scope)
        if not cuts:
            raise SkillError("no cuts in that part of the timeline")
    plan = Plan(tl)
    todo, skipped = collect(plan, cuts, kind, tracks)
    tails = _fetch_tails(ctx, plan, todo) if kind == "l" and todo else {}
    res = make_plan(tl, cuts, kind, n, tracks, tails, todo, skipped)
    return res


def _commit(ctx, res: Result) -> dict:
    plan = res.plan
    label = "J-cut" if res.kind == "j" else "L-cut"
    payload = json.dumps({"fps": plan.fps, "changes": plan.changes})
    touched = len({(c["track"], c["index"]) for c in plan.changes})
    with ctx.group(label):
        r = ctx.change("nimbusJlcutsApply", {"planJson": payload}, undo_steps=plan.writes(), timeout=60)
    if not r or not r.get("verified") or r.get("applied") != touched:
        raise SkillError(f"Premiere did not confirm the {label}; check the timeline (undo if it looks wrong)")
    return r


def run(ctx, kind: str, n: int, scope: str = "here", tracks: set[int] | None = None, at: float | None = None) -> str:
    kind = kind_of(kind)
    tracks = tracks or set()
    res = _prepare(ctx, kind, n, scope, tracks, at)
    if not res.done:
        why = _skips(res) or "nothing could be moved"
        raise SkillError(f"No {'J' if kind == 'j' else 'L'}-cut made. {why}")
    if scope != "here" and len(res.cuts) > 1 and not ctx.approved:
        label = "J-cuts" if kind == "j" else "L-cuts"
        raise NeedsApproval(
            f"Make {plural(len({d['cut'] for d in res.done}), label[:-1])} of {amount_text(n, res.plan.fps)} "
            f"on {plural(len(res.done), 'audio clip')} ({scope})",
            say_preview(res)[:40] + ([_skips(res)] if res.skipped else []) + ["You can undo it as one step."])
    _commit(ctx, res)
    return say(res)


def preview(ctx, kind: str, n: int, scope: str = "here", tracks: set[int] | None = None, at: float | None = None) -> str:
    """Read-only: what would happen."""
    kind = kind_of(kind)
    res = _prepare(ctx, kind, n, scope, tracks or set(), at)
    fps = res.plan.fps
    word = "J-cut" if kind == "j" else "L-cut"
    if not res.done:
        return f"No {word} possible. {_skips(res)}".strip()
    lines = say_preview(res)
    out = f"{word} of {amount_text(n, fps)} would move {plural(len(res.done), 'audio clip')} at {plural(len({d['cut'] for d in res.done}), 'cut')}:\n"
    out += "\n".join(lines[:20]) + (f"\n... and {len(lines) - 20} more" if len(lines) > 20 else "")
    sk = _skips(res)
    return out + (("\n" + sk) if sk else "")


# ================================================================ instant commands

_UNIT = r"(?:frames?|seconds?|secs?|milliseconds?|ms)"
_AMT = rf"(?: (?:by |of |for |with |to )?(?P<n>{{num}})(?: (?:a|of a))? (?P<unit>{_UNIT}))?"
_ON = r"(?: (?:on|for) (?P<trk>{track}))?"
_HERE = r"(?: (?:here|this|it|at the playhead|at playhead|at this cut|on this cut))?"
_J = r"(?:j|jay)[ -]?cut"
_L = r"(?:l|el)[ -]?cut"
_MAKE = r"(?:(?:make|do|add|give me|put|create|apply) )?(?:(?:this|it|that|the cut) )?(?:(?:an?|the) )?"


@command("jlcuts_j",
         rf"{_MAKE}{_J}{_HERE}{_ON}{_AMT}",
         rf"{_MAKE}{_J}{_AMT}{_ON}{_HERE}",
         r"(?:pull|bring|start) (?:the )?(?:next|incoming) audio (?:in )?(?:early|earlier|up|forward|sooner)" + _ON + _AMT,
         examples=["j cut", "make this a j cut", "j cut 10 frames", "add a j-cut of half a second on a1"])
def jlcuts_j(ctx, n=None, unit=None, trk=None):
    """J-cut at the cut under the playhead."""
    return run(ctx, "j", to_frames(ctx.fps, n, unit), "here", parse_tracks(trk))


@command("jlcuts_l",
         rf"{_MAKE}{_L}{_HERE}{_ON}{_AMT}",
         rf"{_MAKE}{_L}{_AMT}{_ON}{_HERE}",
         r"(?:let|keep|make) (?:the )?(?:last|previous|outgoing|current) audio (?:run|play|carry|go|continue|stay)(?: on)? (?:over|past|longer|on)(?: the cut| the next shot)?" + _ON + _AMT,
         examples=["l cut", "make this an l cut", "l cut 1 second", "do an l-cut for 12 frames on a2"])
def jlcuts_l(ctx, n=None, unit=None, trk=None):
    """L-cut at the cut under the playhead."""
    return run(ctx, "l", to_frames(ctx.fps, n, unit), "here", parse_tracks(trk))


_SCOPE = r"(?P<scope>every|all|each|all the|every single|the selected|selected)"
_CUTS = r"(?:cuts?|edits?)"


def _scope_word(w: str | None) -> str:
    return "selected" if w and "selected" in w else "all"


@command("jlcuts_all",
         rf"{_MAKE}{_SCOPE} {_CUTS} (?:an? |into )?(?P<kind>j|jay|l|el)[ -]?cuts?{_ON}{_AMT}",
         rf"(?:(?:make|do|add|apply) )?(?P<kind>j|jay|l|el)[ -]?cuts? (?:on |to |at |for )?{_SCOPE} {_CUTS}{_ON}{_AMT}",
         rf"(?:(?:make|do|add|apply) )?(?P<kind>j|jay|l|el)[ -]?cuts? (?:on |to |at |for )?(?:the )?(?P<scope2>in and out|in to out|range|marked range) {_CUTS}?{_ON}{_AMT}",
         examples=["make every cut a j cut", "make all cuts l cuts 10 frames", "j cut every cut by half a second",
                   "l cut the selected cuts", "j cut all cuts on a1"])
def jlcuts_all(ctx, kind, scope=None, scope2=None, n=None, unit=None, trk=None):
    """J or L cuts on many cuts (asks first)."""
    sc = "range" if scope2 else _scope_word(scope)
    k = kind_of(kind)
    return run(ctx, k, to_frames(ctx.fps, n, unit), sc, parse_tracks(trk))


# ================================================================ AI tools

@tool("jlcuts_apply",
      "Make J-cuts or L-cuts. J: incoming audio starts earlier than its picture. L: outgoing audio runs later than "
      "the next shot starts. Checks source handles and neighbouring clips, rolls a same-track neighbour back to make "
      "room, verifies, one undo group. scope 'here' (the cut nearest the playhead) runs at once; 'all', 'selected' "
      "or 'range' (in/out) ask the user first.",
      {"kind": "j|l", "frames": "whole frames to lead/trail (or use seconds); default half a second",
       "seconds": "number, alternative to frames", "scope": "here|all|selected|range (default here)",
       "tracks": "audio tracks to move, e.g. 'a1' or 'a1,a2' (default: the audio linked to the video at the cut)",
       "at": "seconds: use the cut nearest this time instead of the playhead (scope here)"},
      keywords=["j cut", "l cut", "split edit", "audio lead", "audio overlap", "dialogue", "pre-lap", "pull audio early",
                "extend audio past cut"])
def jlcuts_apply(ctx, kind="j", frames=None, seconds=None, scope="here", tracks=None, at=None):
    k = kind_of(kind)
    n = to_frames(ctx.fps, None, None, frames, seconds)
    return run(ctx, k, n, str(scope or "here").lower(), parse_tracks(tracks), num(at))


@tool("jlcuts_preview",
      "Dry run of jlcuts_apply: which audio clips would move at which cuts, and what would be skipped and why. Changes nothing.",
      {"kind": "j|l", "frames": "whole frames (or seconds)", "seconds": "number", "scope": "here|all|selected|range",
       "tracks": "audio tracks, e.g. 'a1,a2'", "at": "seconds"},
      keywords=["j cut", "l cut", "split edit", "check handles"])
def jlcuts_preview(ctx, kind="j", frames=None, seconds=None, scope="here", tracks=None, at=None):
    k = kind_of(kind)
    n = to_frames(ctx.fps, None, None, frames, seconds)
    return preview(ctx, k, n, str(scope or "here").lower(), parse_tracks(tracks), num(at))
