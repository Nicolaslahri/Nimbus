"""Linux microphone capture via ``parec`` (PulseAudio / PipeWire-pulse).

ParecSource implements core.Source. No call blocks past POLL_S (0.5 s): the
child's stdout is O_NONBLOCK and read with select + os.read. Stall and EOF are
raised to the caller (capture.py decides about restarts); a daemon tracker
follows the default source (``pactl get-default-source`` is the truth,
``pactl subscribe`` only wakes the poller early) and the source respawns parec
on the new name. A ``*.monitor`` source is never used as the mic.
"""
from __future__ import annotations

import errno
import fcntl
import os
import select
import signal
import subprocess
import threading
from typing import Callable, Iterator, Optional

from .core import FRAME_BYTES, Ctx, Frame

__all__ = [
    "ParecSource", "CaptureError", "CaptureStall", "CaptureEOF",
    "list_sources", "monitor_of_default_sink", "default_source", "is_monitor",
    "parec_argv", "is_aec_source",
]

POLL_S = 0.5
TERM_GRACE_S = 0.3
CLOSE_BUDGET_S = 1.0
PACTL_TIMEOUT_S = 1.5
READ_CHUNK = 4096


class CaptureError(RuntimeError):
    pass


class CaptureStall(CaptureError):
    """No audio bytes for cfg.audio.stall_s."""


class CaptureEOF(CaptureError):
    """parec closed its stdout (died or was killed)."""


def is_monitor(name: Optional[str]) -> bool:
    return bool(name) and name.endswith(".monitor")


def is_aec_source(name: Optional[str]) -> bool:
    """A PipeWire echo-cancel virtual mic (same test as aec.detect_native)."""
    if not name or is_monitor(name):
        return False
    low = name.lower()
    return "echo-cancel" in low or "nimbus mic (aec)" in low


def parec_argv(device: Optional[str]) -> list[str]:
    argv = ["parec", "--rate=16000", "--channels=1", "--format=s16le", "--latency-msec=40"]
    if device:
        argv.append(f"--device={device}")
    return argv


# -- pactl helpers -----------------------------------------------------
def _run(argv: list[str], timeout: float = PACTL_TIMEOUT_S) -> Optional[str]:
    """Run a short command; stdout text, or None if missing/failed/timed out."""
    try:
        p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8", "replace")


Runner = Callable[[list[str]], Optional[str]]


def default_source(runner: Optional[Runner] = None) -> Optional[str]:
    out = (runner or _run)(["pactl", "get-default-source"])
    name = out.strip() if out else ""
    return name or None


def list_sources(runner: Optional[Runner] = None, include_monitors: bool = False) -> list[str]:
    """Source names from ``pactl list short sources``. Monitors are excluded by default."""
    out = (runner or _run)(["pactl", "list", "short", "sources"])
    names: list[str] = []
    for line in (out or "").splitlines():
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) < 2:
            continue
        n = parts[1].strip()
        if n and (include_monitors or not is_monitor(n)):
            names.append(n)
    return names


def monitor_of_default_sink(runner: Optional[Runner] = None) -> str:
    """Name of the default sink's monitor source (for AEC reference); '' if unknown."""
    out = (runner or _run)(["pactl", "get-default-sink"])
    sink = out.strip() if out else ""
    return f"{sink}.monitor" if sink else ""


def _pick_mic(runner: Optional[Runner], prefer_aec: bool = False) -> Optional[str]:
    """Echo-cancelled mic if wanted and present; else the default source if it is
    a real mic; else first non-monitor; else None.

    prefer_aec matters: aec.py tags frames F_AEC whenever a native echo-cancel
    source exists, so capture must really read from it or the tag would lie and
    TV / TTS audio would be trusted as clean."""
    if prefer_aec:
        for n in list_sources(runner):
            if is_aec_source(n):
                return n
    d = default_source(runner)
    if d and not is_monitor(d):
        return d
    srcs = list_sources(runner)
    return srcs[0] if srcs else None


