"""Small, thread-safe limiters for the phone gateway: sliding window, token bucket and failure lockout."""
from __future__ import annotations

import threading
import time

MAX_KEYS = 4096  # old keys are pruned past this, so a flood of fake addresses cannot grow memory without bound


def _now() -> float:
    return time.monotonic()


class RateLimiter:
    """At most `limit` hits per `window` seconds for each key (sliding window)."""

    def __init__(self, limit: int, window: float, clock=_now) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self.hits: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def allow(self, key: str) -> bool:
        return self.retry_after(key, count=True) == 0

    def retry_after(self, key: str, count: bool = False) -> int:
        """0 when allowed (and counted, when `count`); otherwise the whole seconds to wait."""
        t = self.clock()
        with self.lock:
            hits = [h for h in self.hits.get(key, ()) if t - h < self.window]
            if len(hits) >= self.limit:
                self.hits[key] = hits
                return max(1, int(self.window - (t - hits[0]) + 0.999))
            if count:
                hits.append(t)
            if hits:
                self.hits[key] = hits
            else:
                self.hits.pop(key, None)
            if len(self.hits) > MAX_KEYS:
                self._prune(t)
            return 0

    def _prune(self, t: float) -> None:
        for k in [k for k, v in self.hits.items() if not v or t - v[-1] >= self.window]:
            del self.hits[k]
        while len(self.hits) > MAX_KEYS:  # still too many live keys: forget the oldest
            del self.hits[next(iter(self.hits))]


class TokenBucket:
    """`rate` tokens a second up to `burst`; take() is False when the bucket is empty. One bucket per connection."""

    def __init__(self, rate: float, burst: float, clock=_now) -> None:
        self.rate, self.burst, self.clock = rate, burst, clock
        self.tokens, self.stamp = float(burst), clock()

    def take(self, n: float = 1.0) -> bool:
        t = self.clock()
        self.tokens = min(self.burst, self.tokens + (t - self.stamp) * self.rate)
        self.stamp = t
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


class Lockout:
    """`limit` failures inside `window` seconds lock the key out for `duration` seconds. A success clears it."""

    def __init__(self, limit: int, window: float, duration: float, clock=_now) -> None:
        self.limit, self.window, self.duration, self.clock = limit, window, duration, clock
        self.fails: dict[str, list[float]] = {}
        self.until: dict[str, float] = {}
        self.lock = threading.Lock()

    def locked(self, key: str) -> int:
        """Seconds left on the lockout, 0 when the key is free."""
        t = self.clock()
        with self.lock:
            u = self.until.get(key, 0.0)
            if u > t:
                return max(1, int(u - t + 0.999))
            self.until.pop(key, None)
            return 0

    def fail(self, key: str) -> bool:
        """Record a failure; True when this one tripped the lockout."""
        t = self.clock()
        with self.lock:
            hits = [h for h in self.fails.get(key, ()) if t - h < self.window]
            hits.append(t)
            self.fails[key] = hits
            tripped = len(hits) >= self.limit
            if tripped:
                self.until[key] = t + self.duration
                self.fails.pop(key, None)
            if len(self.fails) > MAX_KEYS:
                for k in list(self.fails)[: len(self.fails) - MAX_KEYS]:
                    del self.fails[k]
            if len(self.until) > MAX_KEYS:
                for k in [k for k, u in self.until.items() if u <= t]:
                    del self.until[k]
            return tripped

    def clear(self, key: str) -> None:
        with self.lock:
            self.fails.pop(key, None)
            self.until.pop(key, None)
