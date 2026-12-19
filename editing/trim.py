"""Trim skill: frame-exact edge trims, extend to playhead, roll, slip and slide in Premiere.

Everything is planned in plain Python on a copy of the timeline snapshot (class Plan: pure, unit-tested without
Premiere), then written in ONE bridge call by nimbusTrimApply (host/nimbus/trim.jsx), which checks the plan first,
verifies it after, and puts everything back if Premiere does not end up exactly where the plan says.

Words used
  trim    make the clip shorter at one edge.   extend  make it longer.
  ripple  later clips move to keep the timeline gapless (trim) or make room (extend); linked audio/video moves too.
  roll    move a cut between two touching clips: one gets shorter, the other longer, nothing else moves.
  slip    same clip, same place, different part of the source (in/out points move).
  slide   the clip moves; its neighbours grow/shrink around it, so the total length stays the same.

Defaults: trims ripple (a gap after a trim is rarely wanted), extends do not (pushing everything is rarely wanted).
Say "without ripple" / "ripple" to flip either.
"""
from __future__ import annotations

import copy
import json
import re

from .core import NeedsApproval, SkillError, command, num, tool

KINDS = ("video", "audio")
ASK_ABOVE = 8                 # trimming more clips than this at once asks first
EDGE_WORDS = {"start": "start", "head": "start", "beginning": "start", "front": "start", "first": "start",
              "end": "end", "tail": "end", "last": "end", "back": "end"}
MINUS_WORDS = ("left", "earlier", "back", "backward", "backwards", "before")
PLUS_WORDS = ("right", "later", "forward", "forwards", "ahead", "after")


# ================================================================ small pure helpers

def fr(fps: float, seconds: float) -> int:
    """Seconds -> whole frames."""
    return int(round(seconds * fps + 1e-9))


def rate_of(clip: dict) -> float:
    """Playback speed as a plain ratio (Premiere sometimes reports percent)."""
    try:
        r = float(clip.get("speed") or 1.0)
    except (TypeError, ValueError):
        return 1.0
    if abs(r) > 10:
        r /= 100.0
    return r if r > 0 else 1.0


def timecode(frames: int, fps: float) -> str:
    base = max(1, int(round(fps)))
    s, f = divmod(max(0, frames), base)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}:{f:02d}"


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def amount_text(frames: int, fps: float) -> str:
    """'10 frames' or '45 frames (1.5 s)' once it is a second or more."""
    frames = abs(frames)
    if frames >= fps:
        return f"{plural(frames, 'frame')} ({round(frames / fps, 2):g} s)"
    return plural(frames, "frame")


def to_frames(fps: float, n, unit: str | None = "frames") -> int:
    """'10' + 'frames' or '1.5' + 'seconds' -> whole frames (at least 1)."""
    v = num(n)
    if v is None or v <= 0:
        raise SkillError("say how many frames or seconds")
    unit = (unit or "frames").lower()
    if unit.startswith("fr"):
        out = int(round(v))
        if abs(v - out) > 0.01:
            raise SkillError("frames must be a whole number")
    elif unit.startswith(("ms", "milli")):
        out = int(round(v * fps / 1000))
    else:
        out = int(round(v * fps))
    if out < 1:
        raise SkillError("that is less than one frame")
    return out


def sign_of(word: str | None, default: int = 1, allow_sides: bool = True) -> int:
    w = (word or "").lower().strip()
    if not w:
        return default
    if w in ("left", "right") and not allow_sides:
        raise SkillError("a slip shifts the source, so say earlier or later (not left or right)")
    if w in MINUS_WORDS:
        return -1
    if w in PLUS_WORDS:
        return 1
    raise SkillError(f"I do not know which way {word!r} is")


def edge_of(word: str | None) -> str | None:
    if not word:
        return None
    e = EDGE_WORDS.get(word.lower().strip())
    if not e:
        raise SkillError("the edge is start or end")
    return e


# ================================================================ the plan: pure timeline maths

