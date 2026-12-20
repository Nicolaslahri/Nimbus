"""The camera broker: the only thing in Nimbus that ever opens a camera.

Features take a lease (feature id, purpose, rate). The first lease opens the device and starts one capture thread;
the last one gives it back and the device closes 1.0 s later. Before the first frame can reach anyone the broker has
pushed the indicator event and waited for it to return; if that cannot be done it refuses to open the camera.

Frames live only in small in-memory rings and expire by age. They are never written, logged or pickled.
"""
import contextvars
import hashlib
import sys
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass

from . import consent, devices, indicator, kill
from .errors import CameraError

MAX_FPS = 15        # the capture thread never runs faster than this
GRACE_S = 1.0       # the device stays open this long after the last lease closes (a quick re-lease reuses it)
HEARTBEAT_S = 1.0   # the indicator repeats at this rate while a lease is live
RING = 4            # frames kept in memory
LOST_AFTER = 30     # consecutive empty reads before the camera counts as lost
MAX_HB_FAILS = 3    # indicator heartbeats that may fail in a row before every lease is dropped
EXTERNAL_TTL_S = 30.0  # a photo handed in from outside (the phone) is dropped after this if nobody takes it

_armed = contextvars.ContextVar("camera_external_source", default=None)


@dataclass(repr=False, eq=False)
class Frame:
    ts: float
    w: int
    h: int
    data: object   # BGR uint8 ndarray (read-only)
    seq: int

    def __repr__(self) -> str:
        return f"Frame(seq={self.seq}, {self.w}x{self.h}, pixels redacted)"

    __str__ = __repr__

    def __reduce__(self):
        raise TypeError("camera frames are never pickled")


