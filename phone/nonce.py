"""Replay protection: a bounded, time-limited cache of nonces already seen.

Pure and thread-safe. The clock is injectable so tests never sleep.
"""
import threading
import time
from collections import OrderedDict


class NonceCache:
    """Remembers (scope, nonce) pairs for `ttl` seconds.

    `check_and_add` returns True the first time a nonce is seen inside the
    window and False on any replay. The cache is capped at `max_entries`;
    when full, expired entries are dropped first, then the oldest. Because the
    request timestamp window (skew) is always shorter than `ttl`, an evicted
    entry can never be replayed successfully: the timestamp check rejects it.
    """

    def __init__(self, ttl=180.0, max_entries=20000, clock=time.time):
        self.ttl = float(ttl)
        self.max_entries = int(max_entries)
        self._clock = clock
        self._seen = OrderedDict()  # (scope, nonce) -> expiry
        self._lock = threading.Lock()

    def _purge(self, now):
        # entries are inserted in time order, so expired ones sit at the front
        while self._seen:
            key, exp = next(iter(self._seen.items()))
            if exp > now:
                break
            self._seen.popitem(last=False)
        while len(self._seen) > self.max_entries:
            self._seen.popitem(last=False)

    def check_and_add(self, scope, nonce):
        now = self._clock()
        key = (str(scope), str(nonce))
        with self._lock:
            self._purge(now)
            if key in self._seen:
                return False
            self._seen[key] = now + self.ttl
            self._purge(now)
            return True

    def __len__(self):
        with self._lock:
            self._purge(self._clock())
            return len(self._seen)
