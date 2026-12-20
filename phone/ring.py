"""Bounded event ring and per-client queues for the phone gateway.

The ring keeps the last N frames with a global, increasing sequence number so a phone that reconnects can ask for
"everything after seq N". Per-client queues are bounded too. Nothing in here ever blocks the caller for longer than a
short lock hold, because put/append run on the task thread (inside nimbusd's emit)."""
from __future__ import annotations

import collections
import threading


class Ring:
    """The last `capacity` frames, each stamped with a seq (1, 2, 3...)."""

    def __init__(self, capacity: int = 500) -> None:
        self.capacity = max(1, int(capacity))
        self._frames: collections.deque = collections.deque(maxlen=self.capacity)
        self._seq = 0
        self._lock = threading.Lock()

    @property
    def head(self) -> int:
        """Seq of the newest frame (0 when nothing was ever appended)."""
        return self._seq

    def append(self, frame: dict) -> dict:
        """Stamp a copy of the frame with the next seq, store it, return it."""
        with self._lock:
            self._seq += 1
            out = dict(frame)
            out["seq"] = self._seq
            self._frames.append(out)
            return out

    def oldest(self) -> int:
        """Seq of the oldest frame still held (head + 1 when empty)."""
        with self._lock:
            return self._frames[0]["seq"] if self._frames else self._seq + 1

    def since(self, last_seq: int) -> list[dict] | None:
        """Frames with seq > last_seq, oldest first. None when the gap cannot be filled (the client missed frames
        that already left the ring, or claims a seq from the future, e.g. from before a daemon restart)."""
        with self._lock:
            if not isinstance(last_seq, int) or isinstance(last_seq, bool) or last_seq < 0 or last_seq > self._seq:
                return None
            first = self._frames[0]["seq"] if self._frames else self._seq + 1
            if last_seq < first - 1:
                return None
            return [f for f in self._frames if f["seq"] > last_seq]


class ClientQueue:
    """One phone's outgoing frames. Bounded: when full the oldest frame is dropped and `lost` is set, so the sender
    can reply with a full state snapshot instead of a stream with a hole in it."""

    def __init__(self, maxlen: int = 256) -> None:
        self.maxlen = max(1, int(maxlen))
        self._q: collections.deque = collections.deque()
        self._cv = threading.Condition()
        self._lost = False
        self.closed = False

    def put(self, frame: dict) -> bool:
        """Never blocks. False when it had to drop the oldest frame (or the queue is closed)."""
        with self._cv:
            if self.closed:
                return False
            ok = True
            if len(self._q) >= self.maxlen:
                self._q.popleft()
                self._lost, ok = True, False
            self._q.append(frame)
            self._cv.notify()
            return ok

    def get_batch(self, timeout: float = 25.0) -> list[dict]:
        """Wait up to `timeout` for frames, then take all of them. Empty list on timeout or close."""
        with self._cv:
            if not self._q and not self.closed:
                self._cv.wait(timeout)
            out = list(self._q)
            self._q.clear()
            return out

    def take_lost(self) -> bool:
        """True once after frames were dropped (and clears the flag)."""
        with self._cv:
            lost, self._lost = self._lost, False
            return lost

    def clear(self) -> None:
        with self._cv:
            self._q.clear()

    def close(self) -> None:
        with self._cv:
            self.closed = True
            self._q.clear()
            self._cv.notify_all()

    def __len__(self) -> int:
        with self._cv:
            return len(self._q)