class Lease:
    """One feature's claim on the camera. Use as a context manager. frame()/frames() raise CameraError once the
    lease has been closed, killed or revoked."""

    def __init__(self, broker, lid, feature_id, purpose, fps, ttl_s, want):
        self._b = broker
        self.id, self.feature_id, self.purpose = lid, feature_id, purpose
        self.fps, self.ttl_s, self.want = fps, ttl_s, want
        self.cloud = False
        self.received = 0           # frames delivered to this lease (a count, for tests and the ledger)
        self._reason = None         # why it ended: 'killed', 'no consent', ...
        self._closed = False
        self._latest = None
        self._buf = deque(maxlen=RING)
        self._next_due = 0.0
        self.opened_at = 0.0        # broker clock when the lease started (for the ledger's counters)
        self.cloud_s = 0.0          # seconds this lease spent sending frames to a cloud model
        self._cloud_since = None
        self._ended = False

    def frame(self, timeout_s: float = 0.0):
        """The latest frame, or None. With timeout_s the first call waits for the first frame to arrive."""
        return self._b._lease_frame(self, timeout_s)

    def frames(self, n: int = RING, timeout_s: float = 2.0) -> list:
        return self._b._lease_frames(self, n, timeout_s)

    def close(self) -> None:
        self._b._release(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __repr__(self) -> str:
        return f"Lease({self.feature_id!r}, {self.purpose!r}, fps={self.fps})"


class ExternalSource:
    """One photo that did not come from the device (the phone lens). It holds a single Frame, hands it out once, and is
    dropped when its scope ends, when the kill switch trips or after EXTERNAL_TTL_S. The photo exists only in memory."""

    def __init__(self, owner, sid: str, frame: Frame, purpose: str, expires: float) -> None:
        self.owner, self.id, self.purpose, self.expires = owner, sid, purpose, expires
        self._frame = frame
        self.leased = False      # a lease was made on it (one only)
        self.taken = False       # its frame was handed out (once)
        self.dead = False
        self.reason = ""
        self.leases: list = []

    def __repr__(self) -> str:
        return f"ExternalSource({self.purpose!r}, taken={self.taken}, dead={self.dead})"


class ExternalLease(Lease):
    """A lease on an ExternalSource. frame() gives the photo once; after that there is nothing."""

    def __init__(self, broker, src, lid, feature_id, purpose, ttl_s):
        super().__init__(broker, lid, feature_id, purpose, 0.0, ttl_s, "latest")
        self._src = src

    def frame(self, timeout_s: float = 0.0):
        return self._b._ext_frame(self)

    def frames(self, n: int = RING, timeout_s: float = 2.0) -> list:
        f = self._b._ext_frame(self)
        return [f] if f is not None else []


class CameraBroker:
    def __init__(self, capture_factory=None, clock=None, emit=None, *, config=None, threaded=True,
                 use_default_emit=False) -> None:
        self._cfg = dict(config) if config else {"device": None, "width": 640, "height": 480, "max_fps": MAX_FPS, "ttl_s": 2.0}
        self._injected_factory = capture_factory
        self._factory = capture_factory or self._real_factory
        self._clock = clock or time.monotonic
        self._ind = indicator.Indicator(emit, use_default=use_default_emit)
        self._threaded = threaded
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._read_lock = threading.Lock()
        self._leases: list = []
        self._sources: list = []   # ExternalSource objects that are alive (see register_external_source)
        self._ring = deque(maxlen=RING)
        self._cap = None
        self._idle_since = None
        self._next_read = None
        self._seq = 0
        self._lid = 0
        self._misses = 0
        self._killed = False
        self._dead = False
        self._thread = None
        self._hb_thread = None
        self._hb_fails = 0
        self._observers: list = []
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._stats = {"leases_opened": 0, "device_opens": 0, "frames_captured": 0, "frames_delivered": 0,
                       "read_misses": 0, "kills": 0}
        kill.add_listener(self._on_kill)
        consent.add_listener(self._on_consent)

    # ---------------------------------------------------------------- configuration
    def set_emit(self, emit) -> None:
        self._ind.set_emit(emit)

    def _real_factory(self, w, h, fps):
        return devices.open_device(self._cfg.get("device"), w, h, fps)

    def set_device(self, device_id) -> None:
        """Choose the camera by id for the next time the device opens (one that is open now keeps running until then)."""
        self._cfg["device"] = device_id

    def _device_available(self) -> bool:
        if self._injected_factory is None and sys.platform == "win32":
            # list_devices() would open every index on Windows, with the broker lock held; a driver that hangs there
            # stalled everything. open_device() reports a missing camera itself, under a timeout.
            return devices._cv2() is not None
        return self._injected_factory is not None or bool(devices.list_devices())

    # ---------------------------------------------------------------- leasing
    def lease(self, feature_id: str, purpose: str, fps: float = 2, ttl_s: float = 2.0, want: str = "latest") -> Lease:
        if want not in ("latest", "burst"):
            raise CameraError("want must be 'latest' or 'burst'")
        try:
            fps = min(max(float(fps), 0.2), float(min(self._cfg.get("max_fps", MAX_FPS), MAX_FPS)))
            ttl_s = max(0.1, float(ttl_s))
        except (TypeError, ValueError):
            raise CameraError("bad fps or ttl") from None
        src = _armed.get()
        if src is not None and src.owner is self:
            return self._lease_external(src, feature_id, purpose, ttl_s)
        with self._lock:
            if self._dead:
                raise CameraError("camera shut down")
            if kill.is_tripped():
                raise CameraError("killed")
            if not consent.is_granted(feature_id):
                raise CameraError("no consent")
            if not self._device_available():
                raise CameraError("no camera")
            if not self._ind.available():
                raise CameraError("indicator unavailable")
            self._lid += 1
            ls = Lease(self, self._lid, feature_id, str(purpose), fps, ttl_s, want)
            now = self._clock()
            ls._next_due = now
            ls.opened_at = now
            self._leases.append(ls)
            try:
                self._publish(strict=True)   # the indicator goes out before the device opens
            except CameraError:
                self._leases.remove(ls)
                raise
            try:
                self._ensure_open()
            except Exception as e:  # noqa: BLE001
                self._leases.remove(ls)
                self._publish(strict=False)
                if isinstance(e, CameraError):
                    raise
                raise CameraError(f"could not open the camera: {e}") from e
            self._idle_since = None
            self._stats["leases_opened"] += 1
            self._notify({"event": "open", "lease_id": ls.id, "feature_id": ls.feature_id})
            if self._threaded:
                self._start_threads()
            self._wake.set()
            return ls

    def _ensure_open(self) -> None:
        if self._cap is None:
            self._cap = self._factory(int(self._cfg.get("width", 640)), int(self._cfg.get("height", 480)), MAX_FPS)
            self._stats["device_opens"] += 1
            self._misses = 0
            self._next_read = None
        elif self._idle_since is not None:
            self._next_read = None

    def _release(self, ls: Lease) -> None:
        if isinstance(ls, ExternalLease):
            return self._release_external(ls)
        with self._lock:
            ls._closed = True
            if ls in self._leases:
                self._leases.remove(ls)
                self._end(ls, "closed")
                self._after_leases_changed()

    # ---------------------------------------------------------------- observers (counters only, never content)
    def add_observer(self, cb) -> None:
        """cb(event: dict) on every lease start and end. Events carry no frame data and no purpose text:
        {"event": "open", "lease_id", "feature_id"} and {"event": "close", "lease_id", "feature_id", "seconds",
        "cloud_seconds", "reason"} (seconds on the broker's clock). Called under the broker lock, so keep it quick;
        an observer that raises is ignored."""
        with self._lock:
            if cb not in self._observers:
                self._observers.append(cb)

    def remove_observer(self, cb) -> None:
        with self._lock:
            if cb in self._observers:
                self._observers.remove(cb)

    def _notify(self, ev: dict) -> None:
        for cb in list(self._observers):
            try:
                cb(dict(ev))
            except Exception:  # noqa: BLE001  (an observer can never keep the camera on or off)
                pass

    def _set_cloud(self, ls: Lease, flag: bool) -> None:
        now = self._clock()
        if flag and not ls.cloud:
            ls._cloud_since = now
        elif not flag and ls.cloud and ls._cloud_since is not None:
            ls.cloud_s += max(0.0, now - ls._cloud_since)
            ls._cloud_since = None
        ls.cloud = flag

    def _end(self, ls: Lease, reason: str) -> None:
        """A lease is over (closed, killed, revoked, dropped): tell the observers once."""
        if ls._ended:
            return
        ls._ended = True
        self._set_cloud(ls, False)
        self._notify({"event": "close", "lease_id": ls.id, "feature_id": ls.feature_id, "reason": reason,
                      "seconds": max(0.0, self._clock() - ls.opened_at), "cloud_seconds": ls.cloud_s})

    def _after_leases_changed(self) -> None:
        if not self._leases:
            self._idle_since = self._clock()
            self._ring.clear()
        self._publish(strict=False)
        self._wake.set()

    # ---------------------------------------------------------------- frames out
    def _lease_frame(self, ls: Lease, timeout_s: float = 0.0):
        with self._lock:
            self._check(ls)
            f = ls._latest
            if f is None and timeout_s > 0:
                got = self._lease_frames(ls, 1, timeout_s)
                f = got[-1] if got else None
            if f is None:
                return None
            if self._clock() - f.ts > ls.ttl_s:
                ls._latest = None
                return None
            return f

    def _lease_frames(self, ls: Lease, n: int, timeout_s: float) -> list:
        n = max(1, min(int(n), RING))
        end = time.monotonic() + max(0.0, timeout_s)
        with self._cv:
            while True:
                self._check(ls)
                now = self._clock()
                fresh = [f for f in ls._buf if now - f.ts <= ls.ttl_s]
                if len(fresh) >= n or time.monotonic() >= end:
                    return fresh[-n:]
                self._cv.wait(timeout=max(0.0, min(0.1, end - time.monotonic())))

    def _check(self, ls: Lease) -> None:
        if ls._reason:
            raise CameraError(ls._reason)
        if kill.is_tripped():
            ls._reason = "killed"
            raise CameraError("killed")
        if ls._closed:
            raise CameraError("lease closed")

    # ---------------------------------------------------------------- the capture loop
    def step(self) -> bool:
        """One capture iteration (the thread calls this; tests call it by hand with a fake clock). Returns False
        when there is nothing left to do (no leases and the device is closed)."""
        with self._lock:
            if self._dead:
                return False
            now = self._clock()
            self._expire_sources(now)
            if not self._leases:
                if self._cap is None:
                    return False
                if self._idle_since is not None and now - self._idle_since >= GRACE_S:
                    self._close_device()
                    return False
                return True   # in the grace window: the device is held but nobody is reading it
            cap = self._cap
            rate = min(float(self._cfg.get("max_fps", MAX_FPS)), MAX_FPS, max(l.fps for l in self._leases))
            if cap is None:
                return False
            if self._next_read is not None and now + 1e-9 < self._next_read:
                return True
            period = 1.0 / rate
            self._next_read = (now if self._next_read is None or now - self._next_read > period
                               else self._next_read) + period
        with self._read_lock:
            data = None if cap is not self._cap else cap.read()
        with self._lock:
            if self._dead or cap is not self._cap or not self._leases or self._killed:
                return True
            now = self._clock()
            if data is None:
                self._stats["read_misses"] += 1
                self._misses += 1
                if self._misses >= LOST_AFTER:
                    self._drop_all("camera lost")
                    return False
                return True
            self._misses = 0
            self._seq += 1
            shape = getattr(data, "shape", (0, 0))
            try:
                data.setflags(write=False)
            except (AttributeError, ValueError):
                pass
            f = Frame(now, int(shape[1]) if len(shape) > 1 else 0, int(shape[0]), data, self._seq)
            self._stats["frames_captured"] += 1
            self._ring.append(f)
            ttl = max(l.ttl_s for l in self._leases)
            while self._ring and now - self._ring[0].ts > ttl:
                self._ring.popleft()
            for l in self._leases:
                if now + 1e-9 >= l._next_due:
                    period = 1.0 / l.fps
                    l._next_due = l._next_due + period if now - l._next_due < period else now + period
                    l._latest = f
                    l._buf.append(f)
                    l.received += 1
                    self._stats["frames_delivered"] += 1
                while l._buf and now - l._buf[0].ts > l.ttl_s:
                    l._buf.popleft()
            self._cv.notify_all()
            return True

    def _run(self) -> None:
        while True:
            alive = self.step()
            with self._lock:
                if not alive and (not self._leases or self._dead):
                    self._thread = None
                    return
                if self._leases and self._next_read is not None:
                    delay = max(0.0, min(self._next_read - self._clock(), 0.25))
                else:
                    delay = 0.05
                self._wake.clear()
            self._wake.wait(delay)

    def _hb_run(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            with self._lock:
                self._expire_sources(self._clock())
                if (not self._leases and not self._sources) or self._dead:
                    self._hb_thread = None
                    return
                self.heartbeat()

    def _start_threads(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="camera-capture", daemon=True)
            self._thread.start()
        if self._hb_thread is None or not self._hb_thread.is_alive():
            self._hb_thread = threading.Thread(target=self._hb_run, name="camera-indicator", daemon=True)
            self._hb_thread.start()

    def heartbeat(self) -> None:
        """Repeat the indicator state. If the indicator cannot be delivered several times in a row, nobody can see
        the camera is on, so every lease is dropped."""
        with self._lock:
            if not self._leases and not self._sources:
                return
            if self._publish(strict=False):
                self._hb_fails = 0
            else:
                self._hb_fails += 1
                if self._hb_fails >= MAX_HB_FAILS:
                    self._drop_all("indicator failed")

    # ---------------------------------------------------------------- the indicator
    def _publish(self, strict: bool) -> bool:
        rows = [(l.feature_id, l.purpose, l.fps, l.cloud) for l in self._leases]
        for src in self._sources:   # a photo held in memory shows the same dot: 'local', purpose 'phone photo'
            if src.leases:
                rows += [(l.feature_id, src.purpose, 0, l.cloud) for l in src.leases]
            else:
                rows.append(("phone-lens", src.purpose, 0, False))
        payload = indicator.build(rows, killed=self._killed)
        ok = self._ind.push(payload, strict=strict) is not False
        return ok

    def mark_cloud(self, feature_id: str, flag: bool = True) -> int:
        """vision calls this just before a frame leaves the machine: the indicator turns amber first."""
        with self._lock:
            hit = [l for l in self._leases if l.feature_id == feature_id]
            hit += [l for s in self._sources for l in s.leases if l.feature_id == feature_id]
            for l in hit:
                self._set_cloud(l, flag)
            if hit:
                self._publish(strict=False)
            return len(hit)

    # ---------------------------------------------------------------- stopping
    def _close_cap(self, cap) -> None:
        got = self._read_lock.acquire(timeout=1.0)
        try:
            cap.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            if got:
                self._read_lock.release()

    def _close_device(self) -> None:
        cap, self._cap = self._cap, None
        self._idle_since = None
        self._next_read = None
        self._ring.clear()
        if cap is not None:
            self._close_cap(cap)

    def _drop_all(self, reason: str, killed: bool = False) -> None:
        for l in self._leases:
            l._reason = reason
            l._latest = None
            l._buf.clear()
            self._end(l, reason)
        self._leases = []
        for src in list(self._sources):
            self._drop_source(src, reason)
        if killed:
            self._killed = True
        self._close_device()
        self._publish(strict=False)
        self._wake.set()
        self._cv.notify_all()

    def _on_kill(self, tripped: bool) -> None:
        with self._lock:
            if tripped:
                self._stats["kills"] += 1
                self._drop_all("killed", killed=True)
            else:
                self._killed = False
                self._publish(strict=False)

    def _on_consent(self, feature_id) -> None:
        with self._lock:
            changed = False
            for l in list(self._leases):
                if not consent.is_granted(l.feature_id):
                    l._reason, l._latest = "no consent", None
                    l._buf.clear()
                    self._leases.remove(l)
                    self._end(l, "no consent")
                    changed = True
                elif l.cloud and not consent.cloud_allowed(l.feature_id):
                    self._set_cloud(l, False)
                    changed = True
            for src in list(self._sources):
                for l in list(src.leases):
                    if not consent.is_granted(l.feature_id):
                        l._reason = "no consent"
                        self._drop_source(src, "no consent")
                        changed = True
                        break
                    if l.cloud and not consent.cloud_allowed(l.feature_id):
                        l.cloud = False
                        changed = True
            if changed:
                self._after_leases_changed()

    # ---------------------------------------------------------------- photos from outside (the phone lens)
    def register_external_source(self, token: str, image, purpose: str = "phone photo") -> ExternalSource:
        """Hold one photo (a BGR array) as a one-shot source for a feature to use unchanged. `token` is the capture
        token's hash or any id; it is only used to name the source. The indicator goes out first, at level 'local'
        with the purpose given; if it cannot, nothing is registered (the same fail-closed rule as the camera)."""
        with self._lock:
            if self._dead:
                raise CameraError("camera shut down")
            if kill.is_tripped():
                raise CameraError("killed")
            if not self._ind.available():
                raise CameraError("indicator unavailable")
            now = self._clock()
            self._seq += 1
            shape = getattr(image, "shape", (0, 0))
            try:
                image.setflags(write=False)
            except (AttributeError, ValueError):
                pass
            frame = Frame(now, int(shape[1]) if len(shape) > 1 else 0, int(shape[0]), image, self._seq)
            src = ExternalSource(self, hashlib.sha256(str(token).encode()).hexdigest()[:12], frame, str(purpose), now + EXTERNAL_TTL_S)
            self._sources.append(src)
            try:
                self._publish(strict=True)
            except CameraError:
                self._sources.remove(src)
                raise
            if self._threaded:
                self._start_threads()
            return src

    @contextmanager
    def use_external(self, src: ExternalSource):
        """Inside this block (this thread), a feature's ordinary broker.lease(...) is served by the photo instead of
        the camera. The photo is dropped when the block ends, used or not."""
        tok = _armed.set(src)
        try:
            yield src
        finally:
            _armed.reset(tok)
            with self._lock:
                self._drop_source(src, "done")
                self._publish(strict=False)

    def _lease_external(self, src: ExternalSource, feature_id: str, purpose: str, ttl_s: float) -> ExternalLease:
        with self._lock:
            if self._dead:
                raise CameraError("camera shut down")
            if kill.is_tripped():
                raise CameraError("killed")
            if not consent.is_granted(feature_id):
                raise CameraError("no consent")
            self._expire_sources(self._clock())
            if src.dead:
                raise CameraError(src.reason or "photo already used")
            if src.leased or src.taken:
                raise CameraError("photo already used")
            if not self._ind.available():
                raise CameraError("indicator unavailable")
            self._lid += 1
            ls = ExternalLease(self, src, self._lid, feature_id, str(purpose), max(0.1, float(ttl_s)))
            src.leased = True
            src.leases.append(ls)
            self._publish(strict=False)
            return ls

    def _ext_frame(self, ls: ExternalLease):
        with self._lock:
            self._check(ls)
            src = ls._src
            if src.dead or src.taken or src._frame is None:
                return None
            f, src._frame, src.taken = src._frame, None, True
            ls.received += 1
            self._stats["frames_delivered"] += 1
            return f

    def _release_external(self, ls: ExternalLease) -> None:
        with self._lock:
            ls._closed = True
            src = ls._src
            if ls in src.leases:
                src.leases.remove(ls)
            self._drop_source(src, "done")
            self._publish(strict=False)

    def _drop_source(self, src: ExternalSource, reason: str) -> None:
        if src in self._sources:
            self._sources.remove(src)
        src.dead, src.reason, src._frame = True, src.reason or reason, None
        for l in src.leases:
            l._reason = l._reason or reason
        src.leases = []

    def _expire_sources(self, now: float) -> None:
        stale = [s for s in self._sources if now >= s.expires]
        for s in stale:
            self._drop_source(s, "photo expired")
        if stale:
            self._publish(strict=False)

    def shutdown(self) -> None:
        with self._lock:
            self._dead = True
            self._drop_all("shutdown")
        self._stop.set()
        self._wake.set()
        kill.remove_listener(self._on_kill)
        consent.remove_listener(self._on_consent)
        for t in (self._thread, self._hb_thread):
            if t is not None and t is not threading.current_thread():
                t.join(timeout=1.0)

    # ---------------------------------------------------------------- introspection (counts only, no content)
    def close_feature(self, feature_id: str, wait_s: float = 1.0) -> int:
        """Close every lease a feature still holds. Does not wait past wait_s for a broker that is busy opening a device."""
        if not self._lock.acquire(timeout=wait_s):
            return 0
        try:
            mine = [l for l in self._leases if l.feature_id == feature_id]
        finally:
            self._lock.release()
        for l in mine:
            l.close()
        return len(mine)

    def active_leases(self, block_s: float | None = None) -> list:
        """The live leases. With block_s, give up after that long (a device that is stuck opening holds the lock) and
        report none instead of freezing the caller."""
        if block_s is not None and not self._lock.acquire(timeout=block_s):
            return []
        elif block_s is not None:
            self._lock.release()
        with self._lock:
            rows = [{"feature_id": l.feature_id, "purpose": l.purpose, "fps": l.fps, "cloud": l.cloud} for l in self._leases]
            rows += [{"feature_id": l.feature_id, "purpose": src.purpose, "fps": 0, "cloud": l.cloud}
                     for src in self._sources for l in src.leases]
            return rows

    def is_active(self) -> bool:
        with self._lock:
            return bool(self._leases) or bool(self._sources)

    def stats(self) -> dict:
        with self._lock:
            return {**self._stats, "leases": len(self._leases), "device_open": self._cap is not None}


_broker = None
_broker_lock = threading.Lock()


def get_broker() -> CameraBroker:
    """The process-wide broker. Creating it opens nothing."""
    global _broker
    with _broker_lock:
        if _broker is None or _broker._dead:
            from . import config
            _broker = CameraBroker(config=config.load(), use_default_emit=True)
        return _broker


def _reset_broker() -> None:
    global _broker
    with _broker_lock:
        if _broker is not None:
            _broker.shutdown()
        _broker = None
