"""Helpers for the browser bridge (Bridge in nimbusd.py): fast websocket frame reading and the page-state cache.

Kept out of nimbusd.py so the daemon only needs small hooks. Standard library only."""
from __future__ import annotations

import struct
import threading


def unmask(data: bytes, mask: bytes) -> bytes:
    """XOR a websocket payload with its 4-byte mask. One big-integer XOR instead of a Python loop per byte
    (about 100x faster on the 20-40 KB page states the extension sends)."""
    n = len(data)
    if not n or mask == b"\0\0\0\0":
        return bytes(data)
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


class FrameReader:
    """Buffered websocket frame reader for one connection: one recv per burst of bytes instead of one per header
    field (the old reader made 3 to 4 recv calls for every frame)."""

    def __init__(self, sock, max_frame: int = 64 << 20) -> None:
        self.sock = sock
        self.max_frame = max_frame  # a message bigger than this is a broken or hostile peer
        self.buf = bytearray()
        self.pos = 0

    def _need(self, n: int) -> None:
        while len(self.buf) - self.pos < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError
            if self.pos > 65536:  # drop what was consumed, now and then
                del self.buf[:self.pos]
                self.pos = 0
            self.buf += chunk

    def take(self, n: int) -> bytes:
        self._need(n)
        b = bytes(self.buf[self.pos:self.pos + n])
        self.pos += n
        return b

    def frame(self) -> tuple[int, bytes]:
        b0, b1 = self.take(2)
        n = b1 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self.take(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self.take(8))[0]
        if n > self.max_frame:
            raise ConnectionError("websocket frame too large")
        mask = self.take(4) if b1 & 0x80 else b"\0\0\0\0"
        return b0 & 0x0F, unmask(self.take(n), mask)


class PageCache:
    """The last full page state per browser connection, so an unchanged page is not sent (or rebuilt) again.

    The extension tags every page state with a key that changes on any DOM mutation, scroll, resize, input or focus
    change. We send the key we hold as `since`; if the page still has it, the extension answers {unchanged: true} and
    we reuse the element map we already have."""

    def __init__(self) -> None:
        self._d: dict = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def since(self, conn, max_elements: int):
        with self._lock:
            e = self._d.get(conn)
        return e["key"] if e and e["max"] == max_elements else None

    def merge(self, conn, max_elements: int, page: dict | None) -> dict | None:
        """The page to use: the cached one when the extension said unchanged, else the new one (and remember it)."""
        if not isinstance(page, dict):
            return page
        with self._lock:
            if page.get("unchanged"):
                e = self._d.get(conn)
                if e and e["key"] == page.get("key"):
                    self.hits += 1
                    return e["page"]
                # the cache was dropped between ask and answer: the caller must ask again without `since`
                return {"_stale": True}
            self.misses += 1
            if page.get("key") and not page.get("error"):
                self._d[conn] = {"key": page["key"], "max": max_elements, "page": page}
            else:
                self._d.pop(conn, None)
            return page

    def drop(self, conn) -> None:
        with self._lock:
            self._d.pop(conn, None)