class Plan:
    """A scratch copy of the timeline plus the list of clip changes needed. Clips are keyed (kind, track, index).
    Every operation updates the copy, so a second operation in the same request sees the first one's result."""

    def __init__(self, tl: dict):
        self.fps = float(tl.get("fps") or 30)
        self.tracks = copy.deepcopy(tl["tracks"])
        self.changes: list[dict] = []
        self.notes: list[str] = []
        self._touched: set = set()

    # ---- reading the copy
    def row(self, k):
        return self.tracks[k[0]][k[1]]["clips"][k[2]]

    def track(self, k):
        return self.tracks[k[0]][k[1]]

    def sf(self, k) -> int:
        return fr(self.fps, self.row(k)["start"])

    def ef(self, k) -> int:
        return fr(self.fps, self.row(k)["end"])

    def name(self, k) -> str:
        return self.row(k).get("name") or "clip"

    def label(self, k) -> str:
        return self.track(k).get("name") or f"{k[0][0].upper()}{k[1] + 1}"

    def neighbor(self, k, side: int):
        i = k[2] + side
        clips = self.track(k)["clips"]
        return (k[0], k[1], i) if 0 <= i < len(clips) else None

    def butted(self, a, b) -> bool:
        return a is not None and b is not None and self.ef(a) == self.sf(b)

    def group(self, k, linked: bool = True):
        """The clip plus its linked partners (same media and same place on other tracks). Returns (keys, skipped
        track names). Raises when the clip's own track is locked."""
        if self.track(k).get("locked"):
            raise SkillError(f"{self.label(k)} is locked")
        keys, skipped = [k], []
        if not linked:
            return keys, skipped
        c = self.row(k)
        want_s, want_e = self.sf(k), self.ef(k)
        media = c.get("nodeId") or c.get("mediaPath")
        kinds = ("audio",) if k[0] == "video" else ("video", "audio")
        for kind in kinds:
            for ti, tr in enumerate(self.tracks[kind]):
                for ci, o in enumerate(tr["clips"]):
                    ok = (kind, ti, ci)
                    if ok == k or (kind == k[0] and ti == k[1]):
                        continue
                    if media and media == (o.get("nodeId") or o.get("mediaPath")) \
                            and self.sf(ok) == want_s and self.ef(ok) == want_e:
                        if tr.get("locked"):
                            skipped.append(tr.get("name") or f"{kind[0].upper()}{ti + 1}")
                        else:
                            keys.append(ok)
        return keys, skipped

    # ---- recording changes
    def put(self, k, start: int | None = None, end: int | None = None, inp: float | None = None, out: float | None = None):
        c = self.row(k)
        was = {f: c[f] for f in ("start", "end", "inPoint", "outPoint")}
        to = dict(was)
        if start is not None:
            to["start"] = start / self.fps
        if end is not None:
            to["end"] = end / self.fps
        if inp is not None:
            to["inPoint"] = inp
        if out is not None:
            to["outPoint"] = out
        if all(abs(to[f] - was[f]) < 1e-6 for f in to):
            return
        self.changes.append({"kind": k[0], "track": k[1], "index": k[2], "name": self.name(k),
                             "fresh": k not in self._touched, "was": was, "to": to})
        self._touched.add(k)
        c.update(to)

    def writes(self) -> int:
        """How many Premiere property writes (= undo steps) the plan makes."""
        return sum(sum(1 for f in ch["to"] if abs(ch["to"][f] - ch["was"][f]) > 1e-6) for ch in self.changes)

    def source_head(self, k) -> int:
        """Whole frames of source in front of the clip's in point."""
        c = self.row(k)
        return max(0, int(c["inPoint"] * self.fps / rate_of(c) + 1e-4))

    # ---- trim / extend one edge
    def trim_edge(self, k, edge: str, d: int, ripple: bool = True, linked: bool = True, sync: str = "all",
                  extra=()) -> dict:
        """Change the clip's duration by d frames (negative = shorter) at 'start' or 'end'.
        ripple: the start stays where it is, later clips move by d. Not ripple: the edge itself moves."""
        if d == 0:
            raise SkillError("that is zero frames")
        keys, skipped = self.group(k, linked)
        for e in extra:                      # stacked clips trimmed at the same edge, with their own linked partners
            for x in self.group(e, linked)[0]:
                if x not in keys:
                    keys.append(x)
        dur = self.ef(k) - self.sf(k)
        if d < 0 and -d >= dur:
            raise SkillError(f"'{self.name(k)}' is only {plural(dur, 'frame')} long")
        edit_at = self.ef(k)                       # where later clips begin (before this change)
        jobs = []
        for m in keys:
            c = self.row(m)
            sf, ef = self.sf(m), self.ef(m)
            shift_src = d / self.fps * rate_of(c)
            if d < 0 and -d >= ef - sf:
                raise SkillError(f"'{self.name(m)}' on {self.label(m)} is only {plural(ef - sf, 'frame')} long")
            if edge == "end":
                to = {"end": ef + d, "out": c["outPoint"] + shift_src}
                if d > 0 and not ripple:
                    self._room(m, +1, d, "the next clip")
            else:
                new_in = c["inPoint"] - shift_src
                if new_in < -1e-6:
                    raise SkillError(f"'{self.name(m)}' has only {plural(self.source_head(m), 'frame')} of source before its start")
                to = {"end": ef + d, "inp": max(0.0, new_in)} if ripple else {"start": sf - d, "inp": max(0.0, new_in)}
                if d > 0 and not ripple:
                    self._room(m, -1, d, "the previous clip")
            jobs.append((m, to))

        shifts, locked_skipped = [], []
        if ripple:
            shifts, locked_skipped = self._ripple_set(keys, edit_at, d, sync)
        order = [(m, to) for m, to in jobs]
        if d > 0:      # open room first, from the far end, then lengthen
            for s in sorted(shifts, key=lambda x: -self.sf(x)):
                self.put(s, start=self.sf(s) + d, end=self.ef(s) + d)
            for m, to in order:
                self.put(m, **to)
        else:          # shorten first, then close up from the near end
            for m, to in order:
                self.put(m, **to)
            for s in sorted(shifts, key=lambda x: self.sf(x)):
                self.put(s, start=self.sf(s) + d, end=self.ef(s) + d)
        return {"op": "trim", "name": self.name(k), "edge": edge, "d": d, "ripple": ripple, "shifted": len(shifts),
                "partners": len(keys) - 1, "skipped": skipped + locked_skipped, "clips": len(keys)}

    def _room(self, m, side: int, d: int, what: str):
        nb = self.neighbor(m, side)
        if nb is None:
            return
        room = (self.sf(nb) - self.ef(m)) if side > 0 else (self.sf(m) - self.ef(nb))
        if room < d:
            raise SkillError(f"only {plural(max(0, room), 'frame')} of room before {what} on {self.label(m)} "
                             f"('{self.name(nb)}'): ripple it, roll the cut, or trim less")

    def _ripple_set(self, keys, edit_at: int, d: int, sync: str):
        """Clips that must move by d: everything starting at/after the edit on every unlocked track (or just the
        trimmed clips' tracks with sync='track'). Raises when a clip runs across the edit and would be cut."""
        group = set(keys)
        own = {(k[0], k[1]) for k in keys}
        shrink = max(0, -d)
        shifts, locked_skipped = [], []
        for kind in KINDS:
            for ti, tr in enumerate(self.tracks[kind]):
                if sync == "track" and (kind, ti) not in own:
                    continue
                label = tr.get("name") or f"{kind[0].upper()}{ti + 1}"
                for ci, c in enumerate(tr["clips"]):
                    k = (kind, ti, ci)
                    if k in group:
                        continue
                    s, e = fr(self.fps, c["start"]), fr(self.fps, c["end"])
                    if s >= edit_at:
                        if tr.get("locked"):
                            if label not in locked_skipped:
                                locked_skipped.append(label)
                        else:
                            shifts.append(k)
                    elif e > edit_at - shrink and not tr.get("locked"):
                        raise SkillError(f"'{c.get('name') or 'a clip'}' on {label} runs across the edit, so rippling would cut it: "
                                         f"lock {label}, trim without ripple, or ripple only this track")
        return shifts, locked_skipped

    # ---- roll
    def roll(self, a, b, d: int, linked: bool = True) -> dict:
        """Move the cut between a (before) and b (after) by d frames (positive = later)."""
        if d == 0:
            raise SkillError("that is zero frames")
        if not self.butted(a, b):
            raise SkillError(f"'{self.name(a)}' and '{self.name(b)}' do not touch, so there is no cut to roll")
        ga, sk_a = self.group(a, linked)
        gb, _ = self.group(b, linked)
        pairs = [(a, b)]
        for ka in ga[1:]:
            kb = next((x for x in gb[1:] if (x[0], x[1]) == (ka[0], ka[1]) and self.butted(ka, x)), None)
            if kb:
                pairs.append((ka, kb))
        jobs_a, jobs_b = [], []
        for ka, kb in pairs:
            ca, cb = self.row(ka), self.row(kb)
            if self.ef(ka) - self.sf(ka) + d < 1:
                raise SkillError(f"rolling {amount_text(d, self.fps)} would swallow '{self.name(ka)}'")
            if self.ef(kb) - self.sf(kb) - d < 1:
                raise SkillError(f"rolling {amount_text(d, self.fps)} would swallow '{self.name(kb)}'")
            new_in = cb["inPoint"] + d / self.fps * rate_of(cb)
            if new_in < -1e-6:
                raise SkillError(f"'{self.name(kb)}' has only {plural(self.source_head(kb), 'frame')} of source before its start")
            jobs_a.append((ka, {"end": self.ef(ka) + d, "out": ca["outPoint"] + d / self.fps * rate_of(ca)}))
            jobs_b.append((kb, {"start": self.sf(kb) + d, "inp": max(0.0, new_in)}))
        first, second = (jobs_b, jobs_a) if d > 0 else (jobs_a, jobs_b)
        for k, to in first + second:
            self.put(k, **to)
        return {"op": "roll", "name": self.name(a), "other": self.name(b), "d": d, "partners": len(pairs) - 1,
                "at": self.sf(b), "skipped": sk_a}

    # ---- slip
    def slip(self, k, d: int, linked: bool = True) -> dict:
        """Show d frames later (positive) or earlier (negative) source in the same place."""
        if d == 0:
            raise SkillError("that is zero frames")
        keys, skipped = self.group(k, linked)
        jobs = []
        for m in keys:
            c = self.row(m)
            shift = d / self.fps * rate_of(c)
            if c["inPoint"] + shift < -1e-6:
                raise SkillError(f"'{self.name(m)}' has only {plural(self.source_head(m), 'frame')} of source before its start")
            jobs.append((m, {"inp": c["inPoint"] + shift, "out": c["outPoint"] + shift}))
        for m, to in jobs:
            self.put(m, **to)
        return {"op": "slip", "name": self.name(k), "d": d, "partners": len(keys) - 1, "skipped": skipped}

    # ---- slide
    def slide(self, k, d: int, linked: bool = True) -> dict:
        """Move the clip d frames (positive = later); the clips either side give and take."""
        if d == 0:
            raise SkillError("that is zero frames")
        keys, skipped = self.group(k, linked)
        jobs = []
        for m in keys:
            prev, nxt = self.neighbor(m, -1), self.neighbor(m, +1)
            if not (prev and nxt and self.butted(prev, m) and self.butted(m, nxt)):
                if m == k:
                    raise SkillError(f"slide needs a clip touching both sides of '{self.name(k)}'")
                continue
            if d > 0 and self.ef(nxt) - self.sf(nxt) - d < 1:
                raise SkillError(f"sliding {amount_text(d, self.fps)} would swallow '{self.name(nxt)}'")
            if d < 0 and self.ef(prev) - self.sf(prev) + d < 1:
                raise SkillError(f"sliding {amount_text(d, self.fps)} would swallow '{self.name(prev)}'")
            cn, cp = self.row(nxt), self.row(prev)
            new_in = cn["inPoint"] + d / self.fps * rate_of(cn)
            if new_in < -1e-6:
                raise SkillError(f"'{self.name(nxt)}' has only {plural(self.source_head(nxt), 'frame')} of source before its start")
            jobs.append((m, prev, nxt, {"start": self.sf(m) + d, "end": self.ef(m) + d},
                         {"end": self.ef(prev) + d, "out": cp["outPoint"] + d / self.fps * rate_of(cp)},
                         {"start": self.sf(nxt) + d, "inp": max(0.0, new_in)}))
        if d > 0:       # shrink the next clip first, move the clip, then lengthen the previous one
            for j in jobs:
                self.put(j[2], **j[5])
            for j in jobs:
                self.put(j[0], **j[3])
            for j in jobs:
                self.put(j[1], **j[4])
        else:
            for j in jobs:
                self.put(j[1], **j[4])
            for j in jobs:
                self.put(j[0], **j[3])
            for j in jobs:
                self.put(j[2], **j[5])
        return {"op": "slide", "name": self.name(k), "d": d, "partners": len(jobs) - 1, "skipped": skipped,
                "before": self.name(self.neighbor(k, -1)), "after": self.name(self.neighbor(k, +1))}


