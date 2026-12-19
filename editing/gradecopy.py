"""Grade copy: move a Lumetri Color grade between clips, reset it, bypass it, compare two grades.

  copy      the grade of the clip under the playhead (or a named clip) -> selected clips / all clips / one track /
            named clips. Every Lumetri parameter is written and read back; the answer says how many Premiere holds.
  reset     remove the Lumetri grade from clips (asks first when many clips).
  bypass    turn the grade off or on without losing it (only when this Premiere can read the state back).
  compare   list the parameters where two clips' grades differ.
  status    which clips carry a grade.

Planning, diffing and wording are plain Python (tested without Premiere); the Premiere side is
integrations/premiere/panel/src/host/nimbus/gradecopy.jsx (nimbusGradecopy*), one bridge call per operation.
"""
from __future__ import annotations

import json

from .core import NeedsApproval, SkillError, command, track as parse_track, tool

ASK_COPY_OVER = 8      # copying onto more clips than this asks first
ASK_RESET_OVER = 3     # removing grades from more clips than this asks first
SHOW_DIFFS = 6         # parameters named in a spoken comparison


# ================================================================ pure logic

def clip_ref(c: dict) -> dict:
    """What the Premiere side needs to find (and double-check) one video clip."""
    return {"t": c["track"], "c": c["index"], "name": c["name"], "start": c["start"]}


def label(c: dict) -> str:
    return f'{c["name"]} (V{c["track"] + 1})'


def same_value(a, b, tol: float = 1e-3) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same_value(x, y, tol) for x, y in zip(a, b))
    return a == b


def fmt_value(v) -> str:
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, float):
        return f"{v:.3f}".rstrip("0").rstrip(".") or "0"
    if isinstance(v, (list, tuple)):
        return "(" + ", ".join(fmt_value(x) for x in v) + ")"
    if v == "":
        return "none"
    return str(v)


def _keyed(params: list[dict]) -> dict:
    """Name -> value, with a 2nd/3rd copy of the same name numbered ('Tint #2'): Lumetri repeats some names."""
    seen: dict[str, int] = {}
    out = {}
    for p in params:
        n = p.get("n") or f"param {p.get('i')}"
        seen[n] = seen.get(n, 0) + 1
        out[n if seen[n] == 1 else f"{n} #{seen[n]}"] = p
    return out


def diff_params(a: list[dict], b: list[dict], tol: float = 1e-3) -> list[tuple[str, object, object]]:
    """Parameters whose values differ: [(name, value_a, value_b)]. A parameter only one side has shows None."""
    ka, kb = _keyed(a), _keyed(b)
    out = []
    for name, p in ka.items():
        q = kb.get(name)
        if q is None:
            out.append((name, p["v"], None))
        elif not same_value(p["v"], q["v"], tol) or bool(p.get("k")) != bool(q.get("k")):
            out.append((name, p["v"], q["v"]))
    for name, q in kb.items():
        if name not in ka:
            out.append((name, None, q["v"]))
    return out


def describe_diff(name_a: str, name_b: str, a: list[dict], b: list[dict]) -> str:
    diffs = diff_params(a, b)
    total = max(len(a), len(b))
    if not diffs:
        return f"{name_a} and {name_b} have the same grade ({total} parameters match)"
    shown = "; ".join(f"{n} {fmt_value(x)} vs {fmt_value(y)}" for n, x, y in diffs[:SHOW_DIFFS])
    more = f" (+{len(diffs) - SHOW_DIFFS} more)" if len(diffs) > SHOW_DIFFS else ""
    return f"{name_a} vs {name_b}: {len(diffs)} of {total} parameters differ: {shown}{more}"


def find_clips_named(tl: dict, text: str) -> list[dict]:
    """Video clips whose name matches: exact (case-insensitive) first, else contains."""
    rows = [dict(c, track=t["index"], trackType="video") for t in tl["tracks"]["video"] for c in t["clips"]]
    want = text.strip().lower()
    exact = [c for c in rows if c["name"].lower() == want]
    return exact or [c for c in rows if want and want in c["name"].lower()]


