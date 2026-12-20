"""Opt-in, view-only screen view for the phone.

Flow: the phone sends ``screen_start``; if the Settings opt-in is on and the kill switch is clear, the PC bar gets a
``phone_screen_request`` card; only the PC can answer it (``ScreenManager.answer``). On approval the manager starts one
session: it checks the indicator first (fail closed), then captures a JPEG every 0.5 to 1 s (1 to 2 fps), sends it to
that one device as ``screen_frame`` and repeats ``phone_indicator`` once a second. There is no remote input.

A session ends on: the user (phone Stop or PC Stop), the kill switch, the opt-in being turned off, the PC locking,
the viewer going quiet (no ack for ``idle_s``), the device disconnecting, ``max_s``, an indicator failure, or a capture
error. Frames only go through ``send`` to the phone. They are never emitted as daemon events (the daemon logs every
event), never written to disk and never kept after sending; only the last frame hash is held, to skip repeats.

Messages to the phone: screen_pending {id, expires_s}, screen_denied {reason}, screen_started {fps, max_s, since_ms},
screen_frame {n, w, h, ts, b64}, screen_stopped {reason}.
Messages from the phone: screen_start {fps?}, screen_stop, screen_ack {n}, screen_cancel.
Events to the bar: phone_indicator (consent.indicator_payload), phone_screen_request {id, device, name, expires_s,
t0_ms}, phone_screen_request_done {id, result}. Command from the bar: ``phone_screen_answer {id, ok}`` ->
``ScreenManager.answer(id, ok, by="pc")`` and ``phone_screen_stop`` -> ``ScreenManager.stop("pc")``.
"""
import base64
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import consent as _consent
from .consent import Approvals, ConsentError, Indicator, indicator_payload

MIN_FPS, MAX_FPS = 0.5, 2.0


class CaptureError(Exception):
    """No capture tool, the tool failed, or the picture could not be encoded."""


# -------------------------------------------------------------------------------------------------- encoding

def encode_jpeg(raw: bytes, max_width: int = 1280, quality: int = 55) -> tuple:
    """Raw image bytes (png, ppm, bmp or jpeg) -> (jpeg bytes, width, height), scaled down to max_width."""
    try:
        from PIL import Image
    except ImportError as e:  # the packaged daemon ships Pillow; without it only an already small jpeg could pass
        raise CaptureError("Pillow is needed to encode frames") from e
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
    except Exception as e:  # noqa: BLE001
        raise CaptureError("could not read the captured picture") from e
    im = im.convert("RGB")
    w, h = im.size
    if w > max_width:
        h = max(1, round(h * max_width / w))
        w = max_width
        im = im.resize((w, h), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=int(quality), optimize=False)
    return out.getvalue(), w, h


# ------------------------------------------------------------------------------------------- capture backends

def _run(cmd: list, timeout: float = 5.0) -> bytes:
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise CaptureError(f"{cmd[0]} failed") from e
    if p.returncode != 0 or not p.stdout:
        raise CaptureError(f"{cmd[0]} returned nothing")
    return p.stdout


def _run_to_file(cmd_fn, timeout: float = 5.0) -> bytes:
    d = tempfile.mkdtemp(prefix="nimbus-sv-")
    path = os.path.join(d, "f.png")
    try:
        try:
            subprocess.run(cmd_fn(path), capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, check=True)
            with open(path, "rb") as f:
                data = f.read()
        except (OSError, subprocess.SubprocessError) as e:
            raise CaptureError("capture tool failed") from e
        if not data:
            raise CaptureError("capture tool returned nothing")
        return data
    finally:
        shutil.rmtree(d, ignore_errors=True)  # the picture never stays on disk


class Backend:
    """name + available() + grab() -> raw image bytes. Subclasses are tiny wrappers around one tool."""
    name = "none"

    def available(self) -> bool:
        return False

    def grab(self) -> bytes:
        raise CaptureError("no capture backend")


