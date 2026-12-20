"""Real-app smoke checks for the older editing features (cuts, fades, speed, zoom, markers, tracks, gain, ...). Run on the Windows
laptop through tools/editing_smoke.py.

Each check says one plain phrase to Nimbus's own command matcher and runs the answer through editing.core.run_command against the
LIVE Premiere (the same path the voice bar uses), so it exercises the Python skill, the host function it calls and the readback.
Workflows (podcast, talking head, prepare for YouTube) have no host call of their own: they run the skills above in order, and export, so they are not run here. It does not test the phrase wording (the unit tests do that): it tests that the live app accepts what the skill sends.

Safety: edits run on the scratch sequence only (the runner activates it first), approval is NOT granted (a skill that wants approval
is reported as "asked for approval", which is a pass), and nothing here exports, queues Media Encoder jobs, or deletes media.
A skill that refuses with a plain message ("select a clip", "no transcript yet") is a SKIP with that message, not a pass: read the
reason. Any other exception (a bridge error, a bad host answer) is a FAIL.
UNVERIFIED until run: every host call these phrases lead to.
"""
import re

APP = "premiere"

# (feature module, label, phrase, mutates, prepare) ; prepare: "clip" = select first V1 clip and park the playhead inside it
FEATURES = [
    ("analysis", "analysis status", "analysis status", False, None),
    ("broll", "plan b-roll (plan only)", "plan b-roll", False, None),
    ("cleanup", "clean up the audio", "clean up the audio", True, "clip"),
    ("clipprops", "set opacity to 50", "set opacity to 50", True, "clip"),
    ("colorlog", "which log profile is this", "what log profile is this", False, "clip"),
    ("colormatch", "which clips do not match", "which clips don't match", False, None),
    ("cutcheck", "quick cut check", "quick cut check", False, None),
    ("cuts", "cut at 1 second", "cut at 1 seconds", True, "clip"),
    ("ducking", "preview the ducking", "preview the ducking", False, None),
    ("export", "export status (reads only, queues nothing)", "export status", False, None),
    ("export", "export presets list", "list export presets", False, None),
    ("fades", "fade this out", "fade this out", True, "clip"),
    ("fillers", "how many filler words", "how many filler words are there", False, "clip"),
    ("gain", "make this louder", "make this louder", True, "clip"),
    ("gaps", "list the gaps", "list the gaps", False, None),
    ("gradecopy", "reset grade", "reset grade", True, "clip"),
    ("jlcuts", "j cut", "j cut", True, "clip"),
    ("keyframes", "ease in", "ease in", True, "clip"),
    ("loudness", "check for clipping", "check for clipping", False, None),
    ("markers", "add a red marker here", "add a red marker here", True, "clip"),
    ("markers", "list my markers", "list my markers", False, None),
    ("marks", "mark in", "mark in", True, "clip"),
    ("multicam", "preview the multicam cut", "preview the multicam cut", False, None),
    ("navplus", "next empty space", "next empty space", False, "clip"),
    ("project", "show unused clips", "show unused clips", False, None),
    ("qc", "quick qc", "quick qc", False, None),
    ("reframe", "reset the reframe", "reset the reframe", True, "clip"),
    ("selection", "select all", "select all", True, None),
    ("sequences", "list my sequences", "list my sequences", False, None),
    ("sequences", "sequence settings", "sequence settings", False, None),
    ("shorts", "find the best moments (plan only)", "find the best moments", False, None),
    ("silence", "show me the silences", "show me the silences", False, None),
    ("speed", "speed this up twice", "speed this up twice", True, "clip"),
    ("srtloop", "show caption 1", "show caption 1", False, None),
    ("stabilize", "stabilizer status", "stabilizer status", False, "clip"),
    ("style", "show my style", "show my style", False, None),
    ("takes", "find my retakes", "find my retakes", False, None),
    ("titles", "hook title", "add a hook title saying Stop scrolling", True, "clip"),
    ("tracks", "lock v1", "lock v1", True, None),
    ("tracks", "unlock v1", "unlock v1", True, None),
    ("transitions", "cross dissolve at the playhead", "add a film dissolve here for 12 frames", True, "clip"),
    ("trim", "trim 10 frames off the start", "trim 10 frames off the start", True, "clip"),
    ("zoom", "zoom in slightly", "zoom in slightly", True, "clip"),
]


def _prepare(call, how):
    if how != "clip":
        return
    tl = call("nimbusTimeline", {}, timeout=20)
    clips = (tl.get("tracks", {}).get("video") or [{}])[0].get("clips") or []
    if not clips:
        return
    c = clips[0]
    call("setPlayheadPosition", {"seconds": round(float(c["start"]) + (float(c["end"]) - float(c["start"])) / 2, 3)})
    call("selectClip", {"trackType": "video", "trackIndex": 0, "clipIndex": 0})


class _Tap:
    """Wraps `call` and remembers the first host error, because skills turn bridge errors into plain SkillError messages: a refusal
    that the live app caused is a FAIL, not a SKIP."""

    def __init__(self, call):
        self._call, self.error = call, None

    def __call__(self, fn, args=None, timeout=30, **kw):
        try:
            return self._call(fn, args, timeout=timeout, **kw)
        except Exception as e:  # noqa: BLE001
            if self.error is None:
                self.error = e
            raise


def _one(module, phrase, prepare):
    def check(call):
        from editing import core
        import editing  # noqa: F401  (loads every skill module)
        got = core.match(phrase)
        if not got:
            raise AssertionError(f"the matcher has no command for {phrase!r}")
        if got[0].module != "editing." + module:
            raise AssertionError(f"{phrase!r} matched {got[0].name} from {got[0].module}, expected editing.{module}")
        _prepare(call, prepare)
        tap = _Tap(call)
        ctx = core.Context(call=tap, text=phrase)
        try:
            msg = core.run_command(got[0], got[1], ctx)
        except core.NeedsApproval as e:
            return f"{got[0].name}: asked for approval first ({str(e)[:90]}), which is the guard working"
        except core.SkillError as e:
            if tap.error is not None:
                raise AssertionError(f"{got[0].name}: the app failed a call: {tap.error}") from e
            return ("skip", f"{got[0].name} refused: {str(e)[:160]}")
        if tap.error is not None:
            raise AssertionError(f"{got[0].name}: a host call failed but the skill carried on: {tap.error}")
        steps = getattr(ctx, "steps", 0)
        text = re.sub(r"\s+", " ", str(msg or "")).strip()
        return f"{got[0].name}: {text[:140] or 'done'} ({steps} undo step(s))"
    return check


CHECKS = []
for _m, _label, _phrase, _mut, _prep in FEATURES:
    _meta = {"needs": ["open_sequence"]}
    if _mut:
        _meta["mutates"] = True
    CHECKS.append((f"{_m}: {_label}", _one(_m, _phrase, _prep), _meta))