def clip_number(tl: dict, n, track_text: str | None = None) -> dict:
    """'clip 3 on V2' -> the 3rd clip (1-based) on that track (V1 when no track is given)."""
    tr = parse_track(track_text) if track_text else None
    kind, ti = tr if tr else ("video", 0)
    if kind != "video":
        raise SkillError("grades live on video clips; give a video track")
    tracks = tl["tracks"]["video"]
    if ti >= len(tracks):
        raise SkillError(f"there is no V{ti + 1}")
    clips = tracks[ti]["clips"]
    i = int(n) - 1
    if not 0 <= i < len(clips):
        raise SkillError(f"V{ti + 1} has {len(clips)} clips, not {int(n)}")
    return dict(clips[i], track=ti, trackType="video")


def pick_scope(tl: dict, scope: str, exclude: dict | None, selected: list[dict], current: dict | None,
               track_index: int | None = None, names: list[str] | None = None) -> tuple[list[dict], list[str]]:
    """Which clips an operation hits. scope: selected | this | all | track | names. Returns (clips, skipped notes).
    Clips on locked tracks are skipped; the source clip is never a target of its own copy."""
    video = tl["tracks"]["video"]
    if scope == "selected":
        rows = list(selected)
    elif scope == "this":
        rows = [current] if current else []
    elif scope == "all":
        rows = [dict(c, track=t["index"], trackType="video") for t in video for c in t["clips"]]
    elif scope == "track":
        if track_index is None or track_index >= len(video):
            raise SkillError("which video track?")
        t = video[track_index]
        rows = [dict(c, track=t["index"], trackType="video") for c in t["clips"]]
    elif scope == "names":
        rows = []
        for n in names or []:
            hits = find_clips_named(tl, str(n))
            if not hits:
                raise SkillError(f'no video clip named "{n}"')
            rows += hits
    else:
        raise SkillError(f"unknown scope {scope!r}")
    locked = {t["index"] for t in video if t.get("locked")}
    out, notes, seen = [], [], set()
    for c in rows:
        key = (c["track"], c["index"])
        if key in seen or (exclude and key == (exclude["track"], exclude["index"])):
            continue
        seen.add(key)
        if c["track"] in locked:
            notes.append(f'{label(c)} is on a locked track')
            continue
        out.append(c)
    return out, notes


def count_phrase(n: int, word: str = "clip") -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ================================================================ talking to Premiere

def _read(ctx, clips: list[dict], brief: bool = False) -> list[dict]:
    r = ctx.pp("nimbusGradecopyRead", {"clipsJson": json.dumps([clip_ref(c) for c in clips]), "brief": brief})
    return r.get("results", [])


def _here(ctx) -> dict | None:
    """The clip under the playhead. With overlapping clips, the topmost one that carries a grade (else the topmost)."""
    t = ctx.playhead()
    tl = ctx.timeline()
    under = []
    for tr in reversed(tl["tracks"]["video"]):
        for c in tr["clips"]:
            if c["start"] - 1e-6 <= t < c["end"] - 1e-6:
                under.append(dict(c, track=tr["index"], trackType="video"))
    if len(under) > 1:
        for c, r in zip(under, _read(ctx, under, brief=True)):
            if r.get("ok") and r.get("hasLumetri"):
                return c
    return under[0] if under else None


def _source(ctx, source=None) -> dict:
    """The clip to copy from: a name ('Clip 3' text is handled by callers) or the clip under the playhead."""
    tl = ctx.timeline()
    if source:
        hits = find_clips_named(tl, str(source))
        if not hits:
            raise SkillError(f'no video clip named "{source}"')
        if len(hits) > 1:
            raise SkillError(f'"{source}" matches {count_phrase(len(hits))}: ' + ", ".join(label(c) for c in hits[:4]) +
                             "; be more specific or select one")
        return hits[0]
    c = _here(ctx)
    if not c:
        raise SkillError("put the playhead over the clip with the grade you want to copy")
    return c


def _need_graded(ctx, c: dict) -> list[dict]:
    row = _read(ctx, [c])[0]
    if not row.get("ok"):
        raise SkillError(row.get("error") or "could not read the grade")
    if not row.get("hasLumetri"):
        raise SkillError(f"{label(c)} has no Lumetri Color grade to copy")
    return row.get("params") or []


