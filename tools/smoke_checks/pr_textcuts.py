"""Real-app checks for text-based cuts (editing/textcuts.py). Run by tools/editing_smoke.py against live Premiere.
Imports nothing from tools/.

PLAN ONLY: nothing here changes the sequence (each check reads the timeline fingerprint before and after to prove it). They need
the open sequence's speech to be transcribed already (Nimbus caches whisper transcripts in analysis.py); when it is not, every
check is skipped with that reason, so run "prepare this timeline" first on the Windows laptop.

UNVERIFIED on the live app:
  - that the media paths Premiere reports (clip.projectItem.getMediaPath, via nimbusTimeline "mediaPath") are the same strings
    the analysis cache was keyed with (drive-letter case, backslashes); a mismatch shows up here as "not transcribed";
  - that nimbusTimeline reports inPoint/outPoint/speed for trimmed and retimed clips the way the word mapping assumes;
  - that nimbusCutsApply accepts the multi-range plan (several razors/removes and shifts last-range-first); that is exercised
    by the cuts checks, here only the plan's shape and its track references are checked.
"""
APP = "premiere"


def _ctx(call):
    from editing.core import Context
    return Context(call=lambda fn, args=None, timeout=30.0: call(fn, args or {}, timeout))


def _fingerprint(call):
    tl = call("nimbusTimeline", {})
    return [(k, t["index"], round(float(c["start"]), 4), round(float(c["end"]), 4), round(float(c.get("inPoint") or 0), 4))
            for k in ("video", "audio") for t in tl["tracks"][k] for c in t["clips"]]


def _transcript(call):
    """The live transcript, or a skip tuple."""
    from editing import textcuts
    textcuts._LOOKUP = None
    ctx = _ctx(call)
    try:
        return textcuts.load_transcript(ctx), ctx
    except textcuts.TranscriptNotReady as e:
        return ("skip", "transcript not cached yet: " + str(e)), ctx


def live_transcript(call):
    """Words come back in sequence time, in order, each inside the sequence."""
    tr, ctx = _transcript(call)
    if isinstance(tr, tuple):
        return tr
    tl = ctx.timeline()
    total = float(tl.get("seconds") or 0)
    w = tr.words
    assert all(a.s <= b.s + 1e-6 for a, b in zip(w, w[1:])), "words are not in time order"
    assert w[0].s >= -1e-6 and w[-1].e <= total + 1.0, f"words run past the sequence ({w[-1].e:.1f} s of {total:.1f} s)"
    sent = tr.sentences()
    return f"{len(w)} words, {len(sent)} sentences, speech {w[0].s:.1f} to {w[-1].e:.1f} s of {total:.1f} s, {tr.missing} clips untranscribed"


def _phrase_from(tr):
    mid = tr.sentences()[len(tr.sentences()) // 2]
    a, b = mid
    words = [w.w for w in tr.words[a:b + 1]]
    return " ".join(words[:2]) if len(words) >= 2 else words[0], mid


def live_search(call):
    """A two-word phrase taken from the middle of the transcript is found at (or before) its own place."""
    tr, ctx = _transcript(call)
    if isinstance(tr, tuple):
        return tr
    phrase, (a, b) = _phrase_from(tr)
    hits = tr.hits(phrase)
    assert hits, f"did not find {phrase!r}, which is in the transcript"
    assert any(h.i <= a + 1 and h.j >= a for h in hits), f"no hit lands on the sentence the phrase came from ({phrase!r})"
    return f"{phrase!r}: {len(hits)} hits, first at {hits[0].s:.2f} s"


def live_plans(call):
    """Every text-cut plan is safe: ranges inside the sequence, edges on the frame grid and never inside a word, and the
    Premiere plan only names tracks that exist. Nothing changes."""
    from editing import textcuts
    tr, ctx = _transcript(call)
    if isinstance(tr, tuple):
        return tr
    before = _fingerprint(call)
    phrase, _ = _phrase_from(tr)
    tl = ctx.timeline()
    fps = ctx.fps
    words = [(w.s, w.e) for w in tr.words]
    done = []
    for args in ({"action": "part", "from_text": phrase}, {"action": "sentence", "topic": phrase},
                 {"action": "before", "from_text": phrase}, {"action": "after", "from_text": phrase},
                 {"action": "keep", "topic": phrase}, {"action": "last_sentence"}, {"action": "this_sentence"}):
        ctx.stale()
        try:
            tr2, plan, _p = textcuts.plan_action(ctx, args["action"], args.get("from_text"), args.get("to_text"), args.get("topic"))
        except textcuts.SkillError as e:
            done.append(f"{args['action']}: {e}")
            continue
        for a, b in plan.ranges:
            assert -1e-6 <= a < b <= max(float(tl.get("seconds") or 0), tr2.seq_end) + 1e-6, f"{args['action']}: range {a}-{b} outside the sequence"
            for t in (a, b):
                assert abs(t * fps - round(t * fps)) < 1e-3, f"{args['action']}: {t} is off the frame grid"
                assert not any(s + 1e-3 < t < e - 1e-3 for s, e in words), f"{args['action']}: edge {t:.3f} s is inside a word"
        cp = textcuts.build_cut_plan(tl, plan.ranges, True)
        for r in cp["razors"] + cp["removes"] + cp["shifts"]:
            assert r["index"] < len(tl["tracks"][r["type"]]), f"{args['action']}: plan names missing track {r['type']} {r['index']}"
        done.append(f"{args['action']}: {len(plan.ranges)} cuts, {sum(b - a for a, b in plan.ranges):.1f} s")
    after = _fingerprint(call)
    assert before == after, "a plan-only check changed the timeline"
    return "; ".join(done)


def live_find_jump(call):
    """find: moves the playhead to a hit and puts it back (setPlayheadPosition read-back); the sequence itself is untouched."""
    from editing import textcuts
    tr, ctx = _transcript(call)
    if isinstance(tr, tuple):
        return tr
    phrase, _ = _phrase_from(tr)
    start = float(call("getPlayheadPosition", {})["seconds"])
    before = _fingerprint(call)
    try:
        out = textcuts.run(_ctx(call), "find", from_text=phrase)
        at = float(call("getPlayheadPosition", {})["seconds"])
        assert any(abs(at - h.s) <= 1.0 / max(1.0, ctx.fps) + 0.05 for h in tr.hits(phrase)), f"playhead {at:.2f} s is not on a hit of {phrase!r}"
    finally:
        call("setPlayheadPosition", {"seconds": start})
    assert before == _fingerprint(call), "find changed the timeline"
    return out


CHECKS = [
    ("text cuts: live transcript in sequence time", live_transcript, {"mutates": False, "needs": ["open_sequence"]}),
    ("text cuts: phrase search finds a real phrase", live_search, {"mutates": False, "needs": ["open_sequence"]}),
    ("text cuts: plans are safe (plan only)", live_plans, {"mutates": False, "needs": ["open_sequence"]}),
    ("text cuts: find jumps the playhead", live_find_jump, {"mutates": False, "needs": ["open_sequence"]}),
]