# ================================================================ finding what "this" means

def _keys(plan: Plan, targets: list[dict], linked: bool) -> list[tuple]:
    """Target clips as keys, earliest first, with linked partners that were also selected folded in."""
    keys, seen = [], set()
    for t in sorted(targets, key=lambda c: (c["start"], c["track"])):
        k = (t["trackType"], t["track"], t["index"])
        if k in seen:
            continue
        keys.append(k)
        if linked:
            seen.update(plan.group(k, True)[0])
    return keys


def _targets(ctx, inside: int | None = None) -> list[dict]:
    """Selected clips (video first, else audio), else the clip under the playhead. inside: playhead frame that the
    clips must contain (strictly) for playhead trims."""
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    sel = ctx.selected("video") or ctx.selected("audio")
    if sel:
        if inside is None:
            return sel
        hit = [c for c in sel if fr(fps, c["start"]) < inside < fr(fps, c["end"])]
        if not hit:
            raise SkillError("the playhead is not inside the selected clip: use extend to playhead, or move the playhead")
        return hit
    c = ctx.clip_at(tl["playhead"], "video") or ctx.clip_at(tl["playhead"], "audio")
    if not c:
        raise SkillError("select a clip or put the playhead over one")
    return [c]


def _check_many(ctx, n: int, what: str, plan: Plan, keys):
    if n > ASK_ABOVE and not ctx.approved:
        raise NeedsApproval(f"{what} on {n} clips", [plan.name(k) for k in keys])


