"""read_along loop: reads the page aloud and scrolls along, driven by speech progress and not by a clock.

Everything outside is injected, so the driver is testable and platform free:
  get_paragraphs() -> list[str]      page text, one string per paragraph (via the extension bridge)
  speak(text, rate) -> handle        starts speech and returns at once. handle.wait(timeout) -> True when finished
                                     (None counts as finished), handle.cancel(). Optional: handle.pause(),
                                     handle.resume(), handle.fraction() -> 0..1 real progress (word timings).
  scroll_to(index)                   scrollIntoView(block center, smooth) for that paragraph; called only when the
                                     target paragraph changes.
The driver speaks one sentence at a time, so a rate change (faster/slower) takes effect on the next sentence. The next
paragraph is scrolled into view once 80% of the current one is spoken (estimated from words / (wpm/60) without word
timings). tick() never blocks: it polls the speech handle and returns a short delay, so the loop thread stays
cancellable and the watchdog is never held up.
"""
from __future__ import annotations

import re

from .runtime import Driver, LoopError, ladder_step, speed_value

EARLY = 0.8
POLL_S = 0.05
DEFAULT_WPM = 160.0
_SENT = re.compile(r"(?<=[.!?])\s+")


def sentences(text: str) -> list[str]:
    parts = [s.strip() for s in _SENT.split(text.strip()) if s.strip()]
    return parts or ([text.strip()] if text.strip() else [])


def _words(text: str) -> int:
    return max(1, len(text.split()))