def _scope_clips(ctx, scope, track_text=None, exclude=None, names=None):
    tl = ctx.timeline()
    selected = ctx.selected("video")
    current = _here(ctx) if scope == "this" else None
    ti = None
    if scope == "track":
        tr = parse_track(track_text) if track_text else None
        if not tr or tr[0] != "video":
            raise SkillError("which video track? say for example V1")
        ti = tr[1]
    clips, notes = pick_scope(tl, scope, exclude, selected, current, ti, names)
    return clips, notes


def copy_grade(ctx, source: dict, scope: str, track_text: str | None = None, names: list[str] | None = None,
               keyframes: bool = True) -> str:
    params = _need_graded(ctx, source)
    dests, notes = _scope_clips(ctx, scope, track_text, exclude=source, names=names)
    if not dests:
        hint = "select the clips to paste onto first" if scope == "selected" else "no clips to paste onto"
        raise SkillError(hint + (f" ({'; '.join(notes)})" if notes else ""))
    if (scope in ("all", "track") or len(dests) > ASK_COPY_OVER) and not ctx.approved:
        raise NeedsApproval(f"Paste the grade of {label(source)} onto {count_phrase(len(dests))}, replacing their current grades?",
                            [label(c) for c in dests[:12]] + ([f"... and {len(dests) - 12} more"] if len(dests) > 12 else []))
    with ctx.group("Copy grade"):
        ctx.progress(f"Copying the grade onto {count_phrase(len(dests))}")
        r = ctx.pp("nimbusGradecopyApply", {"srcJson": json.dumps(clip_ref(source)),
                                            "destsJson": json.dumps([clip_ref(c) for c in dests]),
                                            "optsJson": json.dumps({"keyframes": bool(keyframes)})}, timeout=90)
        rows = r.get("results", [])
        ctx.steps += sum(x.get("set", 0) + (1 if x.get("added") else 0) for x in rows)
        ctx.stale()
    return summarize_copy(label(source), len(params), rows, notes)


def summarize_copy(src: str, n_params: int, rows: list[dict], notes: list[str]) -> str:
    """Honest wording from what Premiere read back. Pure function so the wording is tested."""
    good = [x for x in rows if x.get("ok") and not x.get("failed")]
    partial = [x for x in rows if x.get("ok") and x.get("failed")]
    bad = [x for x in rows if not x.get("ok")]
    if not good and not partial:
        raise SkillError("nothing was copied: " + "; ".join(f'{x.get("name") or "clip"}: {x.get("error")}' for x in bad[:3]))
    parts = []
    if good:
        verified = sum(x.get("verified", 0) for x in good)
        total = sum(x.get("total", 0) for x in good)
        kf = sum(x.get("keyframes", 0) for x in good)
        added = sum(1 for x in good if x.get("added"))
        s = f"Copied the grade of {src} to {count_phrase(len(good))}, {verified} of {total} values confirmed"
        if kf:
            s += f", {count_phrase(kf, 'animated setting')} included"
        if added:
            s += f" ({count_phrase(added)} had no Lumetri yet, added)"
        parts.append(s)
    for x in partial:
        fails = ", ".join(x["failed"][:4]) + ("..." if len(x["failed"]) > 4 else "")
        parts.append(f'{x.get("name")}: {count_phrase(len(x["failed"]), "setting")} did not take ({fails})')
    for x in bad:
        parts.append(f'{x.get("name") or "a clip"} failed: {x.get("error")}')
    parts += [f"skipped {n}" for n in notes]
    return ". ".join(parts)


