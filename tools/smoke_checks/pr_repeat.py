"""Real-app checks for the repeat skill (editing/repeat.py). Run by tools/editing_smoke.py against live Premiere on the
scratch sequence "Nimbus Smoke" (needs two or more video clips on V1). Imports nothing from tools/.

Everything goes through the real skills: "set opacity to 80" is recorded, "again" and "a bit less" repeat it, and the
replies (which come from Premiere read-backs inside the opacity skill) are what we assert on.
UNVERIFIED: that Premiere keeps the playhead where setPlayheadPosition put it between the select and the repeated edit,
and that nimbusSelectionApply selects the next clip even when a linked audio clip is already selected. The all-clips check
runs last clip first (a ripple edit only moves clips already done)."""
APP = "premiere"


def _ctx(call):
    from editing.core import Context
    return Context(call=lambda fn, args=None, timeout=30.0: call(fn, args or {}, timeout))


def _say(call, text, ctx=None):
    from editing import core
    m = core.match(text)
    assert m, f"no command matches {text!r}"
    return core.run_command(m[0], m[1], ctx=ctx or _ctx(call))


def _first_clips(call, n=2):
    tl = call("nimbusTimeline", {})
    clips = tl["tracks"]["video"][0]["clips"] if tl["tracks"]["video"] else []
    return tl, clips


def _select(call, index):
    from editing import selection
    c = call("nimbusTimeline", {})["tracks"]["video"][0]["clips"][index]
    selection._apply(_ctx(call), [selection.ref("video", 0, c)])
    call("setPlayheadPosition", {"seconds": float(c["start"])})
    return c


def opacity_again_a_bit_less(call):
    """opacity 80 -> again -> a bit less (80 * 0.8 = 64), then a bit more (64 * 1.2 = 76.8)."""
    from editing import repeat
    _tl, clips = _first_clips(call)
    if not clips:
        return ("skip", "scratch sequence has no video clip on V1")
    _select(call, 0)
    repeat.forget()
    r1 = _say(call, "set opacity to 80")
    r2 = _say(call, "do that again")
    assert "again" in r2 and "80" in r2, r2
    r3 = _say(call, "a bit less")
    assert "64" in r3, r3
    r4 = _say(call, "a bit more")
    assert "76.8" in r4, r4
    return f"set={r1!r} again={r2!r} less={r3!r} more={r4!r}"


def undo_that_and_try(call):
    """opacity 80 -> "undo that and try 40": one Nimbus undo (UNVERIFIED on 26.x: qe/app.project.undo), then 40 read back."""
    from editing import core, repeat
    _tl, clips = _first_clips(call)
    if not clips:
        return ("skip", "scratch sequence has no video clip on V1")
    _select(call, 0)
    repeat.forget()
    _say(call, "set opacity to 80")
    before = len(core.HISTORY.items)
    out = _say(call, "undo that and try 40")
    assert out.startswith("Undid it.") and "40" in out, out
    assert len(core.HISTORY.items) == before, f"history {before} -> {len(core.HISTORY.items)}: undo + redo should net out"
    return out


def same_on_next_clip(call):
    """Repeat the last edit on the next clip on V1: selection and playhead move, one undo unit."""
    from editing import core, repeat
    _tl, clips = _first_clips(call)
    if len(clips) < 2:
        return ("skip", "need two clips on V1")
    _select(call, 0)
    repeat.forget()
    _say(call, "set opacity to 70")
    before = len(core.HISTORY.items)
    out = _say(call, "same on the next clip")
    tl = call("nimbusTimeline", {})
    sel = [c["name"] for c in tl["tracks"]["video"][0]["clips"] if c.get("selected")]
    assert clips[1]["name"] in sel, f"next clip not selected: {sel}"
    assert abs(float(tl["playhead"]) - float(clips[1]["start"])) < 0.05, f"playhead {tl['playhead']}"
    assert len(core.HISTORY.items) == before + 1, "not one undo unit"
    return out


def all_clips_on_v1(call):
    """Repeat on every clip on V1 inside one group, with progress callbacks."""
    from editing import core, repeat
    _tl, clips = _first_clips(call)
    if len(clips) < 2:
        return ("skip", "need two clips on V1")
    _select(call, 0)
    repeat.forget()
    _say(call, "set opacity to 60")
    before = len(core.HISTORY.items)
    ticks = []
    from editing.core import Context
    ctx = Context(call=lambda fn, args=None, timeout=30.0: call(fn, args or {}, timeout), progress=ticks.append)
    out = _say(call, "do that to all clips on v1", ctx)
    assert len(ticks) == len(clips), f"{len(ticks)} progress ticks for {len(clips)} clips"
    assert len(core.HISTORY.items) == before + 1, "not one undo unit"
    return f"{len(clips)} clips, {out}"


def gap_asks_which_clip(call):
    """Nothing selected and the playhead on a gap: a question naming the nearest clips, not a failure."""
    from editing import repeat, selection
    from editing.core import SkillError
    tl, clips = _first_clips(call)
    if not clips:
        return ("skip", "no clips")
    end = max(float(c["end"]) for t in tl["tracks"]["video"] for c in t["clips"])
    repeat.forget()
    _select(call, 0)
    _say(call, "set opacity to 90")
    selection.select_none(_ctx(call))
    call("setPlayheadPosition", {"seconds": end + 5.0})
    try:
        _say(call, "again")
    except SkillError as e:
        assert str(e).startswith("Which clip?"), str(e)
        return str(e)
    raise AssertionError("expected a question")


CHECKS = [
    ("repeat: opacity again / a bit less / a bit more", opacity_again_a_bit_less, {"mutates": True, "needs": ["open_sequence"]}),
    ("repeat: undo that and try 40", undo_that_and_try, {"mutates": True, "needs": ["open_sequence"]}),
    ("repeat: same on the next clip", same_on_next_clip, {"mutates": True, "needs": ["open_sequence"]}),
    ("repeat: all clips on V1 in one group", all_clips_on_v1, {"mutates": True, "needs": ["open_sequence"]}),
    ("repeat: gap asks which clip", gap_asks_which_clip, {"mutates": True, "needs": ["open_sequence"]}),
]