def _commit(ctx, plan: Plan, label: str) -> dict:
    """One bridge call applies the whole plan; the host verifies and rolls back on any mismatch."""
    if not plan.changes:
        raise SkillError("nothing to change: the clips are already there")
    payload = json.dumps({"fps": plan.fps, "changes": plan.changes})
    with ctx.group(label):
        r = ctx.change("nimbusTrimApply", {"planJson": payload}, undo_steps=plan.writes(), timeout=60)
    if not r or not r.get("verified") or r.get("applied") != len(plan.changes):
        raise SkillError("Premiere did not confirm the trim; check the timeline (undo if it looks wrong)")
    return r


# ================================================================ wording

def _extras(info: dict) -> str:
    bits = []
    if info.get("partners"):
        bits.append("with its linked clip" if info["partners"] == 1 else f"with {info['partners']} linked clips")
    if info.get("skipped"):
        bits.append("left locked " + ", ".join(info["skipped"]) + " alone")
    return (" (" + ", ".join(bits) + ")") if bits else ""


def say_trim(infos: list[dict], fps: float, to_playhead: bool = False) -> str:
    if len(infos) == 1:
        i = infos[0]
        amt = amount_text(i["d"], fps)
        where = "the " + i["edge"] + " of '" + i["name"] + "'"
        if i["d"] < 0:
            head = f"Trimmed {amt} off {where}"
        else:
            head = f"Extended {where} by {amt}"
        if to_playhead:
            head += " to the playhead"
        if i["ripple"]:
            tail = f"rippled, {plural(i['shifted'], 'later clip')} moved" if i["shifted"] else "rippled, nothing after it to move"
        else:
            tail = "no ripple" + (f", left a {amount_text(i['d'], fps)} gap" if i["d"] < 0 else "")
        return f"{head} ({tail}){_extras(i)}"
    n = sum(i["clips"] for i in infos)
    verb = "Trimmed" if infos[0]["d"] < 0 else "Extended"
    rip = "rippled" if infos[0]["ripple"] else "no ripple"
    return f"{verb} {plural(n, 'clip')} at the {infos[0]['edge']} ({rip}), {amount_text(infos[0]['d'], fps)}" + \
        (" each" if len({i['d'] for i in infos}) == 1 else "")


