"""Ripple delete: take clips out and close the gap in ONE call, without rewriting every later clip.

"delete this and close the gap", "ripple delete this", "ripple delete selected", "remove this clip and pull everything up".
The clips are the selected ones, else the clip under the playhead. Linked audio/video (same media, same start and end)
goes with them. Every unlocked track ripples together (sync lock), so nothing drifts; a locked track that would fall out
of sync stops the edit with the reason, before anything is touched.

Premiere side (host/nimbus/02_ripple.jsx, nimbusRippleDelete) tries, best first:
  remove_ripple  trackItem.remove(true, true)         Premiere's own ripple (signature UNVERIFIED, proven by read-back)
  move           trackItem.move(Time) per later clip  one call each, in/out and transitions untouched (UNVERIFIED form)
  rewrite        start/end writes                     slow, can break transitions; the last rung
and reports which one it really used. Python plans, makes the one bridge call inside one ctx.group (one undo, one
snapshot), then reads the timeline back and compares every clip with the plan. No approval: it is a timeline edit.
"""
from __future__ import annotations

import json

from .core import SkillError, command, tool, track as parse_track

RUNGS = ("remove_ripple", "move", "rewrite")
METHOD_WORDS = {"remove_ripple": "Premiere's own ripple delete", "move": "clip moves (trackItem.move)",
                "rewrite": "the slow start/end rewrite"}


# ================================================================ model (seconds, as the timeline reports them)

def label(kind: str, index: int) -> str:
    return ("V" if kind == "video" else "A") + str(index + 1)


def _tol(fps: float) -> float:
    return 0.5 / max(fps, 1.0) + 0.001


def _rows(tl: dict) -> dict:
    """{(kind, trackIndex): {"locked", "clips": [{index, name, start, end, media}] sorted by start}}"""
    out = {}
    for kind in ("video", "audio"):
        for t in tl["tracks"].get(kind, []):
            clips = [{"index": c["index"], "name": c.get("name", ""), "start": float(c["start"]), "end": float(c["end"]),
                      "media": c.get("mediaPath") or "", "selected": bool(c.get("selected"))} for c in t["clips"]]
            out[(kind, t["index"])] = {"locked": bool(t.get("locked")), "clips": clips}
    return out