class GrimBackend(Backend):  # wlroots Wayland (Hyprland, sway, niri...)
    name = "grim"

    def available(self) -> bool:
        return shutil.which("grim") is not None

    def grab(self) -> bytes:
        return _run(["grim", "-t", "ppm", "-"])


class SpectacleBackend(Backend):  # KDE Plasma Wayland
    name = "spectacle"

    def available(self) -> bool:
        return shutil.which("spectacle") is not None

    def grab(self) -> bytes:
        return _run_to_file(lambda p: ["spectacle", "-b", "-n", "-f", "-o", p])


class GnomeShotBackend(Backend):  # GNOME Wayland / X11
    name = "gnome-screenshot"

    def available(self) -> bool:
        return shutil.which("gnome-screenshot") is not None

    def grab(self) -> bytes:
        return _run_to_file(lambda p: ["gnome-screenshot", "-f", p])


class MssBackend(Backend):  # X11 and Windows, fastest when installed
    name = "mss"

    def available(self) -> bool:
        try:
            import mss  # noqa: F401
            return True
        except ImportError:
            return False

    def grab(self) -> bytes:
        try:
            import mss
            import mss.tools
            with mss.mss() as s:
                shot = s.grab(s.monitors[1] if len(s.monitors) > 1 else s.monitors[0])
                return mss.tools.to_png(shot.rgb, shot.size)
        except Exception as e:  # noqa: BLE001
            raise CaptureError("mss failed") from e


class ImageGrabBackend(Backend):  # Windows, macOS and X11 through Pillow
    name = "imagegrab"

    def available(self) -> bool:
        try:
            from PIL import ImageGrab  # noqa: F401
            return sys.platform == "win32" or bool(os.environ.get("DISPLAY"))
        except ImportError:
            return False

    def grab(self) -> bytes:
        try:
            from PIL import ImageGrab
            im = ImageGrab.grab()
            out = io.BytesIO()
            im.save(out, "PNG", compress_level=1)
            return out.getvalue()
        except Exception as e:  # noqa: BLE001
            raise CaptureError("screen grab failed") from e


class _CmdBackend(Backend):
    def __init__(self, name, cmd):
        self.name, self._cmd = name, cmd

    def available(self) -> bool:
        return shutil.which(self._cmd[0]) is not None

    def grab(self) -> bytes:
        return _run(self._cmd)