def reset_grade(ctx, scope: str, track_text: str | None = None) -> str:
    clips, notes = _scope_clips(ctx, scope, track_text)
    if not clips:
        raise SkillError("select a clip or put the playhead over one" if scope in ("this", "selected") else "no clips found")
    graded = [(c, r) for c, r in zip(clips, _read(ctx, clips, brief=True)) if r.get("ok") and r.get("hasLumetri")]
    if not graded:
        return f"{count_phrase(len(clips))} had no Lumetri grade, nothing to reset"
    targets = [c for c, _ in graded]
    if (scope in ("all", "track") or len(targets) > ASK_RESET_OVER) and not ctx.approved:
        raise NeedsApproval(f"Remove the Lumetri grade from {count_phrase(len(targets))}?", [label(c) for c in targets[:12]])
    with ctx.group("Reset grade"):
        r = ctx.pp("nimbusGradecopyReset", {"clipsJson": json.dumps([clip_ref(c) for c in targets])}, timeout=60)
        rows = r.get("results", [])
        ctx.steps += sum(x.get("removed", 0) for x in rows)
        ctx.stale()
    ok = [x for x in rows if x.get("ok") and x.get("verified")]
    bad = [x for x in rows if not (x.get("ok") and x.get("verified"))]
    if not ok:
        raise SkillError("could not reset: " + "; ".join(str(x.get("error")) for x in bad[:3]))
    s = f"Reset the grade on {count_phrase(len(ok))}"
    if bad:
        s += f"; {count_phrase(len(bad))} still graded ({bad[0].get('error')})"
    return s + (". " + "; ".join(notes) if notes else "")


def set_bypass(ctx, enabled: bool, scope: str, track_text: str | None = None) -> str:
    clips, notes = _scope_clips(ctx, scope, track_text)
    if not clips:
        raise SkillError("select a clip or put the playhead over one" if scope in ("this", "selected") else "no clips found")
    with ctx.group("Bypass grade" if not enabled else "Enable grade"):
        r = ctx.pp("nimbusGradecopyBypass", {"clipsJson": json.dumps([clip_ref(c) for c in clips]), "enabled": bool(enabled)}, timeout=60)
        rows = r.get("results", [])
        ctx.steps += sum(x.get("tried", 0) for x in rows)
        ctx.stale()
    ok = [x for x in rows if x.get("ok")]
    bad = [x for x in rows if not x.get("ok")]
    word = "on" if enabled else "off"
    if not ok:
        raise SkillError(f"could not turn the grade {word}: " + "; ".join(str(x.get("error")) for x in bad[:2]))
    s = f"Turned the grade {word} on {count_phrase(len(ok))}"
    skipped = [x for x in bad if "no Lumetri" in str(x.get("error"))]
    other = [x for x in bad if x not in skipped]
    if skipped:
        s += f"; {count_phrase(len(skipped))} had no grade"
    if other:
        s += f"; {count_phrase(len(other))} failed ({other[0].get('error')})"
    return s


def compare_grades(ctx, a: dict, others: list[dict]) -> str:
    rows = _read(ctx, [a] + others)
    for c, r in zip([a] + others, rows):
        if not r.get("ok"):
            raise SkillError(r.get("error") or f"could not read {label(c)}")
        if not r.get("hasLumetri"):
            raise SkillError(f"{label(c)} has no Lumetri grade")
    base = rows[0].get("params") or []
    return "\n".join(describe_diff(label(a), label(c), base, r.get("params") or []) for c, r in zip(others, rows[1:]))


def graded_status(ctx) -> str:
    tl = ctx.timeline()
    clips = [dict(c, track=t["index"], trackType="video") for t in tl["tracks"]["video"] for c in t["clips"]]
    if not clips:
        return "There are no video clips on the timeline"
    rows = _read(ctx, clips, brief=True)
    graded = [(c, r) for c, r in zip(clips, rows) if r.get("ok") and r.get("hasLumetri")]
    if not graded:
        return f"None of the {count_phrase(len(clips))} has a Lumetri grade"
    names = ", ".join(label(c) + ("" if r.get("enabled") is not False else " [off]") for c, r in graded[:8])
    more = f" (+{len(graded) - 8} more)" if len(graded) > 8 else ""
    return f"{len(graded)} of {count_phrase(len(clips))} graded: {names}{more}"


def _compare_targets(ctx, with_clip: dict | None = None) -> tuple[dict, list[dict]]:
    """Compare what? A given clip vs the clip under the playhead / the selection, else the selected clips."""
    sel = ctx.selected("video")
    if with_clip is not None:
        here = sel[0] if len(sel) == 1 else _here(ctx)
        if not here:
            raise SkillError("put the playhead over a clip or select one to compare")
        return here, [with_clip]
    if len(sel) >= 2:
        return sel[0], sel[1:]
    here = _here(ctx)
    if len(sel) == 1 and here and (here["track"], here["index"]) != (sel[0]["track"], sel[0]["index"]):
        return here, [sel[0]]
    raise SkillError("select two clips (or one, with the playhead over another) to compare their grades")


