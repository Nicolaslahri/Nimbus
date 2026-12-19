"""followup: conversation-window manager (talk again without the wake word, safely).

Class ``Followup`` is a FeatureProvider that owns the ConvState.

Opening (bus events, or direct calls from the pipeline):
  * ``tts.start{text}``  remembers the reply text; an open window is closed
    quietly (the reply replaces it) and reopened by tts.end.
  * ``tts.end``          opens the window (reason: reply).
  * ``task.state{running}``  running=False opens it (unless TTS is about to
    speak, then tts.end does it).
  * ``note_decision(d)`` ACT of a command arms "a reply is coming"; a follow-up
    ACT restarts a fresh window; IGNOREs inside the window shrink it and, after
    3 in a row, hard-close it; WAKE_ONLY arms a fixed 10 s window.
Closing: ``mode.changed`` to call/paused/privacy, ``mute``, phase SUSPENDED /
RECOVER / PTT, 3 ignores in a row, or expiry.

Expiry is owned by the PhaseMachine: this class fires ``followup_open`` with
``deadline_s`` = the adaptive window length and the core FOLLOWUP deadline
fires ``timeout``. ``phase.changed`` (old=followup, new=idle, why=timeout)
marks the logical window expired. If the machine is in SPEECH when a window
should open (or the user speaks inside it), the window is re-armed with the
remaining time when the phase returns to IDLE. ``tick()`` is only a safety
net for a missing PhaseMachine or a lost event: it never extends anything.

Window length = base (cfg.followup.base_s)
                + 3 s if the reply asked a question
                + 2 s if the last two follow-ups were both ACTed
                - 2 s per consecutive IGNORE, clamped to [min_s, max_s].

compute(ev) never grants acceptance: it reports openness (the addressee lowers
its act threshold and adds logit), a short-answer flag for pending questions
(via ``conv.pending_q``: 1.0 only when the reply was a question AND this
utterance is a short answer; third-person text such as "yeah, he does" does
not qualify) and reason codes. The raw ConvState (incl. last_text/last_reply
for the lexical continuation check) is available from ``conv_state()`` and is
also written onto ``ev.conv``.

State is one dataclass guarded by one lock that is only held while copying or
assigning; phase-machine calls and bus publishes happen outside it.
"""
from __future__ import annotations

import dataclasses
import re
import threading
import unicodedata
from typing import Optional

from .core import (ConvState, Ctx, Evidence, Event, FeatureSet, Health, Mode, Phase,
                   Reason, StageBase, Verdict, register)

__all__ = ["Followup", "window_length", "looks_like_question", "is_short_answer",
           "WAKE_ONLY_S", "MAX_IGNORES", "STREAK_STEP_S", "QUESTION_BONUS_S",
           "ACTED_BONUS_S", "ANSWER_WORDS", "EXPIRED_NOTE_S"]

WAKE_ONLY_S = 10.0
MAX_IGNORES = 3
STREAK_STEP_S = 2.0
QUESTION_BONUS_S = 3.0
ACTED_BONUS_S = 2.0
EXPIRED_NOTE_S = 10.0       # followup_expired reason is attached for this long after expiry
TTS_MAX_S = 180.0           # a lost tts.end must not block the window for ever
TASK_MAX_S = 1800.0         # same for a lost task.state(running=False)
SPEECH_STUCK_S = 30.0       # tick() overrides a phase machine stuck in SPEECH after this
SAFETY_GRACE_S = 1.0        # tick() backstop if the phase machine never fired the timeout
ANSWER_MAX_WORDS = 8
NEVER = 1e9
_OWN = "followup:"          # why-prefix of phase events fired by this class

_QUESTION_RE = re.compile(
    r"(\?|؟|？)\s*[\"')\]]*\s*$"
    r"|\b(which|kaun\s*sa|kaun\s*si|kaunsa|kaunsi|kaun\s*se|do you want|would you like|"
    r"should i|shall i|want me to|kya aap|kya main|chahiye|chahoge|chahenge)\b",
    re.IGNORECASE)

