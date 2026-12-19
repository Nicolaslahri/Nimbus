"""Maker helper: a step-by-step kitchen, workshop and hardware companion that looks only when asked.

The camera is never running between checks. Each check phrase takes one snapshot lease (1 s), grabs a frame, asks the
vision model with the current step as context, speaks the answer and lets go. Session text lives in memory only
(camera/maker_session.py) and is gone when the user ends it or the kill switch trips.

Phrases: help me cook <dish>, walk me through <task>, start a build session, is this done, is this the right screw,
what is this connector, what's that LED saying, next step, repeat that, end session.
"""
import os
import re

from .. import consent, kill
from ..errors import CameraError
from ..maker_session import (EMPTY, FEATURE_ID, LAST, CONNECTOR_PROMPT, LED_PROMPT, STORE, SYSTEM, MakerSession,
                             finish_answer, install_guards, looks_like_cooking, looks_like_error, looks_like_steps,
                             parse_steps, part_prompt, step_prompt, steps_request)
from . import FeatureSpec, Result, register_feature

SNAPSHOT_TTL_S = 1.0     # a check's lease: one frame, no older than this
SNAPSHOT_FPS = 5
MAX_FILE_BYTES = 40_000

_P = r"^\W*(?:(?:hey\s+)?nimbus\W+)?"
_E = r"\W*$"
INTENTS = [  # (name, pattern, needs a live session)
    ("cook", _P + r"(?:help me|let'?s|i(?:'m| am) going to|i want to)\s+cook\s+(?P<arg>.+)$", False),
    ("walk", _P + r"walk me through\s+(?P<arg>.+)$", False),
    ("build", _P + r"start\s+(?:a\s+|my\s+)?(?:build|maker|workshop)\s+session(?:\s+(?:for|on|to)\s+(?P<arg>.+?))?" + _E, False),
    ("check", _P + r"(?:is\s+(?:this|it|that)\s+(?:done|ready|cooked|finished|ok(?:ay)?)|does\s+(?:this|it)\s+look\s+(?:done|ready|right|good)"
              r"|check\s+(?:this|it|the\s+step|this\s+step)|check|how\s+(?:does|is)\s+(?:this|it)\s+look)" + _E, True),
    ("part", _P + r"is\s+(?:this|that|it)\s+the\s+right\s+(?P<arg>screws?|bolts?|nuts?|washers?|cables?|parts?|connectors?|plugs?|bits?|"
             r"resistors?|capacitors?|standoffs?|spacers?|wires?)\b.*$", False),
    ("connector", _P + r"what(?:'s|\s+is)\s+(?:this|that|the)\s+(?:connector|port|plug|socket|jack|header)\b.*$", False),
    ("led", _P + r"what(?:'s|\s+is|\s+are)\s+(?:that|this|the|those|these)\s+(?:led|leds|light|lights|indicator|indicators)\s+"
             r"(?:saying|telling\s+me|showing|blinking|doing|mean|meaning)\b.*$", False),
    ("next", _P + r"(?:next(?:\s+step)?|go\s+to\s+the\s+next\s+step|move\s+on|continue)" + _E, True),
    ("repeat", _P + r"(?:repeat\s+(?:that|the\s+step|this\s+step)|say\s+that\s+again|what(?:'s|\s+is)\s+the\s+step)" + _E, True),
    ("end", _P + r"(?:end|stop|finish|close|quit)\s+(?:the\s+|this\s+|my\s+)?(?:build\s+|cooking\s+|maker\s+|workshop\s+)?session" + _E, True),
]
_RX = [(n, re.compile(p, re.I | re.S), needs) for n, p, needs in INTENTS]

_hooks = {"steps": None, "explain": None}


def configure(step_provider=None, explain_error=None) -> None:
    """Optional hooks: step_provider(prompt) -> text from a local text model; explain_error(text) -> str or None."""
    if step_provider is not None:
        _hooks["steps"] = step_provider
    if explain_error is not None:
        _hooks["explain"] = explain_error


class _Gate:
    """A phrase that only matches while it should: the feature is switched on and the camera is not killed, and for
    session phrases (next step, repeat that, end session, is this done) only while a session is live. This is why
    "next step" and "repeat that" are left alone for everything else when there is no session."""

    def __init__(self, rx, needs_session: bool) -> None:
        self.rx, self.needs_session = rx, needs_session

    def search(self, text):
        if kill.is_tripped() or not consent.is_granted(FEATURE_ID):
            return None
        if self.needs_session and STORE.get() is None:
            return None
        return self.rx.search(text)