# ================================================================ instant commands

_WHAT = r"(?:colou?r )?(?:grade|grading|look|lumetri(?: colou?r)?)"
_TAIL = (r"(?: (?:on|from|of|for) (?:the |this |these )?(?P<scope>clips?|selected clips|selected|all clips|every clip|"
         r"all|everything|it)(?: (?:on|in) (?P<tr>{track}))?)?")


def _scope_word(scope: str | None, tr: str | None) -> tuple[str, str | None]:
    s = (scope or "clip").lower()
    if s.startswith("select") or s in ("clips", "these", "these clips"):
        return "selected", None
    if s in ("all clips", "every clip", "all", "everything"):
        return ("track", tr) if tr else ("all", None)
    return "this", None


@command("gradecopy_copy_selected",
         rf"(?:copy|paste|apply|match) (?:the |this )?{_WHAT}(?: (?:from|of) (?:this|here|the playhead)(?: clip)?)? (?:to|onto|on) (?:the )?selected(?: clips?)?",
         rf"match (?:the )?selected(?: clips?)? to (?:this|the) {_WHAT}",
         examples=["copy grade to selected", "paste this grade onto the selected clips", "match selected clips to this look"])
def copy_selected(ctx):
    return copy_grade(ctx, _source(ctx), "selected")


@command("gradecopy_copy_from_clip",
         rf"(?:copy|paste|apply|match) (?:the |this )?{_WHAT} from clip (?P<n>\d+)(?: on (?P<tr>{{track}}))? (?:to|onto|on) (?:the )?selected(?: clips?)?",
         examples=["copy grade from clip 3 to selected", "paste the look from clip 2 on v2 onto the selected clips"])
def copy_from_clip(ctx, n, tr=None):
    return copy_grade(ctx, clip_number(ctx.timeline(), n, tr), "selected")


@command("gradecopy_copy_all",
         rf"(?:copy|paste|apply|match) (?:the |this )?{_WHAT}(?: (?:from|of) (?:this|here|the playhead)(?: clip)?)? (?:to|onto|on) "
         r"(?:all|every|each|everything)(?: other| of the)?(?: clips?)?(?: (?:on|in) (?P<tr>{track}))?",
         examples=["copy grade to all clips", "apply this grade to every clip on v1"])
def copy_all(ctx, tr=None):
    return copy_grade(ctx, _source(ctx), "track" if tr else "all", tr)


@command("gradecopy_reset",
         rf"(?:reset|clear|remove|strip|delete) (?:the |this |my )?{_WHAT}{_TAIL}",
         examples=["reset grade", "remove the grade from selected clips", "clear the look on all clips on v1"])
def reset_cmd(ctx, scope=None, tr=None):
    s, t = _scope_word(scope, tr)
    return reset_grade(ctx, s, t)


@command("gradecopy_bypass_off",
         rf"(?:bypass|disable|turn off|switch off) (?:the |this |my )?{_WHAT}{_TAIL}",
         rf"turn (?:the |this |my )?{_WHAT} off{_TAIL}",
         examples=["bypass the grade", "turn off lumetri on selected clips", "disable the grade on all clips"])
def bypass_off(ctx, scope=None, tr=None):
    s, t = _scope_word(scope, tr)
    return set_bypass(ctx, False, s, t)


@command("gradecopy_bypass_on",
         rf"(?:enable|re-?enable|turn on|switch on|unbypass) (?:the |this |my )?{_WHAT}{_TAIL}",
         rf"turn (?:the |this |my )?{_WHAT} back on{_TAIL}",
         examples=["enable the grade", "turn the grade back on", "switch on lumetri on selected clips"])
def bypass_on(ctx, scope=None, tr=None):
    s, t = _scope_word(scope, tr)
    return set_bypass(ctx, True, s, t)


@command("gradecopy_compare_selected",
         rf"compare (?:the )?{_WHAT}s?(?: (?:of|between|on) (?:the )?(?:selected clips|these(?: clips)?|the two))?",
         examples=["compare grades", "compare the grade of the selected clips"])
def compare_selected(ctx):
    a, others = _compare_targets(ctx)
    return compare_grades(ctx, a, others)