ANSWER_WORDS = frozenset({
    # yes / no
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "no", "nope", "nah", "please",
    "haan", "han", "ha", "haa", "ji", "hanji", "haanji", "theek", "thik", "accha", "achha",
    "nahi", "nahin", "na", "mat", "karo", "kar", "do", "dena", "de", "sahi",
    "हाँ", "हां", "हा", "जी", "नहीं", "नही", "ना", "ठीक", "अच्छा", "कर", "दो", "करो",
    # choice words
    "first", "second", "third", "fourth", "last", "one", "two", "three", "four", "five",
    "six", "seven", "eight", "nine", "ten", "this", "that", "both", "neither", "either",
    "the", "option", "number", "none", "all", "any", "latest", "next", "previous",
    "pehla", "pehle", "dusra", "doosra", "teesra", "chautha", "aakhri", "ek", "do",
    "teen", "char", "paanch", "yeh", "ye", "woh", "wo", "dono", "koi", "sab", "wala", "wali",
    "पहला", "दूसरा", "तीसरा", "आखिरी", "एक", "दो", "तीन", "चार", "पांच", "यह", "वो", "दोनों",
    "and", "or", "aur", "ya", "to", "toh", "bhi", "only", "just", "right", "correct",
    "go", "ahead", "do", "it", "that's", "thats", "sounds", "good", "fine", "cancel",
})
_NUM_RE = re.compile(r"^\d+([.,:]\d+)?(st|nd|rd|th)?$")
# third-person starters: "yeah, he does", "she said", "woh bol raha tha"
THIRD_PERSON = frozenset({
    "he", "she", "they", "his", "her", "their", "him", "them", "he's", "she's", "they're",
    "woh", "wo", "usne", "unhone", "uska", "uski", "unka", "iska", "isne", "vo",
    "वो", "उसने", "उन्होंने", "उसका", "उसकी",
})
_FILLERS = frozenset({"yeah", "yes", "yep", "haan", "han", "ha", "ji", "no", "nahi", "nope",
                      "well", "oh", "hmm", "acha", "accha", "achha", "so", "and", "but",
                      "हाँ", "हां", "जी", "नहीं", "अच्छा"})
_WORD_RE = re.compile(r"[\w']+", re.UNICODE)


def _words(text: str) -> list[str]:
    t = unicodedata.normalize("NFKC", text or "").lower()
    return _WORD_RE.findall(t)


def looks_like_question(reply: str) -> bool:
    """True when the assistant's last reply asked the user something."""
    if not reply or not reply.strip():
        return False
    tail = reply.strip()[-160:]
    return bool(_QUESTION_RE.search(tail))


