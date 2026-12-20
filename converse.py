"""Follow-up conversation window and barge-in for the Nimbus voice loop.

After Nimbus asks or answers something, the microphone stays "open" for a few seconds: the next thing said needs no
wake word. It goes first to the skill that just spoke (yes/no, "the second one" out of a list, free text), and only
if that skill cannot use it does normal routing take over. If the user talks over Nimbus while it speaks, speech
stops at once (barge-in) and the window opens for what they say.

Everything here is plain Python with an injectable clock, so the state machine is tested without audio:

    IDLE  --on_say / expect-->  LISTENING  (window open, closes after window_secs of quiet)
    IDLE  --on_say (tts on)-->  SPEAKING   --speech_done-->  LISTENING
    SPEAKING --barge_in-->  LISTENING
    LISTENING --route() consumed / close() / idle expiry-->  IDLE

Config (config.json, all optional):  "converse": {"enabled": true, "window_secs": 8, "grace_secs": 4,
    "after_answers": true, "barge_in": true, "tts": false}
Spoken output ("tts") is off by default: Nimbus answers in cards and text unless you turn it on. Only the standard
library is used, so voice/listen.py can import BargeInDetector too.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

IDLE, SPEAKING, LISTENING = "idle", "speaking", "listening"

DEFAULTS = {"enabled": True, "window_secs": 8.0, "grace_secs": 4.0, "after_answers": True, "barge_in": True,
            "tts": False}


def settings(cfg: dict | None) -> dict:
    """The converse settings: defaults, then the user's "converse" block (values of the wrong type are ignored)."""
    s = dict(DEFAULTS)
    raw = (cfg or {}).get("converse")
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k not in s:
                continue
            if isinstance(s[k], bool):
                if isinstance(v, bool):
                    s[k] = v
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                s[k] = float(v)
    s["window_secs"] = min(60.0, max(1.0, float(s["window_secs"])))
    s["grace_secs"] = min(30.0, max(0.0, float(s["grace_secs"])))
    return s


# ---------------------------------------------------------------- understanding short answers
_YES = re.compile(r"^(?:yes|yeah|yep|yup|ya|sure|ok|okay|alright|correct|right|affirmative|confirm(?:ed)?|"
                  r"go ahead|do it|go for it|please do|sounds good|haan|ha|han|theek hai)\b", re.I)
_NO = re.compile(r"^(?:no|nope|nah|negative|don'?t|do not|cancel|never ?mind|not now|stop|forget it|leave it|"
                 r"nahi|nahin|mat)\b", re.I)


def parse_yes_no(text: str) -> bool | None:
    """True for yes, False for no, None when it is neither ("what's the weather")."""
    t = re.sub(r"^\W+", "", text.strip().lower())
    if _NO.match(t):
        return False
    if _YES.match(t):
        return True
    return None


_ORD = {"first": 1, "1st": 1, "one": 1, "second": 2, "2nd": 2, "two": 2, "third": 3, "3rd": 3, "three": 3,
        "fourth": 4, "4th": 4, "four": 4, "fifth": 5, "5th": 5, "five": 5, "sixth": 6, "6th": 6, "six": 6,
        "seventh": 7, "7th": 7, "seven": 7, "eighth": 8, "8th": 8, "eight": 8, "ninth": 9, "9th": 9, "nine": 9,
        "tenth": 10, "10th": 10, "ten": 10}
_LAST = re.compile(r"\b(?:the )?(?:last|final|bottom)(?: one)?\b", re.I)
_FILLER = {"please", "i", "want", "take", "pick", "choose", "go", "with", "ill", "i'll", "the", "one", "um", "uh"}
_POLITE = {"please", "the", "i", "want", "take", "pick", "choose", "um", "uh", "ill", "i'll", "go", "with"}
_FIRST_ONLY = re.compile(r"^\W*(?:the )?(?:top|first|1st)(?: one)?\W*$", re.I)


def option_label(opt: Any) -> str:
    return str(opt.get("label", "")) if isinstance(opt, dict) else str(opt)


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", s.lower())