def say_roll(infos, fps) -> str:
    if len(infos) == 1:
        i = infos[0]
        way = "later" if i["d"] > 0 else "earlier"
        return f"Rolled the cut between '{i['name']}' and '{i['other']}' {amount_text(i['d'], fps)} {way} (now at {timecode(i['at'], fps)}){_extras(i)}"
    return f"Rolled {plural(len(infos), 'cut')} {amount_text(infos[0]['d'], fps)} {'later' if infos[0]['d'] > 0 else 'earlier'}"


def say_slip(infos, fps) -> str:
    way = "later" if infos[0]["d"] > 0 else "earlier"
    if len(infos) == 1:
        return f"Slipped '{infos[0]['name']}' {amount_text(infos[0]['d'], fps)}: it now shows source {way}, same place and length{_extras(infos[0])}"
    return f"Slipped {plural(len(infos), 'clip')} {amount_text(infos[0]['d'], fps)} {way}, same places and lengths"


def say_slide(infos, fps) -> str:
    way = "later" if infos[0]["d"] > 0 else "earlier"
    if len(infos) == 1:
        i = infos[0]
        return (f"Slid '{i['name']}' {amount_text(i['d'], fps)} {way}; '{i['before']}' and '{i['after']}' gave and took, "
                f"total length unchanged{_extras(i)}")
    return f"Slid {plural(len(infos), 'clip')} {amount_text(infos[0]['d'], fps)} {way}, total length unchanged"


# ================================================================ operations (shared by commands and tools)

def op_trim_edges(ctx, label: str, decide, ripple: bool, linked: bool, sync: str, inside: int | None = None,
                  roll_neighbors: bool = False, to_playhead: bool = False) -> str:
    """decide(plan, key) -> (edge, d). Clips ending/starting at the same frame with the same change trim together
    (so stacked tracks ripple once)."""
    tl = ctx.timeline()
    plan = Plan(tl)
    keys = _keys(plan, _targets(ctx, inside), linked)
    _check_many(ctx, len(keys), label, plan, keys)
    jobs: dict = {}
    for k in keys:
        edge, d = decide(plan, k)
        at = plan.ef(k) if edge == "end" else plan.sf(k)
        jobs.setdefault((edge, at, plan.sf(k), plan.ef(k), d) if not roll_neighbors else (edge, at, plan.sf(k), plan.ef(k), d, k), []).append(k)
    infos = []
    for (edge, _at, _s, _e, d, *_), group in jobs.items():
        k = group[0]
        nb = plan.neighbor(k, +1 if edge == "end" else -1)
        if roll_neighbors and not ripple and d > 0 and nb and (plan.butted(k, nb) if edge == "end" else plan.butted(nb, k)):
            infos.append(plan.roll(k, nb, d, linked) if edge == "end" else plan.roll(nb, k, -d, linked))
            infos[-1]["op"] = "roll"
        else:
            infos.append(plan.trim_edge(k, edge, d, ripple, linked, sync, extra=group[1:]))
    _commit(ctx, plan, label)
    if all(i["op"] == "roll" for i in infos):
        return "Extended to the playhead by rolling: " + say_roll(infos, plan.fps)[7:]
    return say_trim([i for i in infos if i["op"] == "trim"], plan.fps, to_playhead)


def op_trim_to_playhead(ctx, edge: str | None = None, ripple: bool = True, linked: bool = True, sync: str = "all") -> str:
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    ph = fr(fps, tl["playhead"])

    def decide(plan, k):
        s, e = plan.sf(k), plan.ef(k)
        if not s < ph < e:
            raise SkillError(f"the playhead is on the edge of '{plan.name(k)}': nothing to trim" if ph in (s, e)
                             else f"the playhead is outside '{plan.name(k)}'")
        which = edge or ("start" if ph - s < e - ph else "end")
        return ("end", ph - e) if which == "end" else ("start", s - ph)
    return op_trim_edges(ctx, "Trim to playhead", decide, ripple, linked, sync, inside=ph, to_playhead=True)


def op_extend_to_playhead(ctx, edge: str | None = None, ripple: bool = False, linked: bool = True,
                          sync: str = "all", roll: bool = True) -> str:
    tl = ctx.timeline()
    fps = float(tl.get("fps") or 30)
    ph = fr(fps, tl["playhead"])

    def decide(plan, k):
        s, e = plan.sf(k), plan.ef(k)
        if s < ph < e:
            raise SkillError(f"the playhead is inside '{plan.name(k)}': use trim to the playhead")
        if ph == e or ph == s:
            raise SkillError(f"'{plan.name(k)}' already reaches the playhead")
        which = "end" if ph > e else "start"
        if edge and edge != which:
            raise SkillError(f"the playhead is {'after' if which == 'end' else 'before'} the clip, so only its {which} can extend to it")
        return (which, ph - e) if which == "end" else (which, s - ph)
    return op_trim_edges(ctx, "Extend to playhead", decide, ripple, linked, sync, roll_neighbors=roll, to_playhead=True)