def is_short_answer(text: str) -> bool:
    """Short (<=8 words) reply built from yes/no/number/choice words, not about a
    third person. Used only in pending-question mode and never grants acceptance."""
    ws = _words(text)
    if not ws or len(ws) > ANSWER_MAX_WORDS:
        return False
    # skip leading fillers, then a third-person subject disqualifies ("yeah, he does")
    i = 0
    while i < len(ws) and ws[i] in _FILLERS and i < len(ws) - 1:
        i += 1
    if ws[i] in THIRD_PERSON or any(w in THIRD_PERSON for w in ws[:3]):
        return False
    good = sum(1 for w in ws if w in ANSWER_WORDS or _NUM_RE.match(w))
    return good >= max(1, (len(ws) + 1) // 2)


def window_length(cfg_follow, *, pending_q: bool, last_two_acted: bool, ignore_streak: int) -> float:
    """Adaptive window length in seconds (see module docstring)."""
    lo = float(cfg_follow.min_s)
    hi = max(lo, float(cfg_follow.max_s))
    s = float(cfg_follow.base_s)
    if pending_q:
        s += QUESTION_BONUS_S
    if last_two_acted:
        s += ACTED_BONUS_S
    s -= STREAK_STEP_S * max(0, int(ignore_streak))
    return max(lo, min(hi, s))


@dataclasses.dataclass
class _State:
    open: bool = False
    opened_at: float = 0.0          # start of the current logical window
    deadline: float = 0.0           # logical expiry (clock time)
    length_s: float = 0.0
    armed: bool = False             # PhaseMachine currently holds FOLLOWUP for us
    closed_at: float = 0.0          # when the last window ended (expiry: its deadline)
    closed_reason: str = ""
    reply_t: Optional[float] = None  # when the reply finished / task finished
    pending_q: bool = False
    last_text: str = ""
    last_reply: str = ""
    task_running: bool = False
    tts_active: bool = False
    tts_t: float = 0.0
    task_t: float = 0.0
    ignore_streak: int = 0
    acted: tuple = ()               # outcomes of recent follow-ups (True = ACT), last 2
    reply_expected: bool = False    # an ACT happened; its reply will open the window
    mode: str = "active"
    muted_until: Optional[float] = None     # None = not muted; NEVER = until unmute
    opens: int = 0
    closes: int = 0


@register("followup")
class Followup(StageBase):
    name = "followup"

    def __init__(self, ctx: Optional[Ctx] = None, phase=None):
        super().__init__(ctx)
        self._lock = threading.Lock()
        self._s = _State()
        self._pm = phase
        self._unsubs: list = []
        self._cfg = ctx.cfg if ctx is not None else None
        if ctx is not None:
            self._cfg = ctx.cfg

    # -- wiring ----------------------------------------------------------
    def set_phase_machine(self, pm) -> None:
        self._pm = pm

    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        self._cfg = ctx.cfg
        self._unsubscribe()
        for topic, fn in (("tts.start", self._on_tts_start), ("tts.end", self._on_tts_end),
                          ("task.state", self._on_task), ("mode.changed", self._on_mode),
                          ("mute", self._on_mute), ("phase.changed", self._on_phase),
                          ("reply", self._on_reply)):
            self._unsubs.append(ctx.bus.subscribe(topic, fn))

    def stop(self) -> None:
        self._unsubscribe()
        super().stop()

    def _unsubscribe(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []

    def reset(self) -> None:
        """Supervisor reset: drop the window and the conversation, never wedge."""
        self._close("reset")
        with self._lock:
            s = self._s
            s.reply_expected = False
            s.ignore_streak = 0
            s.acted = ()
            s.tts_active = False
            s.task_running = False

    # -- helpers ---------------------------------------------------------
    def _now(self) -> float:
        return self.ctx.clock.now() if self.ctx is not None else 0.0

    def _follow_cfg(self):
        from .core import FollowCfg
        return self._cfg.followup if self._cfg is not None else FollowCfg()

    def _blocked(self, s: _State, now: float) -> bool:
        if s.mode in ("call", "paused", "privacy"):
            return True
        return s.muted_until is not None and now < s.muted_until

    def _length(self, s: _State) -> float:
        return window_length(self._follow_cfg(), pending_q=s.pending_q,
                             last_two_acted=len(s.acted) >= 2 and all(s.acted[-2:]),
                             ignore_streak=s.ignore_streak)

    def _pm_phase(self) -> Optional[Phase]:
        pm = self._pm
        try:
            return pm.phase if pm is not None else None
        except Exception:
            return None

    def _arm_pm(self, remaining: float, why: str) -> None:
        """Make the core machine enforce `remaining` seconds of FOLLOWUP."""
        pm = self._pm
        if pm is None:
            return
        try:
            ph = pm.phase
            if ph is Phase.FOLLOWUP:
                pm.fire(Event.followup_close, _OWN + "rearm")
                ph = pm.phase
            if ph in (Phase.IDLE, Phase.SPEECH):
                if ph is Phase.SPEECH:
                    return        # re-armed when the phase returns to IDLE
                new = pm.fire(Event.followup_open, _OWN + why, deadline_s=max(0.05, remaining))
                armed = new is Phase.FOLLOWUP
            else:
                armed = False
        except Exception:
            self.counters["pm_error"] += 1
            armed = False
        with self._lock:
            self._s.armed = armed

    def _release_pm(self, why: str) -> None:
        pm = self._pm
        if pm is None:
            return
        try:
            if pm.phase is Phase.FOLLOWUP:
                pm.fire(Event.followup_close, _OWN + why)
        except Exception:
            self.counters["pm_error"] += 1
        with self._lock:
            self._s.armed = False

    # -- open / close ----------------------------------------------------
    def open_window(self, why: str = "reply", *, length_s: Optional[float] = None,
                    keep_streak: bool = False) -> bool:
        """Open (or restart, fresh base) the window. Returns False if blocked."""
        now = self._now()
        with self._lock:
            s = self._s
            if self._blocked(s, now):
                self.counters["open_blocked"] += 1
                return False
            if not keep_streak:
                s.ignore_streak = 0
            L = float(length_s) if length_s is not None else self._length(s)
            s.open = True
            s.opened_at = now
            s.length_s = L
            s.deadline = now + L
            s.reply_expected = False
            s.opens += 1
            if why in ("reply", "task_done", "wake_only"):
                s.reply_t = now
            self.counters["open"] += 1
        self._arm_pm(L, "open")
        self.beat()
        return True

    def _close(self, reason: str, *, expired: bool = False) -> None:
        now = self._now()
        with self._lock:
            s = self._s
            was = s.open
            if was:
                s.open = False
                s.closed_reason = reason
                s.closed_at = s.deadline if expired else now
                s.closes += 1
                self.counters["close_" + reason] += 1
        if not expired:
            self._release_pm(reason)
        else:
            with self._lock:
                self._s.armed = False

    # -- bus handlers ----------------------------------------------------
    def _on_tts_start(self, p: dict) -> None:
        text = str(p.get("text", "") or "")
        with self._lock:
            s = self._s
            s.tts_active = True
            s.tts_t = self._now()
            # no text: do not let a stale question from an older reply turn into pending_q
            s.last_reply = text
            s.pending_q = looks_like_question(text)
            was_open = s.open
        if was_open:
            self._close("reply_started")

    def _on_reply(self, p: dict) -> None:
        """A reply that was shown, not spoken (Nimbus answers in text): same conversation effects as a
        spoken one (a question expects an answer, the window opens), without any speaking state."""
        text = str(p.get("text", "") or "")
        with self._lock:
            s = self._s
            s.last_reply = text
            s.pending_q = looks_like_question(text)
        self.open_window("reply")

    def _on_tts_end(self, p: dict) -> None:
        with self._lock:
            s = self._s
            s.tts_active = False
            s.pending_q = looks_like_question(s.last_reply)
        self.open_window("reply")

    def _expire_stale(self, now: float) -> None:
        """Lost end-events never wedge the conversation: flags time out."""
        with self._lock:
            s = self._s
            if s.tts_active and now - s.tts_t > TTS_MAX_S:
                s.tts_active = False
                self.counters["tts_expired"] += 1
            if s.task_running and now - s.task_t > TASK_MAX_S:
                s.task_running = False
                self.counters["task_expired"] += 1

    def _on_task(self, p: dict) -> None:
        run = p.get("running")
        if run is None:
            run = str(p.get("state", "")).lower() in ("running", "busy", "active", "started",
                                                       "start", "working")
        running = bool(run)
        now = self._now()
        self._expire_stale(now)
        with self._lock:
            s = self._s
            if running and not s.task_running:
                s.task_t = now
            s.task_running = running
            speaking = s.tts_active
            s.pending_q = looks_like_question(s.last_reply) if not running else s.pending_q
        if not running and not speaking:
            self.open_window("task_done")

    def _on_mode(self, p: dict) -> None:
        raw = p.get("mode") or p.get("new") or ""
        mode = raw.value if isinstance(raw, Mode) else str(raw).lower()
        with self._lock:
            self._s.mode = mode or "active"
        if mode in ("call", "paused", "privacy"):
            self._close("call" if mode == "call" else mode)

    def _on_mute(self, p: dict) -> None:
        on = p.get("on", p.get("muted", True))
        secs = p.get("secs", p.get("seconds", p.get("s")))
        now = self._now()
        try:
            secs = None if secs is None else float(secs)
        except (TypeError, ValueError):
            secs = 300.0                       # unreadable duration: bounded mute, never raise
        if not on or (secs is not None and secs <= 0 and "on" not in p):
            with self._lock:
                self._s.muted_until = None
            return
        until = NEVER if secs is None else now + secs
        with self._lock:
            self._s.muted_until = until
        self._close("mute")

    def _on_phase(self, p: dict) -> None:
        why = str(p.get("why", ""))
        if why.startswith(_OWN):
            return
        old, new = str(p.get("old", "")), str(p.get("new", ""))
        if new in ("suspended", "recover", "ptt"):
            self._close("suspended" if new != "ptt" else "ptt")
            return
        if new == "idle":
            with self._lock:
                s = self._s
                is_open, deadline = s.open, s.deadline
            if not is_open:
                return
            now = self._now()
            if old == "followup" and why == "forced_idle":
                self._close("forced_idle")
            elif old == "followup" and why == "timeout":
                self._close("expired", expired=True)
            elif now >= deadline:
                self._close("expired", expired=True)
            else:
                self._arm_pm(deadline - now, "rearm")     # speech ended inside the window

    # -- decisions from the pipeline ------------------------------------
    def note_decision(self, d, *, text: Optional[str] = None) -> None:
        """Feed the final decision for an utterance. `d` is a Decision (or any
        object with .verdict/.route/.text)."""
        verdict = getattr(d, "verdict", d)
        route = getattr(d, "route", "")
        txt = text if text is not None else getattr(d, "text", "")
        now = self._now()
        with self._lock:
            s = self._s
            is_open = s.open and now <= s.deadline
        if verdict is Verdict.WAKE_ONLY:
            self.open_window("wake_only", length_s=WAKE_ONLY_S)
        elif verdict is Verdict.ACT:
            with self._lock:
                s = self._s
                if txt:
                    s.last_text = txt
                s.ignore_streak = 0
                if is_open or route == "followup":
                    s.acted = (s.acted + (True,))[-2:]
                else:
                    s.reply_expected = route not in ("barge", "ptt") or s.reply_expected
                    s.acted = ()
            if is_open:
                self.open_window("followup_act", keep_streak=False)
        elif verdict is Verdict.IGNORE:
            if not is_open:
                return
            with self._lock:
                s = self._s
                s.ignore_streak += 1
                streak = s.ignore_streak
                s.acted = (s.acted + (False,))[-2:]
            if streak >= MAX_IGNORES:
                self._close("ignore_streak")
            else:
                self._shrink()
        elif verdict is Verdict.INTERRUPT:
            self._close("interrupt")

    def _shrink(self) -> None:
        now = self._now()
        with self._lock:
            s = self._s
            L = self._length(s)
            elapsed = now - s.opened_at
            remaining = L - elapsed
            if remaining <= 0.0:
                expire = True
            else:
                expire = False
                s.length_s = L
                s.deadline = s.opened_at + L
        if expire:
            self._close("expired", expired=False)
        else:
            self._arm_pm(remaining, "shrink")

    # -- ticking (safety net only) --------------------------------------
    def tick(self) -> None:
        """Backstop: if the logical deadline passed and nothing expired it (no
        PhaseMachine, or a lost event), close. Never extends a window."""
        now = self._now()
        self._expire_stale(now)
        with self._lock:
            s = self._s
            late = s.open and now > s.deadline + SAFETY_GRACE_S
        if not late:
            return
        ph = self._pm_phase()
        if ph is Phase.SPEECH and now <= s.deadline + SPEECH_STUCK_S:
            return
        self.counters["tick_expire"] += 1
        self._close("expired", expired=ph is not Phase.FOLLOWUP)
        if ph is Phase.FOLLOWUP:
            self._release_pm("expired")

    # -- views -----------------------------------------------------------
    def conv_state(self, ref: Optional[float] = None) -> ConvState:
        """Snapshot of the conversation as a ConvState (copy, safe anywhere)."""
        now = self._now()
        with self._lock:
            s = dataclasses.replace(self._s)
        return self._to_conv(s, now if ref is None else ref)

    def _window_open_at(self, s: _State, t0: float, t1: float) -> bool:
        """Did an utterance spanning [t0, t1] start inside a window (open now, or
        one that expired while the utterance was being decoded)?"""
        if s.open:
            return t0 <= s.deadline and t1 >= s.opened_at - 0.5
        if s.closed_reason == "expired" and s.closed_at > 0:
            return t0 <= s.closed_at and t1 >= s.opened_at - 0.5
        return False

    def _to_conv(self, s: _State, ref: float, *, open_: Optional[bool] = None) -> ConvState:
        o = s.open and ref <= s.deadline if open_ is None else open_
        since = NEVER if s.reply_t is None else max(0.0, ref - s.reply_t)
        return ConvState(followup_open=bool(o), since_reply_s=since, pending_q=bool(s.pending_q),
                         last_text=s.last_text, last_reply=s.last_reply,
                         task_running=s.task_running, tts_active=s.tts_active,
                         ignore_streak=s.ignore_streak)

    def snapshot(self) -> dict:
        now = self._now()
        with self._lock:
            s = dataclasses.replace(self._s)
        return {"open": s.open, "remaining": max(0.0, s.deadline - now) if s.open else 0.0,
                "length_s": s.length_s, "pending_q": s.pending_q,
                "ignore_streak": s.ignore_streak, "closed_reason": s.closed_reason,
                "armed": s.armed, "opens": s.opens, "closes": s.closes}

    # -- FeatureProvider -------------------------------------------------
    def compute(self, ev: Evidence) -> FeatureSet:
        self.tick()
        self.beat()
        now = self._now()
        utt = ev.utt
        t1 = utt.t1 if utt.t1 and utt.t1 > 0 else now
        t0 = utt.t0 if utt.t0 and utt.t0 > 0 else t1
        text = (ev.tr.text if ev.tr is not None else "") or ""
        with self._lock:
            s = dataclasses.replace(self._s)
        in_window = self._window_open_at(s, t0, t1)
        # blocked modes never count as open (the addressee also has hard rules there)
        if ev.mode in (Mode.CALL, Mode.PAUSED, Mode.PRIVACY):
            in_window = False
        conv = self._to_conv(s, t0, open_=in_window)
        answer = bool(in_window and conv.pending_q and is_short_answer(text))
        # keep ev.conv in step so lexical sees last_text / last_reply / pending_q
        try:
            c = ev.conv
            c.followup_open, c.since_reply_s = conv.followup_open, conv.since_reply_s
            c.pending_q, c.last_text, c.last_reply = conv.pending_q, conv.last_text, conv.last_reply
            c.task_running, c.tts_active, c.ignore_streak = (
                conv.task_running, conv.tts_active, conv.ignore_streak)
        except Exception:
            pass
        values = {
            "conv.followup_open": 1.0 if in_window else 0.0,
            "conv.since_reply_s": float(conv.since_reply_s),
            "conv.pending_q": 1.0 if answer else 0.0,
        }
        reasons: list[Reason] = []
        if in_window:
            left = max(0.0, s.deadline - t0) if s.open else 0.0
            reasons.append(Reason("followup_open", "followup", 0.3,
                                  f"len={s.length_s:.1f}s left={left:.1f}s streak={s.ignore_streak}"
                                  + (" answer" if answer else "")))
        elif (s.closed_reason == "expired" and s.closed_at > 0 and s.reply_t is not None
              and 0.0 <= t0 - s.closed_at <= EXPIRED_NOTE_S):
            reasons.append(Reason("followup_expired", "followup", -0.2,
                                  f"{t0 - s.closed_at:.1f}s after window"))
        return FeatureSet(values, tuple(reasons), None)

    def health(self) -> Health:
        h = super().health()
        h.counters.update({"opens": self._s.opens, "closes": self._s.closes})
        return h