@command("gradecopy_compare_with_clip",
         rf"compare (?:this |the )?{_WHAT} (?:with|to|against) clip (?P<n>\d+)(?: on (?P<tr>{{track}}))?",
         examples=["compare this grade with clip 3", "compare the look against clip 2 on v2"])
def compare_with_clip(ctx, n, tr=None):
    other = clip_number(ctx.timeline(), n, tr)
    a, others = _compare_targets(ctx, other)
    return compare_grades(ctx, a, others)


@command("gradecopy_status",
         r"(?:which|what) clips (?:are|have been) graded",
         r"(?:which|what) clips have (?:a )?(?:grade|lumetri)",
         r"list (?:the )?graded clips",
         examples=["which clips are graded", "list the graded clips"])
def status_cmd(ctx):
    return graded_status(ctx)


# ================================================================ AI tools

def _tool_scope(to: str, track_text: str) -> tuple[str, str | None]:
    to = (to or "selected").lower()
    if to in ("track",) or (to == "all" and track_text):
        return "track", track_text
    if to not in ("selected", "all", "names", "this"):
        raise SkillError('"to" must be selected, all, track or names')
    return to, None


@tool("gradecopy_copy", "Copy the Lumetri Color grade (every parameter, keyframes included) from one clip to other clips and "
      "verify each value. Source defaults to the clip under the playhead.",
      {"source": "clip name to copy from (default: clip under the playhead)",
       "to": "selected | all | track | names", "track": "video track like V1 (when to=track, or to limit all)",
       "names": "clip names to paste onto (when to=names)", "keyframes": "true to copy animated settings (default true)"},
      keywords=["grade", "color", "colour", "lumetri", "look", "paste attributes", "match"])
def gradecopy_copy(ctx, source="", to="selected", track="", names=None, keyframes=True):
    scope, tr = _tool_scope(to, track)
    if scope == "names" and not names:
        raise SkillError("give the clip names to paste onto")
    return copy_grade(ctx, _source(ctx, source or None), scope, tr, names if scope == "names" else None, keyframes is not False)


@tool("gradecopy_reset", "Remove the Lumetri Color grade from clips (asks first for many clips).",
      {"scope": "this | selected | all | track", "track": "video track like V1 (when scope=track)"},
      keywords=["grade", "color", "lumetri", "reset", "remove", "clear"])
def gradecopy_reset(ctx, scope="this", track=""):
    if scope not in ("this", "selected", "all", "track"):
        raise SkillError("scope must be this, selected, all or track")
    return reset_grade(ctx, scope, track or None)


@tool("gradecopy_bypass", "Turn the Lumetri Color grade off (bypass) or back on for clips, keeping all settings.",
      {"enabled": "true = grade on, false = bypassed", "scope": "this | selected | all | track", "track": "video track like V1"},
      keywords=["grade", "lumetri", "bypass", "disable", "enable", "toggle", "before after"])
def gradecopy_bypass(ctx, enabled=False, scope="this", track=""):
    if scope not in ("this", "selected", "all", "track"):
        raise SkillError("scope must be this, selected, all or track")
    on = enabled if isinstance(enabled, bool) else str(enabled).lower() in ("true", "1", "yes", "on")
    return set_bypass(ctx, on, scope, track or None)


@tool("gradecopy_compare", "Compare the Lumetri Color grades of two clips and list the parameters that differ.",
      {"a": "first clip name (default: first selected clip, or the clip under the playhead)",
       "b": "second clip name (default: second selected clip)"},
      keywords=["grade", "color", "lumetri", "compare", "difference", "match"])
def gradecopy_compare(ctx, a="", b=""):
    if a and b:
        return compare_grades(ctx, _source(ctx, a), [_source(ctx, b)])
    if b and not a:
        a, b = b, ""
    if a:
        other = _source(ctx, a)
        here, _ = _compare_targets(ctx, other)
        return compare_grades(ctx, here, [other])
    first, others = _compare_targets(ctx)
    return compare_grades(ctx, first, others)


@tool("gradecopy_status", "List which video clips have a Lumetri Color grade (and whether it is bypassed).", {},
      keywords=["grade", "graded", "lumetri", "which clips", "color"])
def gradecopy_status(ctx):
    return graded_status(ctx)