# -- source ------------------------------------------------------------
class ParecSource:
    """core.Source over parec. One instance, one frames() iteration."""

    def __init__(self, ctx: Ctx, *, popen: Optional[Callable] = None,
                 runner: Optional[Runner] = None, killpg: Optional[Callable] = None,
                 poll_s: float = 2.0, track: Optional[bool] = None,
                 subscribe: bool = True, device: Optional[str] = None,
                 monitor: bool = False):
        """device: read exactly this source (a sink monitor is allowed). monitor:
        this is a reference tap (AEC), not the mic: it never beats the capture
        heartbeat, never hits capture.* fault points and never raises a stall
        (a suspended sink delivers nothing, which just means silence)."""
        self.ctx = ctx
        self._monitor = monitor
        self._popen = popen or self._real_popen
        self._runner = runner
        self._killpg = killpg or os.killpg
        self._poll_s = poll_s
        cfgsrc = ctx.cfg.audio.source
        if device:
            self._fixed = device
        else:
            self._fixed = cfgsrc if (cfgsrc and cfgsrc != "default" and not is_monitor(cfgsrc)) else None
        self._explicit = bool(device)
        aec_mode = str(getattr(getattr(ctx.cfg, "aec", None), "mode", "auto") or "auto").lower()
        self._prefer_aec = (not self._explicit) and aec_mode in ("auto", "native")
        self._track = (self._fixed is None) if track is None else track
        self._deferred: list = []           # procs close() killed; frames() closes their pipes
        self._subscribe = subscribe
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._wake = threading.Event()
        self._proc = None
        self._fd = -1
        self._name: Optional[str] = self._fixed
        self._want: Optional[str] = self._fixed
        self._gen = 0                       # bumped when the wanted device changes
        self._seq = 0
        self._tracker: Optional[threading.Thread] = None
        self._sub_proc = None
        self.counters = {"frames": 0, "spawns": 0, "restarts": 0, "empty_polls": 0}

    # -- process management
    @staticmethod
    def _real_popen(argv, **kw):
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, bufsize=0,
                                start_new_session=True, **kw)

    @property
    def device(self) -> Optional[str]:
        return self._name

    def _fixed_vanished(self, name: str) -> bool:
        """True if a configured (non-monitor) mic is certainly not on the system any
        more (unplugged headset). Unknown (pactl missing or silent) counts as present."""
        if self._explicit or not name:
            return False
        srcs = list_sources(self._runner)
        return bool(srcs) and name not in srcs

    def _spawn(self) -> None:
        if not self._monitor:
            self.ctx.fault.hit("capture.open")
        name = self._want
        if self._fixed and name == self._fixed and self._fixed_vanished(name):
            # The pinned mic is gone: falling back to the live default beats retrying
            # a dead name forever. The next reopen re-checks and goes back to it.
            alt = _pick_mic(self._runner, self._prefer_aec)
            self.counters["fixed_missing"] = self.counters.get("fixed_missing", 0) + 1
            name = alt
        try:
            proc = self._popen(parec_argv(name))
        except FileNotFoundError as e:
            raise CaptureError(f"parec not installed: {e}") from e
        except OSError as e:
            raise CaptureError(f"parec spawn failed: {e}") from e
        fd = proc.stdout.fileno()
        fl = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, fl | os.O_NONBLOCK)
        with self._lock:
            self._proc, self._fd, self._name = proc, fd, name
        self.counters["spawns"] += 1

    def _kill_proc(self, from_close: bool = False) -> None:
        """Stop parec. close() runs on another thread than frames(), which may be
        sitting in select()/os.read() on this very fd: closing the pipe here would
        let the number be reused by an unrelated open and frames() would then read
        someone else's bytes. So close() only kills the process; frames() sees EOF
        and closes the pipe itself."""
        with self._lock:
            proc, self._proc, self._fd = self._proc, None, -1
            if proc is not None and from_close:
                self._deferred.append(proc)
        if proc is not None:
            self._terminate(proc, CLOSE_BUDGET_S, close_stdout=not from_close)

    def _close_deferred(self) -> None:
        with self._lock:
            procs, self._deferred = self._deferred, []
        for p in procs:
            try:
                if p.stdout is not None:
                    p.stdout.close()
            except Exception:
                pass

    def _terminate(self, proc, budget: float, close_stdout: bool = True) -> None:
        pid = getattr(proc, "pid", None)

        def sig(s):
            try:
                if pid:
                    self._killpg(pid, s)
                else:
                    proc.send_signal(s)
            except (ProcessLookupError, PermissionError, OSError):
                pass

        sig(signal.SIGTERM)
        try:
            proc.wait(timeout=min(TERM_GRACE_S, budget))
        except Exception:
            sig(signal.SIGKILL)
            try:
                proc.wait(timeout=max(0.05, budget - TERM_GRACE_S))
            except Exception:
                pass
        if not close_stdout:
            return
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass

    # -- default-source tracker
    def _start_tracker(self) -> None:
        if not self._track or self._tracker is not None:
            return
        self._want = _pick_mic(self._runner, self._prefer_aec)       # None -> parec's own default
        self._name = self._want
        self._tracker = threading.Thread(target=self._track_loop, name="capture-track", daemon=True)
        self._tracker.start()
        if self._subscribe:
            threading.Thread(target=self._subscribe_loop, name="capture-sub", daemon=True).start()

    def _track_loop(self) -> None:
        while not self._closed.is_set():
            self._wake.wait(self._poll_s)
            self._wake.clear()
            if self._closed.is_set():
                return
            try:
                self.check_default()
            except Exception:
                pass

    def check_default(self) -> bool:
        """Poll once; on change publish device.changed and schedule a respawn."""
        new = _pick_mic(self._runner, self._prefer_aec)
        if new is None or new == self._want:
            return False
        with self._lock:
            self._want = new
            self._gen += 1
        self.ctx.bus.publish("device.changed", {"name": new})
        return True

    def _subscribe_loop(self) -> None:
        """`pactl subscribe` is only a hint: wake the poller on source/server events."""
        try:
            proc = self._popen(["pactl", "subscribe"])
        except Exception:
            return
        self._sub_proc = proc
        if self._closed.is_set():          # close() ran while we were spawning
            self._terminate(proc, 0.3)
            return
        try:
            fd = proc.stdout.fileno()
            buf = b""
            while not self._closed.is_set():
                r, _, _ = select.select([fd], [], [], POLL_S)
                if not r:
                    continue
                data = os.read(fd, 4096)
                if not data:
                    return
                buf += data
                lines = buf.split(b"\n")
                buf = lines.pop()
                if any(b"source" in ln or b"server" in ln for ln in lines):
                    self._wake.set()
        except Exception:
            return
        finally:
            if self._sub_proc is proc:    # not already taken and killed by close()
                self._sub_proc = None
                self._terminate(proc, 0.3)

    # -- Source API
    def frames(self) -> Iterator[Frame]:
        ctx = self.ctx
        stall_s = ctx.cfg.audio.stall_s
        self._start_tracker()
        buf = bytearray()
        gen = -1
        last_data = ctx.clock.now()
        try:
            while not self._closed.is_set():
                if self._proc is None or gen != self._gen:
                    if self._proc is not None:
                        self.counters["restarts"] += 1
                        self._kill_proc()
                    buf.clear()
                    gen = self._gen
                    self._spawn()
                    last_data = ctx.clock.now()
                fd = self._fd
                if fd < 0:
                    if not self._closed.is_set():
                        self._closed.wait(0.05)       # never spin
                    continue
                if not self._monitor:
                    ctx.fault.hit("capture.read")
                try:
                    r, _, _ = select.select([fd], [], [], POLL_S)
                except (ValueError, OSError):
                    if self._closed.is_set():
                        return
                    raise CaptureEOF("capture fd closed")
                if r:
                    try:
                        data = os.read(fd, READ_CHUNK)
                    except BlockingIOError:
                        data = None
                    except OSError as e:
                        if e.errno in (errno.EAGAIN, errno.EINTR):
                            data = None
                        elif self._closed.is_set():
                            return
                        else:
                            raise CaptureEOF(str(e)) from e
                    if data == b"":
                        if self._closed.is_set():
                            return
                        raise CaptureEOF("parec exited")
                    if data:
                        buf += data
                        last_data = ctx.clock.now()
                        while len(buf) >= FRAME_BYTES:
                            pcm = bytes(buf[:FRAME_BYTES])
                            del buf[:FRAME_BYTES]
                            self.counters["frames"] += 1
                            if not self._monitor:
                                ctx.beats.beat("capture")
                            yield Frame(self._seq, ctx.clock.now(), pcm)
                            self._seq += 1
                        continue
                # empty poll tick
                self.counters["empty_polls"] += 1
                if self._monitor:
                    continue                  # silence is not a fault on a reference tap
                ctx.beats.beat("capture")
                if ctx.clock.now() - last_data >= stall_s:
                    raise CaptureStall(f"no audio for {stall_s:g}s")
        finally:
            self._kill_proc()
            self._close_deferred()

    def close(self) -> None:
        """Idempotent, bounded to ~1 s. Kills the whole parec process group."""
        self._closed.set()
        self._wake.set()
        self._kill_proc(from_close=True)
        sp, self._sub_proc = self._sub_proc, None
        if sp is not None:
            self._terminate(sp, 0.3)
