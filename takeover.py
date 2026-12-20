"""Mouse take-over, hard pause/resume and step-by-step mode for a running task.

Gate     the state machine the task loop asks before each action (running / paused / stepping).
MouseWatch  polls the real pointer; movement the agent did not make pauses the Gate.
"""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time
from typing import Callable

TOLERANCE_PX = 6      # pointer may differ from where the agent left it by this much
GRACE_S = 0.15        # ignore the pointer this long after the agent moved it
POLL_HZ = 30
IDLE_S = 1.5          # the user is done with the mouse after this long without moving it
YIELD_LIMIT_S = 300.0  # give up waiting for a mouse that never rests
WAIT_LINE = "Waiting for you to finish with the mouse"

STEP_PHRASE = re.compile(r"\b(?:step[ -]by[ -]step|one step at a time)\b", re.I)
_PAUSE = re.compile(r"^\W*(?:nimbus\W+)?(?:pause|wait|hold on|hold up)\W*$", re.I)
_RESUME = re.compile(r"^\W*(?:nimbus\W+)?(?:continue|go on|resume|carry on|keep going)\W*$", re.I)
_NEXT = re.compile(r"^\W*(?:nimbus\W+)?(?:next|ok|okay|yes|go ahead)\W*$", re.I)
_SKIP = re.compile(r"^\W*(?:nimbus\W+)?skip(?: it| that| this)?\W*$", re.I)


def wants_step_mode(text: str) -> bool:
    return bool(STEP_PHRASE.search(text or ""))


def parse_voice(text: str) -> str | None:
    """'pause' | 'resume' | 'next' | 'skip' for a spoken control word, else None."""
    for name, rx in (("pause", _PAUSE), ("resume", _RESUME), ("next", _NEXT), ("skip", _SKIP)):
        if rx.match(text or ""):
            return name
    return None


class Gate:
    """Threads that run actions call before_action(); the bar, voice and MouseWatch flip it."""

    def __init__(self, step_mode: bool = False, emit: Callable[[str, dict], None] | None = None) -> None:
        self._cv = threading.Condition()
        self._emit = emit or (lambda ev, data: None)
        self.paused = False
        self.reason = ""
        self.stopped = False
        self.step = bool(step_mode)
        self.pauses = 0                    # how many times it was paused (lets a caller see a pause mid-action)
        self._pending: str | None = None   # id of the step waiting for an answer
        self._answer: str | None = None

    @property
    def state(self) -> str:
        return "paused" if self.paused else "stepping" if self.step else "running"

    @property
    def waiting_step(self) -> bool:
        return self._pending is not None

    def pause(self, reason: str = "") -> bool:
        with self._cv:
            if self.paused or self.stopped:
                return False
            self.paused, self.reason = True, reason
            self.pauses += 1
        self._emit("paused", {"reason": reason})
        return True

    def resume(self) -> bool:
        with self._cv:
            if not self.paused:
                return False
            self.paused, self.reason = False, ""
            self._cv.notify_all()
        self._emit("resumed", {})
        return True

    def stop(self) -> None:
        with self._cv:
            self.stopped = True
            self._cv.notify_all()

    def step_mode(self, on: bool) -> None:
        with self._cv:
            self.step = bool(on)
            if not on and self._pending is not None:
                self._answer = "next"      # turning it off releases a step that is waiting
            self._cv.notify_all()

    def wait_turn(self, timeout: float | None = None) -> bool:
        """Block while paused. True: go ahead. False: stopped, or still paused after the timeout."""
        with self._cv:
            self._cv.wait_for(lambda: not self.paused or self.stopped, timeout)
            return not self.paused and not self.stopped

    def answer_step(self, choice: str, sid: str | None = None) -> bool:
        if choice not in ("next", "skip", "stop"):
            return False
        with self._cv:
            if self._pending is None or (sid and sid != self._pending):
                return False
            self._answer = choice
            self._cv.notify_all()
            return True

    def before_action(self, sid: str, label: str, points=(), timeout: float | None = None) -> str:
        """'go', 'skip', 'stop', or 'timeout' (still paused / unanswered). Step mode shows the label first."""
        if not self.wait_turn(timeout):
            return "stop" if self.stopped else "timeout"
        if self.step:
            with self._cv:
                self._pending, self._answer = sid, None
            self._emit("step_wait", {"id": sid, "label": label, "points": list(points)})
            with self._cv:
                self._cv.wait_for(lambda: self._answer is not None or self.stopped, timeout)
                answer = "stop" if self.stopped else self._answer
                self._pending = None
            if answer is None:
                return "timeout"
            if answer in ("skip", "stop"):
                return answer
            if not self.wait_turn(timeout):   # paused while the step was waiting
                return "stop" if self.stopped else "timeout"
        return "go"