def _intent(text: str):
    t = (text or "").strip()
    for name, rx, _needs in _RX:
        m = rx.search(t)
        if m:
            return name, m
    return None, None


# ---------------------------------------------------------------- steps
def _default_step_provider(prompt: str) -> str:
    """One text-only call to the first local model the daemon knows. Never a cloud model: the dish name stays here."""
    import json  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415
    from .. import vision  # noqa: PLC0415
    ep = vision.default_endpoints(False)
    if ep is None:
        raise CameraError("no local model is running to write the steps")
    body = {"model": ep.model, "temperature": 0.3, "max_tokens": 700, "stream": False,
            "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(ep.url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {ep.key}"} if ep.key else {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["choices"][0]["message"]["content"] or ""


def _read_named_file(arg: str):
    """(rest of the text, file text) when the user named a .txt/.md file ("from ~/recipes/dal.txt")."""
    m = re.search(r"\s+from\s+(?:the\s+)?(?:file\s+|recipe\s+|manual\s+)?(?P<p>[~/\w.\- ]+?\.(?:txt|md|text))\s*$", arg, re.I)
    if not m:
        return arg, None
    path = os.path.expanduser(m.group("p").strip())
    try:
        if os.path.isfile(path) and os.path.getsize(path) <= MAX_FILE_BYTES:
            with open(path, encoding="utf-8", errors="replace") as f:
                return arg[:m.start()], f.read()
    except OSError:
        pass
    return arg, None


def _split_title(arg: str):
    """'pasta: 1. boil water ...' or a dish followed by lines -> (title, pasted steps text or '')."""
    arg = arg.strip()
    head, sep, tail = arg.partition("\n")
    if sep and looks_like_steps(tail):
        return head.strip(" :"), tail
    head, sep, tail = arg.partition(":")
    if sep and looks_like_steps(tail):
        return head.strip(), tail
    return arg.strip(" .:"), ""


def _start(ctx, kind: str, arg: str) -> Result:
    arg, filetext = _read_named_file(arg or "")
    title, pasted = _split_title(arg)
    source = filetext or pasted
    steps = parse_steps(source) if source else []
    if not steps and title:
        ctx.status("Writing the steps")
        provider = _hooks["steps"] or _default_step_provider
        try:
            steps = parse_steps(provider(steps_request(kind, title)))
        except CameraError as e:
            ctx.say(f"I could not write the steps: {e}. Paste the recipe or manual after the name and I will use that.")
            return Result(ok=False, text=str(e))
        except Exception:  # noqa: BLE001
            steps = []
        if len(steps) < 2:
            ctx.say("I could not write steps for that. Paste the recipe or manual after the name and I will use that.")
            return Result(ok=False, text="no steps")
    session = STORE.start(MakerSession(kind, title, steps), on_clear=lambda: ctx.card({"type": "cancelled", "id": "maker"}))
    ctx.card(session.card())
    if session.total:
        ctx.say(f"{session.total} steps. {session.say_step()}. Say is this done when you want me to look, or next step.")
    else:
        ctx.say("Build session started. Hold a part, connector or LED up and ask me. I only look when you ask.")
    return Result(ok=True, text="session started", data={"steps": session.total})


# ---------------------------------------------------------------- the one-snapshot check
def _snapshot(ctx, purpose: str, prompt: str):
    """One lease for one frame. The camera opens for this call and for nothing else. Returns the model's answer, or
    None when no picture arrived. A cloud model (only if the user enabled it for this feature) keeps the lease, and so
    the amber indicator, until the frame has been sent."""
    cloud = consent.cloud_allowed(FEATURE_ID)
    lease = ctx.broker.lease(FEATURE_ID, purpose, fps=SNAPSHOT_FPS, ttl_s=SNAPSHOT_TTL_S)
    try:
        img = lease.frame(timeout_s=SNAPSHOT_TTL_S)
        if img is None:
            return None
        if not cloud:
            lease.close()   # the frame is in memory; nothing needs the camera while the local model thinks
        return ctx.vision.ask(img.data, prompt, SYSTEM, feature_id=FEATURE_ID)
    finally:
        lease.close()


def _explain(text: str):
    fn = _hooks["explain"] or _default_explain
    try:
        return fn(text)
    except Exception:  # noqa: BLE001
        return None


def _default_explain(text: str):
    """The existing explain-error flow (errhelp), when this build has it: known causes only, no commands run."""
    try:
        import errhelp  # noqa: PLC0415
        err = errhelp.extract_error(text)
        if not err:
            return None
        fix = errhelp.suggest_fix(err, "")
        return fix.get("why") if fix.get("sure") else None
    except Exception:  # noqa: BLE001
        return None


def _report(ctx, session, answer: str, *, doneness: bool, context: str, explain: bool = False) -> Result:
    text = finish_answer(answer, session, doneness=doneness, extra_context=context)
    if explain and looks_like_error(text):
        why = _explain(text)
        if why:
            text = f"{text} {why}"
    if session is not None:
        ctx.card(session.card(note=text))
    else:
        ctx.card({"type": "info", "icon": "build", "title": "Maker helper", "text": text})
    ctx.say(text)
    return Result(ok=True, text=text)


def _no_picture(ctx) -> Result:
    ctx.say("I could not get a picture. Try again.")
    return Result(ok=False, text="no frame")


def _check(ctx, text: str, name: str, m) -> Result:
    session = STORE.get()
    if name == "check":
        if session is None or not session.current:
            ctx.say("There is no step to check. Say help me cook, or walk me through something, first.")
            return Result(ok=False, text="no step")
        answer = _snapshot(ctx, f"check {session.kind} step {session.number}", step_prompt(session))
        if answer is None:
            return _no_picture(ctx)
        return _report(ctx, session, answer, doneness=True, context=session.current)
    if name == "part":
        what = m.group("arg").rstrip("s") if m.group("arg") else "part"
        answer = _snapshot(ctx, f"identify a {what}", part_prompt(text, what, session))
        if answer is None:
            return _no_picture(ctx)
        return _report(ctx, session, answer, doneness=False, context=text)
    prompt = CONNECTOR_PROMPT if name == "connector" else LED_PROMPT
    answer = _snapshot(ctx, "identify a connector" if name == "connector" else "read an LED", prompt)
    if answer is None:
        return _no_picture(ctx)
    return _report(ctx, session, answer, doneness=False, context=text, explain=True)


# ---------------------------------------------------------------- session phrases that need no camera
def _step_phrase(ctx, name: str) -> Result:
    session = STORE.get()
    if session is None:
        ctx.say("There is no session. Say help me cook, or walk me through something.")
        return Result(ok=False, text="no session")
    if name == "end":
        STORE.end()
        ctx.card({"type": "cancelled", "id": "maker"})
        ctx.say("Session ended. Nothing was saved.")
        return Result(ok=True, text="ended")
    if name == "next":
        res = session.next()
        if res == EMPTY:
            ctx.say("This session has no steps. Say walk me through, and what you are doing.")
            return Result(ok=False, text="no steps")
        if res == LAST:
            ctx.card(session.card())
            ctx.say("That was the last step. Say end session when you are done.")
            return Result(ok=True, text="last step")
    elif not session.steps:
        ctx.say("This session has no steps yet.")
        return Result(ok=False, text="no steps")
    ctx.card(session.card())
    ctx.say(session.say_step())
    return Result(ok=True, text=session.say_step())


def run(ctx, text: str) -> Result:
    if kill.is_tripped():
        STORE.end()
        ctx.say("The camera is switched off.")
        return Result(ok=False, text="killed")
    name, m = _intent(text)
    if name is None:
        ctx.say("I did not catch that. Try next step, is this done, or end session.")
        return Result(ok=False, text="unknown")
    if name in ("cook", "walk", "build"):
        arg = (m.group("arg") or "").strip()
        kind = "cook" if name == "cook" or (name == "walk" and looks_like_cooking(arg)) else "build"
        return _start(ctx, kind, arg)
    if name in ("next", "repeat", "end"):
        return _step_phrase(ctx, name)
    return _check(ctx, text, name, m)


SPEC = FeatureSpec(
    id=FEATURE_ID, title="Maker helper", icon="build", default_fps=SNAPSHOT_FPS, phrases=[p for _n, p, _s in INTENTS],
    needs_vision=True, cloud_capable=True, run=run,
    description="Step-by-step cooking, workshop and hardware help. Looks once each time you ask, never in between.")
SPEC._compiled = [_Gate(rx, needs) for _n, rx, needs in _RX]


def register() -> FeatureSpec:
    install_guards()
    return register_feature(SPEC)


register()