class ReadAlongDriver(Driver):
    kind = "read_along"
    label = "reading aloud"
    icon = "read"
    adjustable = True

    def __init__(self, get_paragraphs=None, speak=None, scroll_to=None, registry=None) -> None:
        self.get_paragraphs, self.speak, self.scroll_to = get_paragraphs, speak, scroll_to
        self.registry = registry
        self.paras: list[str] = []
        self.sents: list[str] = []
        self.pi = 0            # paragraph index
        self.si = 0            # sentence index inside the paragraph
        self.handle = None
        self.t0 = 0.0          # loop.elapsed_s when the current sentence started
        self.est = 1.0
        self.scrolled: int | None = None   # last paragraph scrolled to (throttle)
        self.early_done = False
        self.paused = False
        self.fresh = True      # first utterance after a jump, so scroll to the paragraph itself
        self.stopping = False   # set first by stop(): control calls are lock-free so stop never waits on a slow tick

    # ---- helpers
    def _rate(self, loop) -> float:
        return speed_value(loop.params.get("speed", 1.0))

    def _est(self, text: str, loop) -> float:
        wpm = float(loop.params.get("wpm", DEFAULT_WPM)) or DEFAULT_WPM
        return _words(text) / (wpm * self._rate(loop) / 60.0)

    def _load(self, i: int) -> None:
        self.pi, self.si = i, 0
        self.sents = sentences(self.paras[i])
        self.early_done = False
        self.fresh = True

    def _scroll(self, loop, i: int) -> None:
        if i == self.scrolled or not (0 <= i < len(self.paras)) or self.scroll_to is None:
            return
        self.scrolled = i
        try:
            self.scroll_to(i)
        except Exception as e:  # noqa: BLE001
            loop.stats["scroll_error"] = str(e)

    def _cancel(self) -> None:
        h, self.handle = self.handle, None
        if h is not None:
            try:
                h.cancel()
            except Exception:  # noqa: BLE001
                pass

    def _finish(self, loop, why: str) -> None:
        if self.registry is not None:
            self.registry.stop(loop, why)
        else:
            loop._stop.set()
            loop._wake.set()

    # ---- Driver
    def start(self, loop) -> None:
        if self.get_paragraphs is None or self.speak is None:
            raise LoopError("no text-to-speech or page text available to read along")
        try:
            self.paras = [p.strip() for p in (self.get_paragraphs() or []) if p and p.strip()]
        except Exception as e:  # noqa: BLE001
            raise LoopError(f"couldn't read the page: {e}")
        if not self.paras:
            raise LoopError("there is no text on this page to read")
        start = int(loop.params.get("start", 0) or 0)
        self._load(min(max(start, 0), len(self.paras) - 1))
        loop.params.setdefault("speed", 1.0)
        loop.stats["paragraphs"] = len(self.paras)

    def _jump(self, loop, by: int) -> None:
        self._cancel()
        if by < 0 and self.si > 0 and self.pi < len(self.paras):
            by += 1                       # the first "back" says this paragraph again, the next goes to the previous
        target = self.pi + by
        if target >= len(self.paras):
            self.pi = len(self.paras)     # skipping past the last one ends the article
            return
        self._load(max(target, 0))

    def tick(self, loop):
        jump = loop.params.pop("jump", 0)
        if jump:
            self._jump(loop, int(jump))
        if self.paused or self.stopping:
            return POLL_S
        if self.pi >= len(self.paras):
            more = self._refetch()          # may block on the page bridge: stop() does not wait for us
            if self.stopping:
                return None
            if not more:
                self._finish(loop, "article end")
                return None
            self._load(self.pi)
        if self.handle is None:
            if self.si >= len(self.sents):
                self._next_paragraph(loop)
                return POLL_S
            self._speak_current(loop)
            return POLL_S
        self._early_scroll(loop)
        if self._done():
            self.handle = None
            self.si += 1
            if self.si >= len(self.sents):
                self._next_paragraph(loop)
        return POLL_S

    def _refetch(self) -> bool:
        """At the end, ask the page again: lazy-loaded articles may have grown."""
        try:
            fresh = [p.strip() for p in (self.get_paragraphs() or []) if p and p.strip()]
        except Exception:  # noqa: BLE001
            return False
        if len(fresh) > len(self.paras) and fresh[:len(self.paras)] == self.paras:
            self.paras = fresh
            self.pi = min(self.pi, len(fresh) - 1)
            return True
        return False

    def _next_paragraph(self, loop) -> None:
        if self.pi + 1 >= len(self.paras):
            self.pi = len(self.paras)
            return
        self._load(self.pi + 1)

    def _speak_current(self, loop) -> None:
        if self.fresh:
            self._scroll(loop, self.pi)
            self.fresh = False
        text = self.sents[self.si]
        self.est = self._est(text, loop)
        self.t0 = loop.elapsed_s
        self.handle = self.speak(text, self._rate(loop))
        loop.stats["spoken"] = loop.stats.get("spoken", 0) + 1
        if self.stopping:                 # stop() ran while speak() was starting: do not leave it talking
            self._cancel()
        elif self.paused:                 # same race for pause()
            self._pause_handle()

    def _fraction(self, loop) -> float:
        """How much of the current paragraph is spoken, 0..1."""
        total = _words(" ".join(self.sents))
        done = sum(_words(s) for s in self.sents[:self.si])
        cur = _words(self.sents[self.si]) if self.si < len(self.sents) else 0
        frac = None
        fr = getattr(self.handle, "fraction", None)
        if callable(fr):
            try:
                frac = fr()
            except Exception:  # noqa: BLE001
                frac = None
        if frac is None:
            frac = (loop.elapsed_s - self.t0) / self.est if self.est > 0 else 1.0
        return (done + cur * min(max(float(frac), 0.0), 1.0)) / total

    def _early_scroll(self, loop) -> None:
        if self.early_done or self.pi + 1 >= len(self.paras):
            return
        if self._fraction(loop) >= EARLY:
            self.early_done = True
            self._scroll(loop, self.pi + 1)

    def _done(self) -> bool:
        h = self.handle
        d = getattr(h, "done", None)
        if d is not None and not callable(d):
            return bool(d)
        if callable(d):
            return bool(d())
        r = h.wait(0)
        return r is None or bool(r)

    def _pause_handle(self) -> None:
        h = self.handle
        if h is not None and hasattr(h, "pause"):
            try:
                h.pause()
            except Exception:  # noqa: BLE001
                pass
        elif h is not None:
            self._cancel()      # no pause support: say this sentence again on resume

    def pause(self, loop) -> None:
        self.paused = True
        self._pause_handle()

    def resume(self, loop) -> None:
        self.paused = False
        h = self.handle
        if h is not None and hasattr(h, "resume"):
            try:
                h.resume()
            except Exception:  # noqa: BLE001
                pass

    def stop(self, loop, why: str) -> None:
        self.stopping = True
        self._cancel()

    def adjust(self, loop, op: str, amount=None) -> dict:
        cur = speed_value(loop.params.get("speed", 1.0))
        half = amount == "half"
        if op == "faster":
            return {"speed": ladder_step(cur, +1, half)}
        if op == "slower":
            return {"speed": ladder_step(cur, -1, half)}
        pending = int(loop.params.get("jump", 0) or 0)     # quick repeats add up instead of overwriting
        if op in ("reverse", "back", "prev", "previous", "less"):
            return {"jump": pending - 1}
        if op in ("more", "skip", "next"):
            return {"jump": pending + 1}
        if op == "set":
            if isinstance(amount, dict):
                return dict(amount)
            if amount is not None:
                return {"speed": speed_value(amount)}
        return {}

    def status(self, loop) -> dict:
        n = len(self.paras)
        return {"speed": speed_value(loop.params.get("speed", 1.0)),
                "detail": f"paragraph {min(self.pi + 1, n)}/{n}"}


def install(registry, get_paragraphs=None, speak=None, scroll_to=None, **_) -> None:
    """Register the read_along kind. The daemon passes its page-text getter, TTS starter and scroll helper."""
    registry.drivers["read_along"] = lambda: ReadAlongDriver(get_paragraphs, speak, scroll_to, registry)
