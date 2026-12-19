"""Cancel and "send now" signals for the review pause.

One `Watchers` object lives for the length of one pause. Every input source (voice, Esc, mouse, the pill buttons,
the bar's stop button) feeds it; it turns them into at most one verdict, `("cancel"|"now", source)`, which the pause's
state machine reads with `poll()` on each tick. Rules:

* cancel beats now (when both arrive before the next poll, or in the same utterance),
* the first verdict is latched, later input is ignored,
* the mouse only counts when a real cursor was parked, after a grace period, and only when the move persists,
* Esc pressed by Nimbus itself is ignored, a person's single Esc cancels (a double Esc still stops the task: that is
  `Task.esc`, which keeps its own counter and is not touched here).

No imports of nimbusd or desktop. The word lexicons live in review_pause (`parse_cancel`, `parse_instant`) and are
looked up lazily, or injected, so this module and its tests work without the core module.
"""
from __future__ import annotations

import queue
import re
import threading
import time
from typing import Callable

GRACE_S = 0.25            # ignore the mouse right after the pointer was parked
POLL_S = 0.05             # mouse sampling interval
MOUSE_TOL_PX = 24
MOUSE_SAMPLES = 2         # consecutive "moved away" samples needed (palm bumps and jitter do not persist)
OWN_ESC_S = 0.6           # an Escape within this long of one Nimbus sent itself is not the user's

CANCEL, NOW = "cancel", "now"
ENTER_KEYS = ("enter", "return", "kp_enter")
ESC_KEYS = ("esc", "escape")


def _core():
    """review_pause, or None while core has not landed (tests inject parsers instead)."""
    try:
        import review_pause  # noqa: PLC0415
        return review_pause
    except Exception:  # noqa: BLE001
        return None


def _fallback_cancel(text: str) -> bool:
    """Small stand-in so a Watchers built without core still stops on the obvious words."""
    toks = re.sub(r"[^\w\s']", " ", (text or "").lower()).split()
    if not toks or len(toks) > 5:
        return False
    return bool({"stop", "wait", "cancel", "ruko", "ruk", "nope", "abort", "hold"} & set(toks[:2]))


def _instant_of(verdict) -> bool:
    """parse_instant returns an InstantVerdict; tolerate a plain bool too."""
    return bool(getattr(verdict, "instant", verdict))