def resolve_choice(text: str, options: list) -> int | None:
    """Which option (0-based) did the user pick: "the second", "number 2", "2", "last one", or its name."""
    n = len(options)
    if not n:
        return None
    t = text.strip().lower()
    ws = _words(t)
    if _LAST.search(t) and not [w for w in _words(_LAST.sub(" ", t)) if w not in _FILLER]:
        return n - 1
    # ordinals / numbers, but only when the phrase is about position, not a name that contains "one" or "two"
    names = [_words(option_label(o)) for o in options]
    picks = []
    for i, w in enumerate(ws):
        if w.isdigit():
            picks.append(int(w))
        elif w in _ORD and not any(w in nm for nm in names):
            # "one" is also a pronoun ("the green one"): a number only when alone or after "number"/"option"
            if w == "one" and not (len([x for x in ws if x not in _POLITE]) == 1 or
                                   (i and ws[i - 1] in ("number", "option", "choice", "pick", "item", "no"))):
                continue
            picks.append(_ORD[w])
    if len(picks) == 1 and 1 <= picks[0] <= n:
        return picks[0] - 1
    if _FIRST_ONLY.match(t):
        return 0
    # by name: all words of the label said, or a close fuzzy match, and no other option fits as well
    scored = []
    for i, nm in enumerate(names):
        label = " ".join(nm)
        if not label:
            continue
        score = 0.0
        if label in " ".join(ws):
            score = 1.0
        else:
            hit = sum(1 for w in nm if w in ws)
            score = hit / len(nm) if hit and len(nm) else 0.0
            score = max(score, difflib.SequenceMatcher(None, label, " ".join(ws)).ratio() * 0.9)
        scored.append((score, i))
    scored.sort(reverse=True)
    if scored and scored[0][0] >= 0.6 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.15):
        return scored[0][1]
    # one distinctive word ("the red one"): fine when exactly one option has it
    said = {w for w in ws if w not in _FILLER and len(w) > 2}
    having = [i for i, nm in enumerate(names) if said & set(nm)]
    return having[0] if len(having) == 1 else None


# ---------------------------------------------------------------- what the skill that just spoke expects
@dataclass
class Answer:
    """What the user said, as the skill that asked can read it."""
    kind: str            # "yes_no" | "choice" | "text"
    text: str            # exactly what was heard
    value: Any = None    # yes_no: True/False; choice: the option; text: the text
    index: int | None = None  # choice: 0-based position


@dataclass
class Expect:
    kind: str                       # "yes_no" | "choice" | "text" | "pick" (the skill reads every short answer itself)
    skill: str = ""                 # who asked (shown in the UI and logs)
    question: str = ""
    options: list | None = None     # choice: strings or {"label": ..., "request": ...}
    on_answer: Callable[[Answer], Any] | None = None   # True = handled, str = run this request, None = default


@dataclass
class Route:
    """What the daemon should do with an utterance heard while the window was open."""
    consumed: bool = False   # the skill took it; nothing more to run
    request: str = ""        # otherwise: run this as the user's request
    how: str = "follow-up"
    skill: str = ""
    plain: bool = False      # a bare follow-up after an answer (no question was open): the daemon may still doubt it


