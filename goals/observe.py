"""Change detection. The loop only calls a decider when the observer's digest changed.

Tiers: dom (extension mutation events, pushed), shot (region hash for canvases and non-browser apps), poll (backing off).
Every wait goes through the goal's Condition, so stop/pause interrupt it at once."""
from __future__ import annotations

import hashlib
import threading
import time
from typing import Callable

from .events import Obs


def hamming_bits(a: bytes, b: bytes) -> int:
    return sum(bin(x ^ y).count("1") for x, y in zip(a, b)) + 8 * abs(len(a) - len(b))


def shot_hash(gray: bytes, size: int = 16) -> bytes:
    """Pack a size x size grayscale thumbnail into a bit-hash: each cell is 1 if brighter than the mean."""
    if not gray:
        return b""
    mean = sum(gray) / len(gray)
    bits = [1 if v > mean else 0 for v in gray[: size * size]]
    return bytes(int("".join(map(str, bits[i:i + 8])).ljust(8, "0"), 2) for i in range(0, len(bits), 8))


def shot_changed(old: bytes, new: bytes, threshold: int = 6) -> bool:
    """Changed when more than `threshold` of the 256 hash bits differ (default 6 of 256)."""
    return hamming_bits(old, new) > threshold


def digest_of(state) -> str:
    import json
    return hashlib.sha1(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()[:12]


class Observer:
    """Interface. `cv` is the goal's Condition and `cancelled()` says stop or pause was asked."""
    def __init__(self) -> None:
        self.cv: threading.Condition = threading.Condition()
        self.cancelled: Callable[[], bool] = lambda: False

    def bind(self, cv: threading.Condition, cancelled: Callable[[], bool]) -> None:
        self.cv, self.cancelled = cv, cancelled

    def snapshot(self) -> Obs:
        raise NotImplementedError

    def wait_change(self, last_digest: str, timeout: float) -> bool:
        """Block until the digest differs from last_digest, the timeout passes or the goal is cancelled."""
        raise NotImplementedError

    def settle(self, ms: int) -> None:
        """After acting: wait until the digest is stable for ms (animation, opponent thinking)."""
        raise NotImplementedError


class PollObserver(Observer):
    """Snapshot every poll_s, backing off to max_s while nothing changes, reset on change. `read` returns Obs."""
    def __init__(self, read: Callable[[], Obs], poll_s: float = 1.0, max_s: float = 5.0) -> None:
        super().__init__()
        self.read, self.poll_s, self.max_s = read, poll_s, max_s
        self._cur = poll_s

    def snapshot(self) -> Obs:
        return self.read()

    def _nap(self, s: float) -> None:
        with self.cv:
            self.cv.wait(timeout=min(s, 0.1) if s > 0.1 else s)   # short naps: stop/pause notify cv anyway

    def wait_change(self, last_digest: str, timeout: float) -> bool:
        left = timeout
        while left > 0 and not self.cancelled():
            if self.read().digest != last_digest:
                self._cur = self.poll_s
                return True
            step = min(self._cur, left)
            with self.cv:
                if self.cancelled():
                    break
                self.cv.wait(timeout=step)
            left -= step
            self._cur = min(self.max_s, self._cur * 1.5)
        return False

    def settle(self, ms: int) -> None:
        stable_for, last, step = 0.0, self.read().digest, 0.1
        end = time.monotonic() + max(2.0, ms / 250)      # a page that never goes still (video, ads) must not hold the loop
        while stable_for * 1000 < ms and not self.cancelled() and time.monotonic() < end:
            with self.cv:
                self.cv.wait(timeout=step)
            d = self.read().digest
            stable_for = stable_for + step if d == last else 0.0
            last = d


class PushObserver(Observer):
    """dom tier: the extension pushes {event:'mutation', digest, state}; feed() is called from the bridge thread."""
    def __init__(self, first: Obs | None = None) -> None:
        super().__init__()
        self._obs = first or Obs("")

    def feed(self, obs: Obs) -> None:
        with self.cv:
            self._obs = obs
            self.cv.notify_all()

    def snapshot(self) -> Obs:
        return self._obs

    def wait_change(self, last_digest: str, timeout: float) -> bool:
        import time
        end = time.monotonic() + timeout
        with self.cv:
            while self._obs.digest == last_digest and not self.cancelled():
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self.cv.wait(timeout=left)
        return self._obs.digest != last_digest

    def settle(self, ms: int) -> None:
        end = time.monotonic() + max(2.0, ms / 250)
        with self.cv:
            while not self.cancelled() and time.monotonic() < end:
                before = self._obs.digest
                self.cv.wait(timeout=ms / 1000)
                if self._obs.digest == before:
                    return