class Watchers:
    """Collects cancel / now signals for one pause.

    task      object with `.cv` (Condition, notified so the waiting pause wakes) and optional `.hands.esc_at`
    hover     object with `.moved_away(tol_px) -> bool`; None for pauses with no hover
    ticket    review_types.Ticket; `ticket.pointer` is set only when a real cursor was parked
    clock     time.monotonic-like callable (tests pass a fake)
    """

    def __init__(self, task=None, hover=None, ticket=None, *, clock: Callable[[], float] = time.monotonic,
                 tol_px: int = MOUSE_TOL_PX, grace_s: float = GRACE_S, mouse: bool = True,
                 parse_cancel: Callable[[str], bool] | None = None,
                 parse_instant: Callable[..., object] | None = None):
        self.task, self.hover, self.ticket = task, hover, ticket
        self.clock = clock
        self.tol_px, self.grace_s = int(tol_px), float(grace_s)
        self.mouse_on = bool(mouse)
        self._parse_cancel, self._parse_instant = parse_cancel, parse_instant
        self.q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._result: tuple[str, str] | None = None      # latched verdict
        self._t_start = clock()
        self._streak = 0
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self.esc_count = 0

    # ---- lifecycle
    def start(self) -> "Watchers":
        """Begin sampling the mouse (a no-op when no real cursor was parked). Safe to call twice."""
        self._t_start = self.clock()
        self._streak = 0
        if self._thread is None and self.mouse_enabled():
            self._thread = threading.Thread(target=self._mouse_loop, name="review-mouse", daemon=True)
            self._thread.start()
        return self

    def close(self) -> None:
        self._stop_evt.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout=0.5)
        self._thread = None

    stop_watching = close

    def __enter__(self) -> "Watchers":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- feeding (all thread-safe)
    def signal(self, kind: str, source: str) -> bool:
        """Queue a verdict. False when one is already latched or the kind is unknown."""
        if kind not in (CANCEL, NOW):
            return False
        with self._lock:
            if self._result is not None:
                return False
            self.q.put((kind, source))
        self._wake()
        return True

    def feed_voice(self, text: str) -> str | None:
        """An utterance heard mid-pause. Returns "cancel", "now" or None. Cancel beats now in one utterance."""
        pc = self._parse_cancel or (getattr(_core(), "parse_cancel", None)) or _fallback_cancel
        if pc(text):
            self.signal(CANCEL, "voice")
            return CANCEL
        pi = self._parse_instant or getattr(_core(), "parse_instant", None)
        if pi is not None:
            try:
                v = pi(text, scope="now")
            except TypeError:
                v = pi(text)
            if _instant_of(v):
                self.signal(NOW, "voice")
                return NOW
        return None

    def feed_esc(self) -> bool:
        """An Escape key event. Nimbus's own Escape is ignored. A person's single Esc cancels."""
        h = getattr(self.task, "hands", None)
        esc_at = getattr(h, "esc_at", 0.0)
        if isinstance(esc_at, (int, float)) and esc_at and time.time() - esc_at < OWN_ESC_S:
            return False
        self.esc_count += 1
        return self.signal(CANCEL, "esc")

    def feed_key(self, key: str) -> bool:
        """A key on the pill: Enter = send now, Esc = cancel."""
        k = (key or "").strip().lower()
        if k in ESC_KEYS:
            return self.feed_esc()
        if k in ENTER_KEYS:
            return self.signal(NOW, "key")
        return False

    def feed_button(self, do: str) -> bool:
        """{"cmd":"review","do":"cancel"|"now"} from the pill."""
        d = (do or "").strip().lower()
        if d in (CANCEL, NOW):
            return self.signal(d, "button")
        return False

    def feed_stop(self) -> bool:
        """The bar's stop button, or the task ending."""
        return self.signal(CANCEL, "stop")

    def feed_click(self) -> bool:
        """A mouse click anywhere during the pause (not Nimbus's own: the click happens after the pause)."""
        return self.signal(CANCEL, "mouse") if self.mouse_enabled() else False

    def feed_target_changed(self) -> bool:
        return self.signal(CANCEL, "target_changed")

    # ---- reading
    def poll(self) -> tuple[str, str] | None:
        """The verdict, once, or None. Drains the queue: cancel beats now; the first of its kind wins."""
        with self._lock:
            if self._result is not None:
                return self._result
            first_now = None
            while True:
                try:
                    kind, src = self.q.get_nowait()
                except queue.Empty:
                    break
                if kind == CANCEL:
                    self._result = (CANCEL, src)
                    break
                if first_now is None:
                    first_now = (NOW, src)
            if self._result is None and first_now is not None:
                self._result = first_now
            return self._result

    def wait(self, timeout: float) -> tuple[str, str] | None:
        """Block up to `timeout` s for a verdict (for callers without a Condition of their own)."""
        end = self.clock() + timeout
        while True:
            r = self.poll()
            if r is not None:
                return r
            left = end - self.clock()
            if left <= 0:
                return None
            try:
                item = self.q.get(timeout=min(left, POLL_S))
            except queue.Empty:
                continue
            self.q.put(item)

    @property
    def result(self) -> tuple[str, str] | None:
        return self._result

    # ---- mouse
    def mouse_enabled(self) -> bool:
        """Only when a real cursor was parked and a hover object can measure movement."""
        return bool(self.mouse_on and self.hover is not None and getattr(self.ticket, "pointer", None) is not None)

    def poll_mouse(self, now: float | None = None) -> bool:
        """One mouse sample. Returns True when this sample made the pause cancel."""
        if not self.mouse_enabled() or self._result is not None:
            return False
        now = self.clock() if now is None else now
        t0 = max(self._t_start, getattr(self.ticket, "t0", 0.0) or 0.0)
        if now - t0 < self.grace_s:
            self._streak = 0
            return False
        try:
            away = bool(self.hover.moved_away(self.tol_px))
        except Exception:  # noqa: BLE001 - a failed read is not a movement
            away = False
        self._streak = self._streak + 1 if away else 0
        if self._streak >= MOUSE_SAMPLES:
            return self.signal(CANCEL, "mouse")
        return False

    def _mouse_loop(self) -> None:
        while not self._stop_evt.wait(POLL_S):
            if self._result is not None:
                return
            self.poll_mouse()

    # ---- internals
    def _wake(self) -> None:
        cv = getattr(self.task, "cv", None)
        if cv is None:
            return
        try:
            with cv:
                cv.notify_all()
        except Exception:  # noqa: BLE001 - never let a wake-up failure lose the verdict
            pass