def op_trim_frames(ctx, edge: str, frames: int, extend: bool = False, ripple: bool | None = None, linked: bool = True,
                   sync: str = "all") -> str:
    ripple = (not extend) if ripple is None else ripple
    d = frames if extend else -frames
    return op_trim_edges(ctx, ("Extend " if extend else "Trim ") + f"{edge} by {frames} frames",
                         lambda plan, k: (edge, d), ripple, linked, sync)


def _pick_edit(plan: Plan, k, ph: int, edge: str | None):
    """The cut to roll for a clip: its start (touching the previous clip) or its end (touching the next)."""
    prev, nxt = plan.neighbor(k, -1), plan.neighbor(k, +1)
    cands = []
    if nxt and plan.butted(k, nxt) and edge in (None, "end"):
        cands.append((abs(plan.ef(k) - ph), 0, (k, nxt)))
    if prev and plan.butted(prev, k) and edge in (None, "start"):
        cands.append((abs(plan.sf(k) - ph), 1, (prev, k)))
    if not cands:
        raise SkillError(f"'{plan.name(k)}' has no cut touching it to roll (gaps on both sides)" if edge is None
                         else f"'{plan.name(k)}' has no touching clip at its {edge}")
    return min(cands)[2]


def op_roll(ctx, frames: int, sign: int, edge: str | None = None, linked: bool = True) -> str:
    tl = ctx.timeline()
    plan = Plan(tl)
    ph = fr(plan.fps, tl["playhead"])
    keys = _keys(plan, _targets(ctx), linked)
    edits = []
    for k in keys:
        e = _pick_edit(plan, k, ph, edge)
        if e not in edits:
            edits.append(e)
    _check_many(ctx, len(edits), "Roll", plan, [e[0] for e in edits])
    infos = [plan.roll(a, b, sign * frames, linked) for a, b in edits]
    _commit(ctx, plan, "Roll edit")
    return say_roll(infos, plan.fps)


def op_slip(ctx, frames: int, sign: int, linked: bool = True) -> str:
    plan = Plan(ctx.timeline())
    keys = _keys(plan, _targets(ctx), linked)
    _check_many(ctx, len(keys), "Slip", plan, keys)
    infos = [plan.slip(k, sign * frames, linked) for k in keys]
    _commit(ctx, plan, "Slip")
    return say_slip(infos, plan.fps)


def op_slide(ctx, frames: int, sign: int, linked: bool = True) -> str:
    plan = Plan(ctx.timeline())
    keys = _keys(plan, _targets(ctx), linked)
    _check_many(ctx, len(keys), "Slide", plan, keys)
    infos = [plan.slide(k, sign * frames, linked) for k in keys]
    _commit(ctx, plan, "Slide")
    return say_slide(infos, plan.fps)


def op_handles(ctx, linked: bool = True) -> str:
    """Read-only: frames of source left before and after each target clip."""
    plan = Plan(ctx.timeline())
    keys = _keys(plan, _targets(ctx), linked)
    r = ctx.pp("nimbusTrimHandles", {"refsJson": json.dumps([{"kind": k[0], "track": k[1], "index": k[2]} for k in keys])})
    lines = []
    for k, h in zip(keys, r.get("handles", [])):
        if h.get("error"):
            lines.append(f"'{plan.name(k)}': {h['error']}")
            continue
        tail = "unknown (Premiere does not report the source length)" if h.get("tail") is None else plural(h["tail"], "frame")
        lines.append(f"'{plan.name(k)}': {plural(h['head'], 'frame')} before the start, {tail} after the end")
    return "\n".join(lines) if lines else "No clips to check"


# ================================================================ instant commands

_UNIT = r"(?:frames?|seconds?|secs?|milliseconds?|ms)"
_EDGE = r"(?:start|head|beginning|front|end|tail)"
_THIS = r"(?:this|it|that|the clip|this clip|the selected clip)"
_NORIP = r"(?P<nr> (?:without (?:a )?ripple|with no ripple|no ripple|non[- ]ripple|without rippling|leaving a gap))"


def _rip(rip, nr, default: bool) -> bool:
    if nr:
        return False
    if rip:
        return True
    return default


@command("trim_playhead",
         rf"(?P<rip>ripple )?trim(?: {_THIS})?(?: the (?P<edge>{_EDGE}))?(?: back| up| down)? to(?: the)? playhead{_NORIP}?",
         rf"(?P<rip>ripple )?trim {_THIS} here{_NORIP}?",
         examples=["trim to the playhead", "ripple trim this to the playhead", "trim the start to the playhead",
                   "trim the end to the playhead without ripple"])
def trim_playhead_cmd(ctx, rip=None, edge=None, nr=None):
    return op_trim_to_playhead(ctx, edge_of(edge), _rip(rip, nr, True))