def _merge(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + 1e-4:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def _targets(ctx, target: str = "selected", clips=None) -> list[dict]:
    """The clips 'this' means: given clips, else the selection, else the clip under the playhead."""
    tl = ctx.timeline()
    rows = _rows(tl)
    if clips:
        out = []
        for spec in clips:
            tk = parse_track(str(spec.get("track", "")))
            if not tk or tk not in rows:
                raise SkillError(f"{spec.get('track')!r} is not a track in this sequence")
            c = next((c for c in rows[tk]["clips"] if c["index"] == int(spec.get("index", -1))), None)
            if not c:
                raise SkillError(f"{label(*tk)} has no clip number {spec.get('index')}")
            out.append(dict(c, kind=tk[0], track=tk[1]))
        return out
    sel = []
    if str(target) != "playhead":
        for (kind, ti), row in rows.items():
            sel += [dict(c, kind=kind, track=ti) for c in row["clips"] if c["selected"]]
    if sel:
        return sel
    ph = ctx.playhead()
    want = parse_track(str(target)) if str(target) not in ("selected", "playhead") else None
    for kind in ("video", "audio"):
        idx = sorted(k[1] for k in rows if k[0] == kind)
        for ti in (reversed(idx) if kind == "video" else idx):       # topmost video first
            if want and (kind, ti) != want:
                continue
            for c in rows[(kind, ti)]["clips"]:
                if c["start"] - 1e-6 <= ph < c["end"] - 1e-6:
                    return [dict(c, kind=kind, track=ti)]
    raise SkillError("select a clip or put the playhead over one")


def _add_linked(rows: dict, items: list[dict], fps: float) -> list[dict]:
    """Same media, same start and end on another track = the linked partner (audio of a video clip and back)."""
    tol = _tol(fps)
    have = {(i["kind"], i["track"], i["index"]) for i in items}
    out = list(items)
    for it in items:
        if not it["media"]:
            continue
        for (kind, ti), row in rows.items():
            if (kind, ti) == (it["kind"], it["track"]):
                continue
            for c in row["clips"]:
                key = (kind, ti, c["index"])
                if key not in have and c["media"] == it["media"] and abs(c["start"] - it["start"]) <= tol \
                        and abs(c["end"] - it["end"]) <= tol:
                    have.add(key)
                    out.append(dict(c, kind=kind, track=ti))
    return out


def build_plan(tl: dict, targets: list[dict], sync: bool = True, linked: bool = True) -> dict:
    """The bridge plan plus what to check afterwards. Raises SkillError with the reason when it cannot be done safely."""
    fps = float(tl.get("fps") or 30)
    tol = _tol(fps)
    rows = _rows(tl)
    items = _add_linked(rows, targets, fps) if linked else list(targets)
    if not items:
        raise SkillError("nothing to delete")
    for it in items:
        if rows[(it["kind"], it["track"])]["locked"]:
            raise SkillError(f"{label(it['kind'], it['track'])} is locked, so {it['name']} cannot be deleted; unlock it first")
    gone = {(i["kind"], i["track"], i["index"]) for i in items}
    removed = _merge([(i["start"], i["end"]) for i in items])
    scope = set(rows) if sync else {(i["kind"], i["track"]) for i in items}
    expect: dict = {}
    for key in sorted(scope, key=lambda k: (k[0] != "video", k[1])):
        row = rows[key]
        lab = label(*key)
        survivors = []
        for c in row["clips"]:
            if (key[0], key[1], c["index"]) in gone:
                continue
            for s, e in removed:
                if c["start"] < e - tol and c["end"] > s + tol:
                    if row["locked"]:
                        raise SkillError(f"{lab} is locked and {c['name']} on it is in the part being removed; unlock {lab} first")
                    raise SkillError(f"{c['name']} on {lab} overlaps the part being removed; select it too, or cut it "
                                     "first")
            shift = sum(e - s for s, e in removed if c["start"] >= e - tol)
            if shift and row["locked"]:
                raise SkillError(f"{lab} is locked and has clips after the cut ({c['name']}), so it would drift out of sync; "
                                 f"unlock {lab} or ripple only this track")
            survivors.append({"name": c["name"], "start": c["start"], "want": c["start"] - shift})
        expect[key] = survivors
    plan = {"items": [{"type": i["kind"], "index": i["track"], "clip": i["index"], "name": i["name"]} for i in items],
            "ranges": [], "syncLocked": bool(sync)}
    return {"plan": plan, "expect": expect, "items": items, "removed": removed,
            "length": sum(e - s for s, e in removed), "tracks": sorted({label(*k) for k, v in expect.items()
                                                                          if any(x["want"] != x["start"] for x in v)} |
                                                                         {label(i["kind"], i["track"]) for i in items},
                                                                         key=lambda x: (x[0] != "V", int(x[1:])))}


# ================================================================ doing it

def _fmt(sec: float) -> str:
    return f"{sec:.1f} s" if sec >= 1 else f"{sec * 1000:.0f} ms"


def _report(r: dict) -> None:
    """Tell the capability table which rung worked and which failed (editing/capabilities.py, P01)."""
    try:
        from . import capabilities
        for rung in r.get("rungsFailed") or []:
            if rung in RUNGS:
                capabilities.report("ripple_remove", rung, False)
        if r.get("method") in RUNGS:
            capabilities.report("ripple_remove", r["method"], True)
    except Exception:       # no table, or it cannot be written: never block an edit
        pass


def verify(ctx, built: dict) -> None:
    """Independent read-back: removed clips are gone and every survivor sits where the plan says."""
    after = _rows(ctx.timeline(fresh=True))
    tol = _tol(ctx.fps)
    for key, want in built["expect"].items():
        now = after.get(key)
        if now is None or len(now["clips"]) != len(want):
            raise SkillError(f"{label(*key)} does not have the clips it should after the delete; use undo and check the timeline")
        for c, w in zip(now["clips"], want):
            if c["name"] != w["name"] or abs(c["start"] - w["want"]) > tol:
                raise SkillError(f"{w['name']} on {label(*key)} is at {c['start']:.2f} s instead of {w['want']:.2f} s "
                                 "after the delete; use undo and check the timeline")


def ripple_delete(ctx, target: str = "selected", clips=None, sync: bool = True, linked: bool = True) -> str:
    tl = ctx.timeline()
    built = build_plan(tl, _targets(ctx, target, clips), sync=sync, linked=linked)
    names = []
    for i in built["items"]:
        if i["name"] not in names:
            names.append(i["name"])
    with ctx.group("Ripple delete"):
        r = ctx.change("nimbusRippleDelete", {"planJson": json.dumps(built["plan"])},
                       undo_steps=lambda res: max(1, int((res or {}).get("undoSteps", len(built["items"])))),
                       timeout=60 + 2 * sum(len(v) for v in built["expect"].values()))
        if not isinstance(r, dict) or not r.get("verified"):
            raise SkillError("Premiere did not confirm the ripple delete; check the timeline (undo if it looks wrong)")
        _report(r)
        verify(ctx, built)
    method = r.get("method")
    what = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    out = f"Deleted {what} ({_fmt(built['length'])}) and closed the gap on {', '.join(built['tracks'])}"
    if method in METHOD_WORDS:
        out += f" using {METHOD_WORDS[method]}"
    shifted = r.get("shifted")
    out += f"; {shifted} later clip{'s' if shifted != 1 else ''} moved up." if shifted else "."
    if method == "rewrite":
        out += " Only the slow start/end rewrite worked in this Premiere, so check the transitions."
    for w in r.get("warnings") or []:
        out += f" Warning: {w}."
    return out


# ================================================================ commands (instant, no AI)

_THIS = r"(?:this|that|it)"


@command("ripple_delete_close",
         r"(?:delete|remove|cut) " + _THIS + r" and (?:close|fill|remove|get rid of) (?:the )?gap",
         r"(?:delete|remove|cut) " + _THIS + r" and (?:pull|move|slide|shift) (?:everything|all|the rest)(?: else)? (?:up|left|back|in)",
         r"(?:delete|remove|take out) (?:this|that|the) clip and (?:pull|move|slide|shift) (?:everything|all|the rest)(?: else)? (?:up|left|back|in)",
         examples=["delete this and close the gap", "remove this clip and pull everything up", "delete it and close the gap"],
         priority=10)
def ripple_delete_close(ctx):
    return ripple_delete(ctx)


@command("ripple_delete_this",
         r"ripple delete (?:this|that|selected)",
         examples=["ripple delete this", "ripple delete selected"],
         priority=10)
def ripple_delete_this(ctx):
    return ripple_delete(ctx)


# ================================================================ tool (for the AI)

def _as_bool(v, default: bool) -> bool:
    if v in (None, ""):
        return default
    return str(v).strip().lower() in ("true", "1", "yes", "on")


@tool("ripple_delete", "Delete clips and close the gap in one call, keeping every track in sync: the selected clips (else the "
      "clip under the playhead), or specific clips. Linked audio/video goes with them. Uses Premiere's own ripple delete "
      "when it works, else clip moves, so transitions and clip in/out points survive; refuses with the reason when a locked "
      "track would drift out of sync. One undo.",
      {"target": "'selected' (default; falls back to the clip under the playhead), 'playhead', or a track like 'v2'",
       "clips": "optional list of {track:'v1', index:3} (clip numbers from the timeline snapshot)",
       "sync": "true (default): every unlocked track ripples together; false: only the tracks the clips are on",
       "linked": "true (default): linked audio/video goes too"},
      keywords=["ripple", "ripple delete", "delete", "remove", "close the gap", "pull up", "clip", "gap"])
def ripple_delete_tool(ctx, target="selected", clips=None, sync=True, linked=True):
    return ripple_delete(ctx, str(target or "selected"), clips, _as_bool(sync, True), _as_bool(linked, True))