class MouseWatch:
    """Notices when the pointer is somewhere the agent did not put it. It never pauses the Gate: only an action about to
    use the real pointer or keys calls yield_to_user(), which waits for the user to rest and then carries on."""

    def __init__(self, gate: Gate, read_pos: Callable[[], tuple[int, int] | None],
                 clock: Callable[[], float] = time.monotonic, tolerance: int = TOLERANCE_PX,
                 grace: float = GRACE_S, hz: float = POLL_HZ, idle: float = IDLE_S,
                 say: Callable[[str], None] | None = None, sleep: Callable[[float], None] = time.sleep,
                 limit: float = YIELD_LIMIT_S) -> None:
        self.gate, self.read_pos, self.clock = gate, read_pos, clock
        self.tolerance, self.grace, self.period = tolerance, grace, 1.0 / hz
        self.anchor: tuple[int, int] | None = None   # where the pointer should be
        self.grace_until = 0.0
        self.idle, self.say, self.sleep, self.limit = idle, say, sleep, limit
        self.user_at: float | None = None            # when the user last moved the pointer
        self.displaced = False                       # the user moved the pointer since the agent last put it somewhere
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None

    def note_agent_move(self, x: int, y: int) -> None:
        self.anchor, self.grace_until = (int(x), int(y)), self.clock() + self.grace
        self.displaced = False

    def poll(self) -> None:
        pos = self.read_pos()
        if pos is None:
            return
        if self.anchor is None or self.gate.paused or self.gate.stopped:
            self.anchor = pos    # first sample, or the user is steering: follow them so Resume starts clean
            return
        if self.clock() < self.grace_until:
            return
        if max(abs(pos[0] - self.anchor[0]), abs(pos[1] - self.anchor[1])) > self.tolerance:
            self.user_at = self.clock()
            self.displaced = True
            self.anchor = pos

    def user_busy(self) -> bool:
        return self.user_at is not None and self.clock() - self.user_at < self.idle

    def yield_to_user(self) -> bool:
        """Called just before real pointer or key input. Returns at once when the user is not on the mouse; else waits
        until no movement for `idle` seconds. Raises if the task is stopped, or the mouse never rests. Returns True when
        the user has moved the pointer since the agent last placed it (a click must then go back to its own spot)."""
        self.poll()
        if self.gate.stopped:
            raise RuntimeError("stopped")
        if not self.user_busy():
            return self.displaced
        if self.say:
            self.say(WAIT_LINE)
        self.gate.pauses += 1          # the step notes "the user took the mouse during this"
        t0 = self.clock()
        while self.user_busy():
            if self.gate.stopped:
                raise RuntimeError("stopped")
            if self.clock() - t0 > self.limit:
                raise RuntimeError("the mouse was never free")
            self.sleep(self.period)
            self.poll()
        if not self.gate.wait_turn(None):   # Stop (or an explicit Pause) arrived during the last wait: no input
            raise RuntimeError("stopped")
        self.anchor = None             # the user chose the spot: take the next sample as the start
        return self.displaced

    def start(self) -> None:
        if self._thread:
            return
        self._halt.clear()

        def loop() -> None:
            while not self._halt.wait(self.period):
                try:
                    self.poll()
                except Exception:  # noqa: BLE001
                    pass
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._halt.set()
        self._thread = None


def read_pointer() -> tuple[int, int] | None:
    """The real pointer in the same layout coordinates Hands uses (Hyprland / Windows)."""
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes
            p = wintypes.POINT()
            if not ctypes.windll.user32.GetCursorPos(ctypes.byref(p)):
                return None
            return p.x, p.y
        out = subprocess.run(["hyprctl", "cursorpos"], capture_output=True, text=True, timeout=0.5, encoding="utf-8").stdout
        m = re.match(r"\s*(-?\d+)\s*,\s*(-?\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else None
    except Exception:  # noqa: BLE001
        return None


def handle_cmd(gate: Gate, o: dict) -> bool:
    """A daemon input message from the bar: pause, resume, step {id, do}, step_mode {on}."""
    cmd = o.get("cmd")
    if cmd == "pause":
        gate.pause("Paused")
    elif cmd == "resume":
        gate.resume()
    elif cmd == "step":
        gate.answer_step(str(o.get("do", "")), o.get("id"))
    elif cmd == "step_mode":
        gate.step_mode(o.get("on") is True)
    else:
        return False
    return True


def handle_voice(gate: Gate, word: str) -> bool:
    """A spoken control word while a task runs. True when it was used."""
    if word == "pause":
        return gate.pause("You said pause") or gate.paused
    if word in ("resume", "next"):
        if gate.paused:
            return gate.resume()
        return gate.answer_step("next")
    if word == "skip":
        return gate.answer_step("skip")
    return False
