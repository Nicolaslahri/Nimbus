"""Windows microphone capture via sounddevice (PortAudio), hardened.

Fixes the old SDProc.read infinite loop: a dead stream raises CaptureStall
instead of blocking forever. sounddevice is imported lazily so the module
loads (and is testable with a fake) on Linux.

Callback rule: only count status flags, copy bytes into a bounded queue.
No numpy, no logging, no bus publishing in the callback.
"""
from __future__ import annotations

import collections
import os
import queue
import threading
import time
from typing import Any, Callable, Iterator, Optional

from .core import (F_GAP, FRAME_SAMPLES, SR, Frame, Health, StageBase)

__all__ = ["SoundDeviceSource", "CaptureStall", "CaptureUnavailable"]

QUEUE_MAX = 100
POLL_S = 3.0
CLOSE_BOUND_S = 1.0
OPEN_BOUND_S = 10.0
XRUN_LIMIT = 5
XRUN_WINDOW_S = 10.0


class CaptureStall(RuntimeError):
    """No audio callback for stall_s seconds (or the device changed)."""


class CaptureUnavailable(RuntimeError):
    """sounddevice missing or the stream could not be opened."""


def _bounded(fn: Callable[[], Any], timeout: float,
             on_late: Optional[Callable[[Any], None]] = None):
    """Run fn in a daemon thread. Returns (finished, result, exc); abandons it on timeout.

    If fn finishes only after the timeout its result is handed to on_late (in the
    worker thread), so a resource that opens late (an input stream) is released
    instead of leaking and running forever."""
    box: dict = {}
    lock = threading.Lock()

    def run():
        try:
            box["r"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["e"] = e
        with lock:
            box["done"] = True
            late = box.get("abandoned", False)
        if late and on_late is not None and "r" in box:
            try:
                on_late(box["r"])
            except BaseException:  # noqa: BLE001
                pass

    th = threading.Thread(target=run, name="capwin-bounded", daemon=True)
    th.start()
    th.join(timeout)
    with lock:
        done = bool(box.get("done"))
        if not done:
            box["abandoned"] = True
    return done, box.get("r") if done else None, box.get("e") if done else None


class SoundDeviceSource(StageBase):
    """core.Source: 16 kHz mono int16 frames of 320 samples from the default mic."""

    name = "capture_win"
    # How long Capture waits for the first frame of a new stream before it calls the attempt stalled (capture.py reads it).
    # Importing PortAudio, waking a Bluetooth headset and the WASAPI start (bounded at OPEN_BOUND_S) take longer than the
    # 3 s a wired mic needs; a laptop that cold-started the listener never got a stream through that window.
    first_frame_s = 15.0

    def __init__(self, ctx=None, *, sd=None, device=None, stall_s: Optional[float] = None,
                 poll_s: float = POLL_S, poller: bool = True, loopback: bool = False,
                 restart_on_change: bool = True):
        super().__init__(ctx)
        self._sd = sd
        if device is None and not loopback:   # the input picked in setup (NIMBUS_MIC: an index or a name)
            env = (os.environ.get("NIMBUS_MIC") or "").strip()
            device = (int(env) if env.isdigit() else env) or None
        self._device_arg = device
        self._stall_s = stall_s
        self._poll_s = poll_s
        self._want_poller = poller and not loopback
        self._loopback = loopback
        self._restart_on_change = restart_on_change
        self._q: "queue.Queue[tuple]" = queue.Queue(maxsize=QUEUE_MAX)
        self._closed = threading.Event()
        self._lock = threading.Lock()
        self._stream = None
        self._gap_pending = False
        self._last_cb: float = 0.0
        self._xruns: collections.deque = collections.deque(maxlen=64)
        self._seq = 0
        self._sig: Optional[tuple] = None
        self._changed = False
        self._poll_thread: Optional[threading.Thread] = None
        self._state = "stopped"

    # -- helpers ----------------------------------------------------------
    def _now(self) -> float:
        return self.ctx.clock.now() if self.ctx is not None else time.monotonic()

    def _stall_limit(self) -> float:
        if self._stall_s is not None:
            return self._stall_s
        return self.ctx.cfg.audio.stall_s if self.ctx is not None else 1.0

    def _get_sd(self):
        if self._sd is None:
            try:
                import sounddevice as sd  # lazy: Windows only
            except Exception as e:  # noqa: BLE001
                raise CaptureUnavailable(f"sounddevice not installed or unusable: {e}") from e
            self._sd = sd
        return self._sd

    def _hit(self, point: str) -> None:
        if self.ctx is not None:
            self.ctx.fault.hit(point)

    def _publish(self, topic: str, payload: dict) -> None:
        if self.ctx is not None:
            try:
                self.ctx.bus.publish(topic, payload)
            except Exception:  # noqa: BLE001
                self.counters["publish_err"] += 1

    # -- device resolution --------------------------------------------------
    def _wasapi_index(self, sd) -> Optional[dict]:
        try:
            for api in sd.query_hostapis():
                if "WASAPI" in str(api.get("name", "")).upper():
                    return api
        except Exception:  # noqa: BLE001
            pass
        return None

    def resolve_device(self):
        """Return (device_id_or_None, name). Resolved fresh on every call."""
        sd = self._get_sd()
        if self._device_arg not in (None, "default"):
            dev = self._device_arg
            try:
                info = sd.query_devices(dev)
                return dev, str(info.get("name", dev))
            except Exception:  # noqa: BLE001
                return dev, str(dev)
        key = "default_output_device" if self._loopback else "default_input_device"
        api = self._wasapi_index(sd)
        if api is not None and isinstance(api.get(key), int) and api[key] >= 0:
            idx = api[key]
            try:
                return idx, str(sd.query_devices(idx).get("name", idx))
            except Exception:  # noqa: BLE001
                return idx, str(idx)
        try:
            info = sd.query_devices(kind="output" if self._loopback else "input")
            idx = info.get("index")
            if idx is None:
                d = sd.default.device
                idx = d[1 if self._loopback else 0]
            return idx, str(info.get("name", idx))
        except Exception:  # noqa: BLE001
            return None, "default"

    def _signature(self) -> tuple:
        return tuple(self.resolve_device())

    def poll_once(self) -> bool:
        """Check the default device; publish device.changed on change. True if changed."""
        try:
            sig = self._signature()
        except Exception:  # noqa: BLE001
            self.counters["poll_err"] += 1
            return False
        if self._sig is None:
            self._sig = sig
            return False
        if sig != self._sig:
            old, self._sig = self._sig, sig
            self._changed = True
            self.counters["device_changes"] += 1
            self._publish("device.changed", {"old": old[1], "new": sig[1],
                                             "old_id": old[0], "new_id": sig[0],
                                             "source": self.name})
            return True
        return False

    def _poll_loop(self) -> None:
        due = self._now() + self._poll_s
        while not self._closed.wait(0.25):
            if self._now() >= due:
                due = self._now() + self._poll_s
                self.poll_once()

    # -- stream -------------------------------------------------------------
    def _callback(self, indata, frames, time_info, status) -> None:
        # Real-time thread: counters, copy, queue. Nothing else.
        now = self._now()
        self._last_cb = now
        if status:
            if getattr(status, "input_overflow", False):
                self.counters["input_overflow"] += 1
                self._xruns.append(now)
            if getattr(status, "input_underflow", False):
                self.counters["input_underflow"] += 1
                self._xruns.append(now)
        flags = F_GAP if self._gap_pending else 0
        self._gap_pending = False
        item = (now, bytes(indata), flags)
        try:
            self._q.put_nowait(item)
        except queue.Full:
            try:
                self._q.get_nowait()
            except queue.Empty:
                pass
            self.counters["dropped"] += 1
            self._gap_pending = True
            try:
                self._q.put_nowait(item)
            except queue.Full:
                pass

    def _mme_twin(self, sd, dev) -> Optional[int]:
        """The same microphone under MME (it converts to 16 kHz itself), or None."""
        try:
            name = str(sd.query_devices(dev).get("name", "")).strip()[:31].lower()
            apis = list(sd.query_hostapis())
            for i, d in enumerate(sd.query_devices()):
                if d.get("max_input_channels", 0) < 1:
                    continue
                api = str(apis[d.get("hostapi", 0)].get("name", "")).lower() if 0 <= d.get("hostapi", 0) < len(apis) else ""
                if api == "mme" and str(d.get("name", "")).strip()[:31].lower() == name and name:
                    return i
        except Exception:  # noqa: BLE001
            pass
        return None

    def _candidates(self):
        """(label, factory) in order of preference. Each factory makes a NOT yet started stream."""
        sd = self._get_sd()
        dev, name = self.resolve_device()
        self._sig = (dev, name)
        kw = dict(samplerate=SR, channels=1, dtype="int16", blocksize=FRAME_SAMPLES,
                  device=dev, callback=self._callback)
        out = []
        if hasattr(sd, "WasapiSettings") and self._wasapi_index(sd) is not None:
            def wasapi():
                extra = (sd.WasapiSettings(auto_convert=True, loopback=True) if self._loopback
                         else sd.WasapiSettings(auto_convert=True))
                return sd.RawInputStream(extra_settings=extra, **kw)
            out.append((f"WASAPI auto-convert on {dev!r}", wasapi))
        out.append((f"plain stream on {dev!r}", lambda: sd.RawInputStream(**kw)))
        if not self._loopback and dev is not None:
            # Round 17 (real laptop): every WASAPI/WDM start failed with -9999 WdmSyncIoctl at start(), and the old
            # code only fell back when *creating* the stream. MME for the same mic, then the Windows default input.
            twin = self._mme_twin(sd, dev)
            if twin is not None and twin != dev:
                out.append((f"MME on {twin!r}", lambda: sd.RawInputStream(**{**kw, "device": twin})))
            if self._device_arg in (None, "default"):
                out.append(("default input", lambda: sd.RawInputStream(**{**kw, "device": None})))
        return out

    def _make_stream(self):
        """First candidate that can be created (kept for callers and tests that only create)."""
        errors: list = []
        for label, make in self._candidates():
            try:
                return make()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{label}: {e}")
        raise CaptureUnavailable("; ".join(errors) or "no input stream")

    def _open(self) -> None:
        self._hit("capture.open")
        # WASAPI must be started on the thread that created the stream (a start from
        # another thread fails with -9999 WdmSyncIoctl), so create AND start in one
        # bounded call. A stream that starts late is released by on_late.
        def open_and_start():
            errors: list = []
            for i, (label, make) in enumerate(self._candidates()):   # create AND start each; a start can fail too
                st = None
                try:
                    st = make()
                    st.start()
                    if i:
                        self.counters["fallback_used"] += 1
                    return st
                except BaseException as e:  # noqa: BLE001
                    if st is not None:
                        self._release_late_quiet(st)
                    errors.append(f"{label}: {e}")
            raise CaptureUnavailable("; ".join(errors) or "no input stream")

        done, stream, exc = _bounded(open_and_start, OPEN_BOUND_S,
                                     on_late=self._release_late)
        if not done:
            raise CaptureUnavailable("opening input stream timed out")
        if exc is not None:
            raise CaptureUnavailable(f"cannot open input stream: {exc}") from exc
        self._last_cb = self._now()
        self._stream = stream
        self._state = "running"
        if self._want_poller and (self._poll_thread is None or not self._poll_thread.is_alive()):
            self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True,
                                                 name="capwin-poll")
            self._poll_thread.start()

    @staticmethod
    def _release_late_quiet(stream) -> None:
        for m in ("abort", "stop", "close"):
            fn = getattr(stream, m, None)
            if fn is not None:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

    def _release_late(self, stream) -> None:
        """A stream whose open outlived its time limit: shut it down, nobody wants it."""
        self.counters["late_stream_closed"] += 1
        for m in ("abort", "stop", "close"):
            fn = getattr(stream, m, None)
            if fn is not None:
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

    def _abandon(self, stream) -> bool:
        """stop/abort/close with a total bound; True if it finished in time."""
        def teardown():
            for m in ("abort", "stop", "close"):
                fn = getattr(stream, m, None)
                if fn is not None:
                    try:
                        fn()
                    except Exception:  # noqa: BLE001
                        pass
        done, _, _ = _bounded(teardown, CLOSE_BOUND_S)
        if not done:
            self.counters["close_abandoned"] += 1
        return done

    def _teardown(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is not None:
            self._abandon(stream)

    # -- Source API ---------------------------------------------------------
    def frames(self) -> Iterator[Frame]:
        self._closed.clear()
        self._drain_queue()
        self._changed = False
        self._open()
        try:
            while not self._closed.is_set():
                self._hit("capture.read")
                try:
                    t, pcm, flags = self._q.get(timeout=0.2)
                except queue.Empty:
                    if self._closed.is_set():
                        return
                    idle = self._now() - self._last_cb
                    if idle >= self._stall_limit():
                        self._state = "stalled"
                        self.counters["stalls"] += 1
                        raise CaptureStall(f"no audio callback for {idle:.2f}s")
                    if self._changed and self._restart_on_change:
                        raise CaptureStall("default input device changed")
                    continue
                if self._changed and self._restart_on_change:
                    raise CaptureStall("default input device changed")
                if len(pcm) != FRAME_SAMPLES * 2:
                    self.counters["bad_size"] += 1
                    continue
                self.beat()
                fr = Frame(self._seq, t, pcm, flags)
                self._seq += 1
                yield fr
        finally:
            self._teardown()

    def _drain_queue(self) -> None:
        try:
            while True:
                self._q.get_nowait()
        except queue.Empty:
            pass

    def close(self) -> None:
        self._closed.set()
        self._state = "stopped"
        self._teardown()

    # -- StageBase / Supervisable --------------------------------------------
    def restart(self, level: int) -> None:
        """0 reset counters; >=1 drop the stream so the next frames() reopens."""
        self._xruns.clear()
        if level >= 1:
            self._closed.set()
            self._teardown()

    def stop(self) -> None:
        self.close()
        super().stop()

    def healthy(self) -> bool:
        cut = self._now() - XRUN_WINDOW_S
        recent = sum(1 for t in list(self._xruns) if t >= cut)
        return recent <= XRUN_LIMIT

    def health(self) -> Health:
        h = self.healthy()
        ok = h and self._state == "running"
        state = self._state if h else "xruns"
        return Health(ok, state, self._last_cb, dict(self.counters))

    def loopback_source(self) -> Optional["SoundDeviceSource"]:
        """WASAPI shared loopback of the default output for aec.py, or None."""
        try:
            sd = self._get_sd()
            if not hasattr(sd, "WasapiSettings") or self._wasapi_index(sd) is None:
                return None
            sd.WasapiSettings(auto_convert=True, loopback=True)  # raises if unsupported
        except Exception:  # noqa: BLE001
            return None
        return SoundDeviceSource(self.ctx, sd=sd, stall_s=self._stall_s, loopback=True,
                                 poller=False)