class Converse:
    """The follow-up window. All time comes from `clock`, so tests drive it with a fake one."""

    def __init__(self, cfg: dict | None = None, emit: Callable[[str, Any], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, speaker: "Speaker | None" = None) -> None:
        self.cfg = settings(cfg)
        self._emit = emit or (lambda ev, data: None)
        self.clock = clock
        self.speaker = speaker
        self._lock = threading.RLock()
        self._state = IDLE
        self._deadline = 0.0
        self._hold = False          # the user is talking right now: the window does not run out
        self._exp: Expect | None = None
        self.last_said = ""
        self.last_skill = ""
        self.stats = {"windows": 0, "follow_ups": 0, "barge_ins": 0, "expired": 0}

    # ---- state
    @property
    def state(self) -> str:
        with self._lock:
            self._expire()
            return self._state

    @property
    def expects(self) -> Expect | None:
        with self._lock:
            self._expire()
            return self._exp

    def remaining(self) -> float:
        with self._lock:
            self._expire()
            return max(0.0, self._deadline - self.clock()) if self._state == LISTENING else 0.0

    def snapshot(self) -> dict:
        with self._lock:
            self._expire()
            e = self._exp
            return {"state": self._state, "secs": round(self.remaining(), 1),
                    "expects": e.kind if e else "", "skill": (e.skill if e else "") or self.last_skill,
                    "options": [option_label(o) for o in (e.options or [])] if e else []}

    def _set(self, state: str) -> None:
        changed = state != self._state
        self._state = state
        if changed:
            self.push()

    def push(self) -> None:
        """Tell the bar (the listening ring) and the voice process (barge-in on/off) where things stand."""
        try:
            self._emit("converse", self.snapshot_unlocked())
        except Exception:  # noqa: BLE001  (a broken UI must never break listening)
            pass

    def snapshot_unlocked(self) -> dict:
        e = self._exp
        return {"state": self._state,
                "secs": round(max(0.0, self._deadline - self.clock()), 1) if self._state == LISTENING else 0.0,
                "expects": e.kind if e else "", "skill": (e.skill if e else "") or self.last_skill,
                "options": [option_label(o) for o in (e.options or [])] if e else [],
                "barge_in": bool(self.cfg["barge_in"])}

    def _expire(self) -> bool:
        if self._state == LISTENING and not self._hold and self.clock() >= self._deadline:
            self.stats["expired"] += 1
            self._exp = None
            self._set(IDLE)
            return True
        return False

    def tick(self) -> bool:
        """Call every few hundred ms: lets the window run out (and the ring go away) without any new event."""
        with self._lock:
            return self._expire()

    # ---- Nimbus speaks
    def on_say(self, text: str, skill: str = "") -> None:
        """Nimbus said something (the "say" event). Speaks it when spoken output is on, then opens the window."""
        if not self.cfg["enabled"] or not str(text).strip():
            return
        with self._lock:
            self.last_said = str(text)
            if skill:
                self.last_skill = skill
            if self.cfg["tts"] and self.speaker is not None and self.speaker.available:
                self._hold = False
                self._set(SPEAKING)
                self.speaker.speak(str(text), done=self.speech_done)
                return
            if self.cfg["after_answers"] or self._exp:
                self._open()

    def expect(self, kind: str, *, skill: str = "", question: str = "", options: list | None = None,
               on_answer: Callable[[Answer], Any] | None = None) -> None:
        """The skill that just spoke asked something: the next utterance is probably the answer."""
        if not self.cfg["enabled"]:
            return
        with self._lock:
            self._exp = Expect(kind, skill, question or self.last_said, list(options) if options else None, on_answer)
            self.last_skill = skill or self.last_skill
            if self._state == IDLE:
                self._open()
            else:
                self.push()

    def drop_expect(self, skill: str) -> None:
        """The question was answered another way (a click): do not let it eat the next thing said."""
        with self._lock:
            if self._exp is not None and self._exp.skill == skill:
                self._exp = None

    def after_answer(self, skill: str = "") -> None:
        """A task ended with an answer: keep listening a little, unless an open question is already waiting."""
        if not (self.cfg["enabled"] and self.cfg["after_answers"]):
            return
        with self._lock:
            if skill:
                self.last_skill = skill
            if self._state == IDLE:
                self._open()

    def speech_done(self) -> None:
        """Spoken output finished (or was cut): the window opens now."""
        with self._lock:
            if self._state == SPEAKING:
                self._open()

    def _open(self) -> None:
        self._deadline = self.clock() + self.cfg["window_secs"]
        self._hold = False
        if self._state != LISTENING:
            self.stats["windows"] += 1
        was = self._state
        self._state = LISTENING
        if was != LISTENING:
            self.push()

    # ---- the user talks
    def voice_activity(self, speaking: bool) -> None:
        """The mic hears speech starting/stopping: the window waits while someone talks and then allows for transcription."""
        with self._lock:
            if self._state != LISTENING:
                return
            self._hold = bool(speaking)
            if not speaking:
                self._deadline = max(self._deadline, self.clock() + self.cfg["grace_secs"])

    def barge_in(self) -> bool:
        """The user spoke over Nimbus: stop talking now and listen. False if there was nothing to interrupt."""
        with self._lock:
            if self._state != SPEAKING or not self.cfg["barge_in"]:
                return False
            if self.speaker is not None:
                self.speaker.stop()
            self.stats["barge_ins"] += 1
            self._open()
            self._hold = True  # they are mid-sentence: voice_activity(False) releases it
            self.push()
            return True

    def close(self, reason: str = "") -> None:
        with self._lock:
            if self._state == SPEAKING and self.speaker is not None:
                self.speaker.stop()
            self._exp = None
            self._hold = False
            self._set(IDLE)

    def route(self, text: str) -> Route | None:
        """An utterance arrived while the mic was listening for a follow-up. None = not ours (normal routing)."""
        text = text.strip()
        with self._lock:
            self._expire()
            if self._state != LISTENING or not text:
                return None
            e, self._exp = self._exp, None
            skill = (e.skill if e else "") or self.last_skill
            self._hold = False
            self._set(IDLE)  # a reply the skill speaks next opens a new window
        if e is None:
            self.stats["follow_ups"] += 1
            return Route(request=text, how="follow-up", skill=skill, plain=True)
        r = self._route_expected(e, text, skill)
        if r is not None:
            self.stats["follow_ups"] += 1
        return r

    def _route_expected(self, e: Expect, text: str, skill: str) -> Route | None:
        ans: Answer | None = None
        if e.kind == "yes_no":
            v = parse_yes_no(text)
            if v is not None:
                ans = Answer("yes_no", text, v)
        elif e.kind == "choice":
            i = resolve_choice(text, e.options or [])
            if i is not None:
                ans = Answer("choice", text, (e.options or [])[i], i)
        elif e.kind == "pick":   # a list the skill reads itself: a number, a size, a brand or something else entirely
            if len(text.split()) <= 14:
                ans = Answer("text", text, text)
        elif len(text.split()) <= 12:  # free text: an answer is short, a long sentence is a request of its own
            ans = Answer("text", text, text)
        if ans is None:  # the skill cannot use it: normal routing decides
            return None
        if e.on_answer is not None:
            try:
                res = e.on_answer(ans)
            except Exception:  # noqa: BLE001  (a skill's bug must not eat the user's words)
                res = None
            if res is True:
                return Route(consumed=True, how="follow-up", skill=skill)
            if isinstance(res, str) and res.strip():
                return Route(request=res.strip(), how="follow-up", skill=skill)
        if ans.kind == "choice":
            opt = ans.value
            req = (opt.get("request") if isinstance(opt, dict) else None) or option_label(opt)
            return Route(request=str(req), how="follow-up", skill=skill)
        return Route(request=text, how="follow-up", skill=skill)


# ---------------------------------------------------------------- barge-in: voice over Nimbus's own speech
class BargeInDetector:
    """Decides, frame by frame, whether the user is talking over Nimbus rather than the speakers bleeding into the mic.

    Echo suppression: while Nimbus speaks, the level its own voice reaches the mic with is learned (the first
    `grace_ms` always count as echo, then a slowly decaying peak of every quiet-enough frame). A barge-in needs
    `hold_ms` of frames above max(min_level, echo * ratio): with a headset the echo is near zero and `min_level`
    rules; with speakers the user simply has to be clearly louder than the echo.
    """

    def __init__(self, frame_ms: int = 20, min_level: float = 0.03, ratio: float = 2.5, grace_ms: int = 300,
                 hold_ms: int = 120) -> None:
        self.frame_ms, self.min_level, self.ratio = frame_ms, min_level, ratio
        self.grace_frames = max(1, grace_ms // frame_ms)
        self.hold_frames = max(1, hold_ms // frame_ms)
        self.reset()

    def reset(self) -> None:
        """Call when speech starts."""
        self.seen = 0
        self.echo = 0.0
        self.run = 0

    @property
    def threshold(self) -> float:
        return max(self.min_level, self.echo * self.ratio)

    def feed(self, rms: float) -> bool:
        self.seen += 1
        if self.seen <= self.grace_frames:
            self.echo = max(self.echo, rms)
            return False
        if rms > self.threshold:
            self.run += 1
            return self.run >= self.hold_frames
        self.run = 0
        self.echo = max(rms, self.echo * 0.995)  # follows the speech volume up and (slowly) down
        return False


# ---------------------------------------------------------------- spoken output (OS adapters)
def speakable(text: str) -> str:
    """Text made fit to read aloud: no markdown marks, links or card glyphs."""
    t = re.sub(r"https?://\S+", "a link", str(text))
    t = re.sub(r"[`*_#>|~]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:600]


class Speaker:
    """Reads text aloud with what the OS has: speech-dispatcher or espeak on Linux, SAPI on Windows, `say` on macOS.
    One utterance at a time, in order; stop() cuts the current one and drops the rest. Without a voice installed,
    `available` is False and Nimbus stays silent (text only)."""

    def __init__(self, platform: str | None = None, which: Callable[[str], str | None] = shutil.which,
                 popen: Callable[..., Any] = subprocess.Popen, env: dict | None = None) -> None:
        self.platform = platform or sys.platform
        self._popen = popen
        self._env = env if env is not None else os.environ
        self._lock = threading.Lock()
        self._queue: list[tuple[str, Callable[[], None] | None]] = []
        self._proc: Any = None
        self._worker: threading.Thread | None = None
        self._gen = 0
        self.tool, self._cancel = self._pick(which)

    def _pick(self, which) -> tuple[str, list[str] | None]:
        if self.platform == "win32":
            return ("powershell", None) if which("powershell") or which("powershell.exe") else ("", None)
        if self.platform == "darwin":
            return ("say", None) if which("say") else ("", None)
        if which("spd-say"):
            return "spd-say", ["spd-say", "-S"]
        for t in ("espeak-ng", "espeak"):
            if which(t):
                return t, None
        return "", None

    @property
    def available(self) -> bool:
        return bool(self.tool)

    def command(self, text: str) -> tuple[list[str], dict]:
        """(argv, extra environment) for one utterance. Windows passes the text in the environment, not the command line."""
        t = speakable(text)
        if self.tool == "powershell":
            script = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                      "$s.Speak($env:NIMBUS_SAY)")
            return ["powershell", "-NoProfile", "-NonInteractive", "-Command", script], {"NIMBUS_SAY": t}
        if self.tool == "spd-say":
            return ["spd-say", "-w", "--", t], {}
        return [self.tool, "--", t], {}

    def speak(self, text: str, done: Callable[[], None] | None = None) -> bool:
        if not self.available or not speakable(text):
            if done:
                done()
            return False
        with self._lock:
            self._queue.append((text, done))
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, args=(self._gen,), daemon=True)
                self._worker.start()
        return True

    def _run(self, gen: int) -> None:
        while True:
            with self._lock:
                if gen != self._gen or not self._queue:
                    return
                text, done = self._queue.pop(0)
                last = not self._queue
            argv, extra = self.command(text)
            try:
                proc = self._popen(argv, env={**self._env, **extra}, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with self._lock:
                    self._proc = proc
                    cut = gen != self._gen
                if cut:  # stop() ran between the process starting and us recording it: it found nothing to cut
                    try:
                        proc.terminate()
                    except Exception:  # noqa: BLE001
                        pass
                proc.wait()
            except OSError:
                pass
            finally:
                with self._lock:
                    self._proc = None
            if gen == self._gen and done and last:
                done()

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._queue.clear()
            proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass
        if self._cancel:
            try:
                self._popen(self._cancel, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
            except OSError:
                pass
