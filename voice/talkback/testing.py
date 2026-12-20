"""Fakes for testing Talkback without a model or a sound card. Nothing here plays audio."""
from __future__ import annotations

import threading
import time
from typing import Iterator, List, Optional

from .core import Audio, Engine, EngineUnavailable, Sink, Voice


class FakeEngine(Engine):
    """Yields `pieces` silent Audio blocks per call, `piece_ms` of audio each, optionally slow to produce."""
    name = "fake"

    def __init__(self, pieces: int = 2, piece_ms: int = 100, synth_delay: float = 0.0, fail_on: Optional[str] = None,
                 is_available: bool = True):
        self.pieces, self.piece_ms, self.synth_delay, self.fail_on = pieces, piece_ms, synth_delay, fail_on
        self.is_available = is_available
        self.calls: List[tuple] = []          # (text, voice id, speed)
        self.cancels = 0
        self._cancel = threading.Event()
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.is_available

    def warmup(self) -> None:
        if not self.is_available:
            raise EngineUnavailable("fake engine unavailable")

    def stream(self, text: str, voice: Voice, speed: float) -> Iterator[Audio]:
        self._cancel.clear()                  # a cancel() before this call must not kill the new line
        with self._lock:
            self.calls.append((text, voice.id, speed))
        if self.fail_on and self.fail_on in text:
            raise RuntimeError("synthesis failed")
        n = int(24000 * self.piece_ms / 1000)
        for _ in range(self.pieces):
            if self.synth_delay and self._cancel.wait(self.synth_delay):
                return
            if self._cancel.is_set():
                return
            yield Audio(b"\x00\x00" * n, 24000)

    def cancel(self) -> None:
        self.cancels += 1
        self._cancel.set()

    @property
    def texts(self) -> List[str]:
        with self._lock:
            return [c[0] for c in self.calls]


class FakeSink(Sink):
    """Records writes. realtime=True makes write() block for the audio's duration (scaled by `speedup`)."""

    def __init__(self, realtime: bool = False, speedup: float = 1.0):
        self.realtime, self.speedup = realtime, speedup
        self.written: List[Audio] = []
        self.stops = 0
        self.volume = 1.0
        self.opened_with: Optional[str] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    def open(self, device: Optional[str] = None) -> None:
        self.opened_with = device

    def write(self, audio: Audio) -> None:
        self._stop.clear()
        with self._lock:
            self.written.append(audio)
        if self.realtime:
            self._stop.wait(audio.seconds / self.speedup)

    def stop(self) -> None:
        self.stops += 1
        self._stop.set()

    def set_volume(self, volume: float) -> None:
        self.volume = volume

    @property
    def seconds_written(self) -> float:
        with self._lock:
            return sum(a.seconds for a in self.written)


class EventLog:
    """Pass `log` as SpeechQueue(on_event=...); inspect `names` or wait for an event."""

    def __init__(self):
        self.events: List[tuple] = []
        self._cv = threading.Condition()

    def __call__(self, name: str, **info) -> None:
        with self._cv:
            self.events.append((name, info))
            self._cv.notify_all()

    @property
    def names(self) -> List[str]:
        with self._cv:
            return [n for n, _ in self.events]

    def info(self, name: str) -> List[dict]:
        with self._cv:
            return [i for n, i in self.events if n == name]

    def wait_for(self, name: str, timeout: float = 3.0, count: int = 1) -> bool:
        end = time.monotonic() + timeout
        with self._cv:
            while self.names.count(name) < count:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True