@command("trim_off",
         rf"(?P<rip>ripple )?(?:trim|shave|take|chop)(?: off)? (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT}) (?:off|from|of)(?: the)? (?P<edge>{_EDGE})(?: of (?:this|the) clip| of it)?{_NORIP}?",
         rf"(?P<rip>ripple )?trim(?: off)? the (?P<edge>first|last) (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})(?: off)?(?: of (?:this|the) clip| of it)?{_NORIP}?",
         examples=["trim 10 frames off the start", "trim 2 seconds off the end", "shave five frames off the end",
                   "take 3 frames off the head", "ripple trim 10 frames off the end", "trim the last half a second"])
def trim_off_cmd(ctx, n=None, unit=None, edge=None, rip=None, nr=None):
    frames = to_frames(ctx.fps, n, unit)
    return op_trim_frames(ctx, edge_of(edge), frames, extend=False, ripple=_rip(rip, nr, True))


@command("trim_extend",
         rf"(?P<rip>ripple )?(?:extend|lengthen)(?: the)?(?: (?P<edge>{_EDGE}))?(?: of (?:this|the) clip| of it)?(?: {_THIS})? by (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT}){_NORIP}?",
         rf"(?P<rip>ripple )?add (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT}) (?:to|onto|at)(?: the)? (?P<edge>{_EDGE})(?: of (?:this|the) clip| of it)?{_NORIP}?",
         examples=["extend the end by 10 frames", "extend this by 2 seconds", "add 5 frames to the start",
                   "ripple extend the tail by a second"])
def trim_extend_cmd(ctx, n=None, unit=None, edge=None, rip=None, nr=None):
    frames = to_frames(ctx.fps, n, unit)
    return op_trim_frames(ctx, edge_of(edge) or "end", frames, extend=True, ripple=_rip(rip, nr, False))


@command("trim_extend_playhead",
         rf"(?P<rip>ripple )?(?:extend|stretch)(?: (?:{_THIS}|the edit|the edit point|the cut))?(?: (?:the )?(?P<edge>{_EDGE}))? to(?: the)? playhead",
         examples=["extend this to the playhead", "extend the edit to the playhead", "extend the start to the playhead"])
def trim_extend_playhead_cmd(ctx, rip=None, edge=None):
    return op_extend_to_playhead(ctx, edge_of(edge), ripple=bool(rip))


_DIR = r"(?:left|right|earlier|later|back|backward|backwards|forward|forwards|ahead)"


@command("trim_roll",
         rf"roll(?: the| this)? (?:edit|cut)(?: point)? (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})(?: (?P<dir>{_DIR}))?",
         rf"roll(?: the| this)? (?:edit|cut)(?: point)? (?P<dir>{_DIR}) (?:by )?(?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})",
         examples=["roll the edit 3 frames left", "roll this cut 5 frames later", "roll the edit right 2 frames"])
def trim_roll_cmd(ctx, n=None, unit=None, dir=None):
    return op_roll(ctx, to_frames(ctx.fps, n, unit), sign_of(dir, 1))


_SRC = r"(?:earlier|later|back|backward|backwards|forward|forwards|ahead)"


@command("trim_slip",
         rf"slip(?: {_THIS})? (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})(?: (?P<dir>{_SRC}))?",
         rf"slip(?: {_THIS})? (?P<dir>{_SRC}) (?:by )?(?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})",
         examples=["slip this 10 frames later", "slip the clip back 5 frames", "slip 2 seconds earlier"])
def trim_slip_cmd(ctx, n=None, unit=None, dir=None):
    return op_slip(ctx, to_frames(ctx.fps, n, unit), sign_of(dir, 1, allow_sides=False))


@command("trim_slide",
         rf"slide(?: {_THIS})? (?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})(?: (?P<dir>{_DIR}))?",
         rf"slide(?: {_THIS})? (?P<dir>{_DIR}) (?:by )?(?P<n>{{num}})(?: a)? (?P<unit>{_UNIT})",
         examples=["slide this 5 frames right", "slide the clip left 10 frames", "slide this clip 2 frames later"])
def trim_slide_cmd(ctx, n=None, unit=None, dir=None):
    return op_slide(ctx, to_frames(ctx.fps, n, unit), sign_of(dir, 1))


@command("trim_handles",
         r"how much (?:handle|handles|footage|media|source) (?:do i have|is left)(?: on (?:this|the) clip)?",
         r"how many frames (?:of source |of handle )?(?:do i have|are left)(?: on (?:this|the) clip)?",
         r"do i have (?:any )?handles",
         examples=["how much handle do i have", "how many frames of source do i have", "how much footage is left on this clip"])
def trim_handles_cmd(ctx):
    return op_handles(ctx)


# ================================================================ tools for the AI

def _frames_arg(ctx, frames, seconds) -> int:
    if frames is not None and num(frames) is not None:
        return to_frames(ctx.fps, frames, "frames")
    if seconds is not None and num(seconds) is not None:
        return to_frames(ctx.fps, seconds, "seconds")
    raise SkillError("give frames or seconds")


def _sync(sync) -> str:
    s = str(sync or "all").lower()
    if s not in ("all", "track"):
        raise SkillError("sync is 'all' (every unlocked track) or 'track' (just the trimmed tracks)")
    return s