def candidates(platform: str | None = None, env: dict | None = None) -> list:
    """Capture backends to try, best first, for this OS and session type."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "win32":
        return [MssBackend(), ImageGrabBackend()]
    wayland = bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE") == "wayland"
    if wayland:
        return [GrimBackend(), SpectacleBackend(), GnomeShotBackend()]
    return [MssBackend(), ImageGrabBackend(), _CmdBackend("maim", ["maim", "--format=png"]),
            _CmdBackend("import", ["import", "-window", "root", "png:-"]), GnomeShotBackend()]


def pick_backend(platform: str | None = None, env: dict | None = None):
    """First available backend or None. Wayland portals (GNOME) are not used: their screenshot call prompts every
    time, which a live stream cannot do; those desktops need gnome-screenshot or grim."""
    for b in candidates(platform, env):
        try:
            if b.available():
                return b
        except Exception:  # noqa: BLE001
            continue
    return None


class Capturer:
    """backend + encoder. grab() -> (jpeg, w, h)."""

    def __init__(self, backend=None, max_width: int = 1280, quality: int = 55) -> None:
        self.backend = backend or pick_backend()
        self.max_width, self.quality = max_width, quality

    def available(self) -> bool:
        return self.backend is not None

    @property
    def name(self) -> str:
        return getattr(self.backend, "name", "none")

    def grab(self) -> tuple:
        if self.backend is None:
            raise CaptureError("no screen capture tool found (install grim, spectacle or mss)")
        return encode_jpeg(self.backend.grab(), self.max_width, self.quality)


# ---------------------------------------------------------------------------------------------------- locked probe

def is_locked(platform: str | None = None, run=None) -> bool:
    """True when the PC is locked. Unknown counts as unlocked (otherwise the feature could never run)."""
    platform = platform or sys.platform
    try:
        if platform == "win32":
            import ctypes
            h = ctypes.windll.user32.OpenInputDesktop(0, False, 0x0100)  # fails on the secure (lock) desktop
            if not h:
                return True
            ctypes.windll.user32.CloseDesktop(h)
            return False
        sid = os.environ.get("XDG_SESSION_ID")
        if not sid or not shutil.which("loginctl"):
            return False
        out = (run or (lambda c: subprocess.run(c, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=2).stdout))(
            ["loginctl", "show-session", sid, "-p", "LockedHint", "--value"])
        return out.strip().lower() == "yes"
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------------------------------------- session

class Session:
    """One live viewing session. ``step(now)`` does one tick and returns a stop reason or None, so tests can drive it
    without threads; ``ScreenManager`` runs it in a thread."""

    MAX_INFLIGHT = 2  # frames sent but not acked; beyond this we drop frames instead of queueing

    def __init__(self, mgr, device: str, name: str, fps: float, now: float) -> None:
        self.mgr, self.device, self.name, self.fps = mgr, device, name, fps
        self.started = now
        self.since_ms = int(time.time() * 1000)
        self.last_ack = now
        self.last_indicator = -1e9
        self.last_frame = -1e9
        self.n = 0
        self.acked = 0
        self.last_hash = None
        self.stop_reason = None

    def info(self) -> dict:
        return {"device": self.device, "name": self.name, "fps": self.fps, "since_ms": self.since_ms,
                "max_s": self.mgr.max_s}

    def ack(self, n, now: float) -> None:
        if isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= self.n:
            self.acked = max(self.acked, n)
        self.last_ack = now

    def step(self, now: float):
        m = self.mgr
        if self.stop_reason:
            return self.stop_reason
        if m.consent.is_tripped():
            return "killed"
        if not m.consent.is_allowed():
            return "disabled"
        if m.locked():
            return "locked"
        if now - self.started >= m.max_s:
            return "max_duration"
        if now - self.last_ack >= m.idle_s:
            return "idle"
        if now - self.last_indicator >= 1.0:
            try:
                m.indicator.push(indicator_payload(self.info()), strict=True)
            except ConsentError:
                return "indicator"
            self.last_indicator = now
        if now - self.last_frame < 1.0 / self.fps:
            return None
        self.last_frame = now
        if self.n - self.acked >= self.MAX_INFLIGHT:
            return None  # viewer is behind: drop this frame
        try:
            jpeg, w, h = m.capturer.grab()
        except CaptureError:
            m.capture_errors += 1
            return "error" if m.capture_errors >= 3 else None
        m.capture_errors = 0
        digest = hashlib.blake2b(jpeg, digest_size=12).digest()
        if digest == self.last_hash:
            return None  # nothing changed, send nothing
        self.last_hash = digest
        self.n += 1
        msg = {"t": "screen_frame", "n": self.n, "w": w, "h": h, "ts": int(time.time() * 1000),
               "b64": base64.b64encode(jpeg).decode("ascii")}
        try:
            ok = m.send(self.device, msg)
        except Exception:  # noqa: BLE001
            ok = False
        if ok is False:
            return "disconnect"
        return None


class ScreenManager:
    """Owns the one allowed screen session and the pending approvals.

    send(device_id, msg) -> bool|None   delivers a JSON message to that device; False means the device is gone.
    emit(ev, data)                      daemon event emitter (to the bar).
    """

    def __init__(self, send, emit, capturer=None, consent=_consent, clock=time.monotonic, locked=is_locked,
                 max_s: float = 600.0, idle_s: float = 60.0, default_fps: float = 1.0, run_thread: bool = True,
                 approvals: Approvals | None = None) -> None:
        self.send, self.emit, self.consent, self._clock, self.locked = send, emit, consent, clock, locked
        self.capturer = capturer or Capturer()
        self.indicator = Indicator(emit)
        self.approvals = approvals or Approvals(clock=clock)
        self.max_s, self.idle_s = float(max_s), float(idle_s)
        self.default_fps = max(MIN_FPS, min(MAX_FPS, float(default_fps)))
        self.run_thread = run_thread
        self.capture_errors = 0
        self._lock = threading.RLock()
        self._session: Session | None = None
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._closed = False
        self._fps_for: dict = {}
        self._reaper: threading.Thread | None = None
        consent.add_listener(self._on_consent)

    # --- state
    def active(self) -> dict | None:
        s = self._session
        return s.info() if s else None

    # --- phone side
    def handle(self, device: str, name: str, msg: dict) -> None:
        """Called by the gateway for screen_* messages from an authenticated device."""
        t = msg.get("t")
        if t == "screen_start":
            self.request(device, name, msg.get("fps"))
        elif t == "screen_stop":
            self.stop("user", device=device)
        elif t == "screen_cancel":
            self.cancel_request(device)
        elif t == "screen_ack":
            s = self._session
            if s and s.device == device:
                s.ack(msg.get("n"), self._clock())

    def _deny(self, device: str, reason: str) -> None:
        self._send(device, {"t": "screen_denied", "reason": reason})

    def _send(self, device: str, msg: dict) -> None:
        try:
            self.send(device, msg)
        except Exception:  # noqa: BLE001
            pass

    def request(self, device: str, name: str, fps=None) -> None:
        if self._closed:
            return
        if self.consent.is_tripped():
            return self._deny(device, "killed")
        if not self.consent.is_allowed():
            return self._deny(device, "disabled")
        if not self.capturer.available():
            return self._deny(device, "no_capture")
        if not self.indicator.available():
            return self._deny(device, "no_indicator")  # fail closed: no light, no stream
        with self._lock:
            if self._session is not None:
                return self._deny(device, "busy")
            try:
                req = self.approvals.create(device, name)
            except ConsentError as e:
                return self._deny(device, "cooldown" if str(e) == "cooldown" else "rate")
            req["fps"] = self._fps(fps)
            self._fps_for[req["id"]] = req["fps"]
        self._ensure_reaper()
        self._send(device, {"t": "screen_pending", "id": req["id"], "expires_s": req["expires_s"]})
        self._push_event("phone_screen_request", {"id": req["id"], "device": device, "name": req["name"],
                                                  "expires_s": req["expires_s"], "t0_ms": req["t0_ms"]})

    def _ensure_reaper(self) -> None:
        if not self.run_thread or (self._reaper is not None and self._reaper.is_alive()):
            return

        def loop():
            while not self._closed and self.approvals.pending():
                time.sleep(1.0)
                self.tick_requests()
        self._reaper = threading.Thread(target=loop, name="phone-screen-reaper", daemon=True)
        self._reaper.start()

    def _fps(self, fps) -> float:
        try:
            f = float(fps)
        except (TypeError, ValueError):
            return self.default_fps
        if f != f:
            return self.default_fps
        return max(MIN_FPS, min(MAX_FPS, f))

    def cancel_request(self, device: str) -> None:
        for r in self.approvals.cancel_device(device):
            self._fps_for.pop(r["id"], None)
            self._push_event("phone_screen_request_done", {"id": r["id"], "result": "cancelled"})

    # --- PC side
    def answer(self, rid: str, ok: bool, by: str = "pc") -> bool:
        """The PC's answer to a request card. Returns True when a session started."""
        try:
            req = self.approvals.answer(rid, bool(ok), by)
        except ConsentError:
            return False
        fps = self._fps_for.pop(rid, self.default_fps)
        self._push_event("phone_screen_request_done", {"id": rid, "result": "approved" if ok else "denied"})
        if not ok:
            self._deny(req["device"], "denied")
            return False
        return self._start(req["device"], req["name"], fps)

    def tick_requests(self) -> None:
        """Lapses timed-out approvals (the manager thread calls this; tests call it directly)."""
        for r in self.approvals.expire():
            self._fps_for.pop(r["id"], None)
            self._push_event("phone_screen_request_done", {"id": r["id"], "result": "timeout"})
            self._deny(r["device"], "timeout")

    def _start(self, device: str, name: str, fps: float) -> bool:
        # re-check everything at the moment of approval: the kill switch or opt-in may have changed meanwhile
        if self.consent.is_tripped():
            self._deny(device, "killed")
            return False
        if not self.consent.is_allowed():
            self._deny(device, "disabled")
            return False
        with self._lock:
            if self._session is not None or self._closed:
                self._deny(device, "busy")
                return False
            s = Session(self, device, name, fps, self._clock())
            try:  # indicator first: if the light cannot be shown, nothing is captured
                self.indicator.push(indicator_payload(s.info()), strict=True)
            except ConsentError:
                self._deny(device, "no_indicator")
                return False
            s.last_indicator = s.started
            self.capture_errors = 0
            self._session = s
        self._send(device, {"t": "screen_started", "fps": fps, "max_s": int(self.max_s), "since_ms": s.since_ms})
        if self.run_thread:
            self._thread = threading.Thread(target=self._run, args=(s,), name="phone-screen", daemon=True)
            self._thread.start()
        return True

    # --- ending
    def stop(self, reason: str = "user", device: str | None = None) -> bool:
        with self._lock:
            s = self._session
            if s is None or (device is not None and s.device != device):
                return False
            self._session = None
        self._finish(s, reason)
        return True

    def _finish(self, s: Session, reason: str) -> None:
        s.stop_reason = reason
        self._wake.set()
        # the indicator goes off only after the stream is cut, and a failing emit must not keep the stream alive
        try:
            self.indicator.push(indicator_payload(None, killed=self.consent.is_tripped()), strict=False)
        except Exception:  # noqa: BLE001
            pass
        self._send(s.device, {"t": "screen_stopped", "reason": reason})

    def on_disconnect(self, device: str) -> None:
        """The gateway calls this when a device's socket closes or the device is revoked."""
        self.cancel_request(device)
        self.stop("disconnect", device=device)

    def kill(self, reason: str = "user") -> None:
        """Kill switch from the bar or a voice phrase: trip it, stop everything now."""
        self.consent.trip(reason)

    def _on_consent(self, arg) -> None:
        if arg is True:
            for r in self.approvals.cancel_all():
                self._fps_for.pop(r["id"], None)
                self._push_event("phone_screen_request_done", {"id": r["id"], "result": "killed"})
                self._deny(r["device"], "killed")
            self.stop("killed")
        elif arg is None and not self.consent.is_allowed():
            self.stop("disabled")

    def shutdown(self) -> None:
        self._closed = True
        self.consent.remove_listener(self._on_consent)
        self.stop("shutdown")
        for r in self.approvals.cancel_all():
            self._push_event("phone_screen_request_done", {"id": r["id"], "result": "cancelled"})

    def _push_event(self, ev: str, data: dict) -> None:
        try:
            self.emit(ev, data)
        except Exception:  # noqa: BLE001
            pass

    # --- thread
    def _run(self, s: Session) -> None:
        while not self._closed:
            if self._session is not s:
                return
            try:
                reason = s.step(self._clock())
            except Exception:  # noqa: BLE001  (never leave a stream running on an unexpected error)
                reason = "error"
            if reason:
                self.stop(reason, device=s.device)
                return
            self._wake.wait(0.1)
            self._wake.clear()