@tool("trim_edge",
      "Trim (make shorter) or extend (make longer) the start or end of the selected clips (or the clip under the playhead) "
      "by an exact number of frames. Ripple moves later clips (trim: closes the gap; extend: makes room); linked audio/video follows. "
      "Verified frame-exact and undoable as one step.",
      {"edge": "start|end", "action": "trim|extend (default trim)", "frames": "whole frames", "seconds": "alternative to frames",
       "ripple": "true|false (default: true for trim, false for extend)", "linked": "true|false move linked clips too (default true)",
       "sync": "all|track: ripple every unlocked track or only the trimmed tracks (default all)"},
      keywords=["trim", "shorten", "lengthen", "ripple", "frames", "head", "tail", "cut off"])
def trim_edge_tool(ctx, edge="end", action="trim", frames=None, seconds=None, ripple=None, linked=True, sync="all"):
    e = edge_of(edge)
    if not e:
        raise SkillError("the edge is start or end")
    extend = str(action).lower().startswith("ext")
    rp = None if ripple is None else str(ripple).lower() not in ("false", "0", "no")
    return op_trim_frames(ctx, e, _frames_arg(ctx, frames, seconds), extend, rp, _bool(linked), _sync(sync))


def _bool(v) -> bool:
    return str(v).lower() not in ("false", "0", "no", "none", "")


@tool("trim_to_playhead",
      "Trim the clip under the playhead (or the selected clips it is inside) so an edge lands exactly on the playhead. "
      "Default edge is the nearer one. Ripple (default) closes the gap and moves later clips.",
      {"edge": "start|end|nearest (default nearest)", "ripple": "true|false (default true)", "linked": "true|false (default true)",
       "sync": "all|track (default all)"},
      keywords=["trim", "playhead", "ripple trim", "cut off up to here", "shorten to here"])
def trim_to_playhead_tool(ctx, edge="nearest", ripple=True, linked=True, sync="all"):
    e = None if str(edge).lower() in ("nearest", "near", "auto", "none", "") else edge_of(edge)
    return op_trim_to_playhead(ctx, e, _bool(ripple), _bool(linked), _sync(sync))


@tool("trim_extend_to_playhead",
      "Extend the selected clip (or the clip nearest before/after the playhead) so its edge reaches the playhead. "
      "If a clip touches that edge, the cut is rolled (neighbour trimmed) unless roll=false or ripple=true.",
      {"edge": "start|end (default: whichever faces the playhead)", "ripple": "true|false (default false)",
       "roll": "true|false roll a touching neighbour (default true)", "linked": "true|false (default true)", "sync": "all|track"},
      keywords=["extend", "playhead", "extend edit", "stretch to here", "lengthen"])
def trim_extend_to_playhead_tool(ctx, edge=None, ripple=False, roll=True, linked=True, sync="all"):
    return op_extend_to_playhead(ctx, edge_of(edge), _bool(ripple), _bool(linked), _sync(sync), _bool(roll))


@tool("trim_roll",
      "Roll edit: move the cut between two touching clips by N frames (one gets shorter, the other longer, nothing else "
      "moves). Uses the cut nearest the playhead on the selected clip unless edge is given.",
      {"frames": "whole frames", "seconds": "alternative to frames", "direction": "later|earlier (also left|right)",
       "edge": "start|end of the selected clip (default: cut nearest the playhead)", "linked": "true|false (default true)"},
      keywords=["roll", "roll edit", "move cut", "move edit point"])
def trim_roll_tool(ctx, frames=None, seconds=None, direction="later", edge=None, linked=True):
    return op_roll(ctx, _frames_arg(ctx, frames, seconds), sign_of(direction, 1), edge_of(edge), _bool(linked))


@tool("trim_slip",
      "Slip: keep the clip's place and length but show different source. direction later = later footage, earlier = earlier footage.",
      {"frames": "whole frames", "seconds": "alternative to frames", "direction": "later|earlier", "linked": "true|false (default true)"},
      keywords=["slip", "slip edit", "change source in out", "shift footage"])
def trim_slip_tool(ctx, frames=None, seconds=None, direction="later", linked=True):
    return op_slip(ctx, _frames_arg(ctx, frames, seconds), sign_of(direction, 1, allow_sides=False), _bool(linked))


@tool("trim_slide",
      "Slide: move the clip N frames along the timeline between touching neighbours; the neighbours' cuts move with it, so the total length stays.",
      {"frames": "whole frames", "seconds": "alternative to frames", "direction": "later|earlier (also right|left)", "linked": "true|false (default true)"},
      keywords=["slide", "slide edit", "move between neighbours"])
def trim_slide_tool(ctx, frames=None, seconds=None, direction="later", linked=True):
    return op_slide(ctx, _frames_arg(ctx, frames, seconds), sign_of(direction, 1), _bool(linked))


@tool("trim_handles",
      "Read-only: how many frames of source are left before the start and after the end of the selected clip (room to extend, roll or slip).",
      {"linked": "true|false (default true)"},
      keywords=["handles", "handle", "source left", "room to extend", "how much footage"])
def trim_handles_tool(ctx, linked=True):
    return op_handles(ctx, _bool(linked))
