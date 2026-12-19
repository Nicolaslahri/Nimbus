"""Windows-only native helpers for continuous loops. Everything touches ctypes only when sys.platform == 'win32' and
only through an injectable `backends` dict, so the logic (accumulator math, restore on stop, fallbacks) runs in tests
on Linux. Off Windows every public function raises LoopError cleanly instead of crashing on import.

Backends (all optional, defaults are the real Win32 calls):
  send_wheel(delta)->int      SendInput MOUSEEVENTF_WHEEL, delta in WHEEL_DELTA units, positive = up. Returns events injected.
  send_wheel_legacy(delta)    mouse_event fallback, same units.
  time_begin(ms)/time_end(ms) timeBeginPeriod / timeEndPeriod
  exec_state(flags)->int      SetThreadExecutionState (must be called from the holder thread)
  last_input_tick()->int      GetLastInputInfo dwTime;  tick_count()->int  GetTickCount (both 32-bit)
  foreground()->int           GetForegroundWindow;  is_window(hwnd)->bool  IsWindow
  volume_get()->int|None / volume_set(int)   0..100 master volume (pycaw by default)
  nircmd(args)                fallback runner for volume
  fullscreen_info()->dict|None  {rect, monitor, style, cls}
"""
from __future__ import annotations

import sys
import threading
import time
from contextlib import contextmanager

from .runtime import INPUT_LOCK, Driver, LoopError, speed_value

IS_WIN = sys.platform == "win32"

WHEEL_DELTA = 120
MIN_DELTA = 8            # smallest sub-notch delta worth a SendInput call
MAX_DELTA = 30           # largest sub-notch delta per call (keeps motion smooth)
MIN_HZ, MAX_HZ = 60.0, 120.0
BASE_NOTCHES_PER_S = 1.0  # speed 1.0 = one notch per second (the Linux driver uses 0.6; both stay slow and readable)
FALLBACK_AFTER = 5        # consecutive calls that moved nothing before switching to whole notches
FALLBACK_MIN_S = 0.05     # whole-notch mode never ticks faster than 20 Hz
ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x00000001, 0x00000002
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
WS_CAPTION, WS_THICKFRAME = 0x00C00000, 0x00040000


def _need_win() -> None:
    if not IS_WIN:
        raise LoopError("this needs Windows")


def _be(backends, name, real):
    """The injected backend if given, else the real one (which raises LoopError off Windows)."""
    if backends and name in backends:
        return backends[name]
    return real


# ---------- real Win32 backends (only built on Windows, lazily) ----------

def _user32():
    _need_win()
    import ctypes
    return ctypes.windll.user32  # type: ignore[attr-defined]


def _kernel32():
    _need_win()
    import ctypes
    return ctypes.windll.kernel32  # type: ignore[attr-defined]


def _real_send_wheel(delta: int) -> int:
    _need_win()
    import ctypes
    from ctypes import wintypes

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    inp = INPUT(type=0, mi=MOUSEINPUT(0, 0, ctypes.c_uint(int(delta) & 0xFFFFFFFF).value, 0x0800, 0, 0))
    return int(ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)))  # type: ignore[attr-defined]


def _real_send_wheel_legacy(delta: int) -> None:
    import ctypes
    _user32().mouse_event(0x0800, 0, 0, ctypes.c_uint(int(delta) & 0xFFFFFFFF).value, 0)


def _real_time(fn: str):
    def call(ms: int) -> None:
        getattr(ctypes_winmm(), fn)(int(ms))
    return call


def ctypes_winmm():
    _need_win()
    import ctypes
    return ctypes.windll.winmm  # type: ignore[attr-defined]


def _real_exec_state(flags: int) -> int:
    return int(_kernel32().SetThreadExecutionState(flags))


def _real_last_input_tick() -> int:
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
    li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not _user32().GetLastInputInfo(ctypes.byref(li)):
        raise LoopError("GetLastInputInfo failed")
    return int(li.dwTime)


def _real_tick_count() -> int:
    return int(_kernel32().GetTickCount()) & 0xFFFFFFFF


def _real_foreground() -> int:
    return int(_user32().GetForegroundWindow() or 0)


def _real_is_window(hwnd: int) -> bool:
    return bool(_user32().IsWindow(hwnd))


def _real_fullscreen_info() -> dict | None:
    import ctypes
    from ctypes import wintypes
    u = _user32()
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return None
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    MONITOR_DEFAULTTONEAREST = 2

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD)]
    mi = MONITORINFO(); mi.cbSize = ctypes.sizeof(MONITORINFO)
    u.GetMonitorInfoW(u.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST), ctypes.byref(mi))
    buf = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, buf, 256)
    style = u.GetWindowLongW(hwnd, -16) & 0xFFFFFFFF
    m = mi.rcMonitor
    return {"rect": (r.left, r.top, r.right, r.bottom), "monitor": (m.left, m.top, m.right, m.bottom),
            "style": style, "cls": buf.value}


def _real_volume():
    """(get, set) from pycaw, else None."""
    try:
        from comtypes import CLSCTX_ALL  # type: ignore
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume  # type: ignore
        from ctypes import POINTER, cast
        dev = AudioUtilities.GetSpeakers()
        ep = cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
        return (lambda: int(round(ep.GetMasterVolumeLevelScalar() * 100)),
                lambda v: ep.SetMasterVolumeLevelScalar(max(0, min(100, int(v))) / 100.0, None))
    except Exception:  # noqa: BLE001
        return None


def _real_nircmd(args: list[str]) -> None:
    import shutil
    import subprocess
    exe = shutil.which("nircmd") or shutil.which("nircmdc")
    if not exe:
        raise LoopError("no volume control: install pycaw or nircmd")
    subprocess.run([exe, *args], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------- timer resolution ----------

@contextmanager
def timer_resolution(ms: int = 1, backends: dict | None = None):
    """Hold a 1 ms system timer for the block so a 60-120 Hz loop is not rounded to 15.6 ms ticks."""
    begin = _be(backends, "time_begin", None) or (_real_time("timeBeginPeriod") if IS_WIN else None)
    end = _be(backends, "time_end", None) or (_real_time("timeEndPeriod") if IS_WIN else None)
    if begin is None or end is None:
        _need_win()
    begin(ms)
    try:
        yield
    finally:
        end(ms)


# ---------- keep awake ----------

class KeepAwake:
    """SetThreadExecutionState is per-thread, so one dedicated thread sets it, waits, then clears it."""

    def __init__(self, backends: dict | None = None) -> None:
        fn = _be(backends, "exec_state", None)
        if fn is None:
            _need_win()
            fn = _real_exec_state
        self.fn = fn
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: Exception | None = None

    @property
    def active(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.active:
            return
        self._stop.clear(); self._ready.clear(); self.error = None
        self._thread = threading.Thread(target=self._hold, name="nimbus-awake", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        if self.error:
            raise LoopError(f"cannot keep the PC awake: {self.error}")

    def _hold(self) -> None:
        try:
            if not self.fn(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED):
                self.error = OSError("SetThreadExecutionState returned 0")
        except Exception as e:  # noqa: BLE001
            self.error = e
        self._ready.set()
        if self.error:
            return
        self._stop.wait()
        try:
            self.fn(ES_CONTINUOUS)
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t:
            t.join(2.0)


_awake: KeepAwake | None = None
_awake_lock = threading.Lock()


def keep_awake_start(backends: dict | None = None) -> KeepAwake:
    global _awake
    with _awake_lock:
        if _awake is None or not _awake.active:
            _awake = KeepAwake(backends)
        _awake.start()
        return _awake


def keep_awake_stop() -> None:
    global _awake
    with _awake_lock:
        a, _awake = _awake, None
    if a:
        a.stop()


# ---------- idle, windows ----------

def idle_ms(backends: dict | None = None) -> int:
    """Milliseconds since the last real keyboard or mouse input (GetLastInputInfo), 32-bit wrap safe."""
    last = _be(backends, "last_input_tick", None)
    now = _be(backends, "tick_count", None)
    if last is None or now is None:
        _need_win()
        last, now = last or _real_last_input_tick, now or _real_tick_count
    return int((now() - last()) & 0xFFFFFFFF)


def foreground_window(backends: dict | None = None) -> int:
    fn = _be(backends, "foreground", None)
    if fn is None:
        _need_win()
        fn = _real_foreground
    return int(fn() or 0)


def window_alive(hwnd, backends: dict | None = None) -> bool:
    if not hwnd:
        return False
    fn = _be(backends, "is_window", None)
    if fn is None:
        _need_win()
        fn = _real_is_window
    return bool(fn(int(hwnd)))


# ---------- master volume ----------

def _volume_pair(backends):
    g, s = _be(backends, "volume_get", None), _be(backends, "volume_set", None)
    if g is not None and s is not None:
        return g, s
    _need_win()
    pair = _real_volume()
    if pair:
        return pair
    nir = _be(backends, "nircmd", None) or _real_nircmd
    return None, lambda v: nir(["setsysvolume", str(int(max(0, min(100, v)) * 655.35))])


def master_volume_get(backends: dict | None = None) -> int | None:
    """0..100, or None when only the write-only nircmd fallback exists."""
    g, _ = _volume_pair(backends)
    return None if g is None else int(g())


def master_volume_set(level: int, backends: dict | None = None) -> None:
    _, s = _volume_pair(backends)
    s(max(0, min(100, int(level))))


# ---------- fullscreen game heuristic ----------

def fullscreen_heuristic(info: dict | None) -> bool:
    """Foreground window exactly covers its monitor, has no caption or resize frame, and is not the desktop/taskbar."""
    if not info:
        return False
    if info.get("cls") in SHELL_CLASSES:
        return False
    r, m = info.get("rect"), info.get("monitor")
    if not r or not m or tuple(r) != tuple(m):
        return False
    return not (info.get("style", 0) & (WS_CAPTION | WS_THICKFRAME))


def is_fullscreen_game(backends: dict | None = None) -> bool:
    fn = _be(backends, "fullscreen_info", None)
    if fn is None:
        _need_win()
        fn = _real_fullscreen_info
    try:
        return fullscreen_heuristic(fn())
    except LoopError:
        raise
    except Exception:  # noqa: BLE001
        return False


# ---------- smooth wheel driver ----------

class WinWheelDriver(Driver):
    """kind 'scroll_native' on Windows. params: speed (multiplier, 1.0 = one notch/s), dir (+1 down, -1 up).
    Smooth mode: whole sub-notch deltas of 8-30 units per SendInput at 60-120 Hz from a drift-free accumulator.
    If SendInput reports nothing injected FALLBACK_AFTER times in a row (blocked by UIPI or an app that ignores
    tiny deltas), switch to whole 120-unit notches at a slower rate through the legacy mouse_event path."""
    kind = "scroll_native"
    label = "scrolling"
    icon = "scroll"
    adjustable = True
    injects_input = True

    def __init__(self, backends: dict | None = None, monotonic=time.monotonic) -> None:
        self.backends = backends or {}
        self.mono = monotonic
        self.send = None
        self.legacy = None
        self.timer_cm = None
        self.acc = 0.0
        self.last = None
        self.sent = 0            # total units sent, signed positive = down
        self.fails = 0
        self.mode = "smooth"     # or "notch"
        self.stopped = False

    def start(self, loop) -> None:
        send = _be(self.backends, "send_wheel", None)
        if send is None:
            _need_win()
            send = _real_send_wheel
        self.send = send
        self.legacy = _be(self.backends, "send_wheel_legacy", None) or (_real_send_wheel_legacy if IS_WIN else None)
        if IS_WIN or "time_begin" in self.backends:
            self.timer_cm = timer_resolution(1, self.backends)
            self.timer_cm.__enter__()
        self.last = self.mono()

    def rate(self, loop) -> float:
        """Signed units per second, positive = down."""
        return speed_value(loop.params.get("speed", 1.0)) * BASE_NOTCHES_PER_S * WHEEL_DELTA * \
            (1 if loop.params.get("dir", 1) >= 0 else -1)

    @staticmethod
    def smooth_interval(rate: float) -> float:
        hz = min(MAX_HZ, max(MIN_HZ, abs(rate) / 12.0))
        return 1.0 / hz

    def _emit(self, units: int) -> bool:
        """Send `units` (positive = down). Windows wheel is positive = up, so negate. True if anything was injected."""
        try:
            with INPUT_LOCK:
                if self.stopped or self.send is None:
                    return False
                n = self.send(-units)
        except Exception:  # noqa: BLE001
            n = 0
        ok = bool(n) if n is not None else True
        if ok:
            self.sent += units
        return ok

    def tick(self, loop):
        if self.stopped or self.last is None:
            return 0.05
        now = self.mono()
        dt = min(max(now - self.last, 0.0), 0.75)   # a stall must not become a jump (> the 0.5 s max sleep)
        self.last = now
        rate = self.rate(loop)
        if rate == 0:
            return 0.05
        if self.acc * rate < 0:                      # direction flipped: drop what was owed the other way
            self.acc = 0.0
        self.acc += rate * dt
        if self.mode == "smooth":
            interval = self.smooth_interval(rate)
            mag = int(abs(self.acc))
            if mag >= MIN_DELTA:
                units = min(mag, MAX_DELTA) * (1 if self.acc > 0 else -1)
                if self._emit(units):
                    self.acc -= units
                    self.fails = 0
                else:
                    self.fails += 1
                    if self.fails >= FALLBACK_AFTER:
                        self.mode = "notch"
                if abs(self.acc) > 4 * MAX_DELTA:    # never let a backlog build up
                    self.acc = 0.0
            else:
                # nothing due yet: sleep until one minimum delta has built up instead of spinning at 60-120 Hz
                interval = max(interval, (MIN_DELTA - mag) / abs(rate))
            return min(interval, 0.5)
        # notch mode: whole 120-unit notches, slower rate
        if abs(self.acc) >= WHEEL_DELTA:
            n = 1 if self.acc > 0 else -1
            units = n * WHEEL_DELTA
            self.acc -= units
            try:
                with INPUT_LOCK:
                    if self.stopped:
                        return 0.05
                    (self.legacy or self.send)(-units)
                self.sent += units
            except Exception:  # noqa: BLE001
                pass
        return max(FALLBACK_MIN_S, min(0.5, WHEEL_DELTA / abs(rate) / 4.0))

    def pause(self, loop) -> None:
        self.last = self.mono()

    def resume(self, loop) -> None:
        self.last = self.mono()
        self.acc = 0.0

    def stop(self, loop, why: str) -> None:
        with INPUT_LOCK:
            self.stopped = True
            self.acc = 0.0
            self.send = None
        cm, self.timer_cm = self.timer_cm, None
        if cm:
            try:
                cm.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass


# ---------- registration ----------

def hooks(backends: dict | None = None) -> dict:
    """Keyword arguments for loops.install(): active_window / window_alive / game_mode / volume_get / volume_set."""
    return {"active_window": lambda: foreground_window(backends),
            "window_alive": lambda h: window_alive(h, backends),
            "game_mode": lambda: is_fullscreen_game(backends),
            "volume_get": lambda: master_volume_get(backends),
            "volume_set": lambda v: master_volume_set(v, backends)}


class WinKeepAwakeDriver(Driver):
    kind = "keep_awake"
    label = "keeping the PC awake"
    icon = "awake"

    def __init__(self, backends: dict | None = None) -> None:
        self.backends = backends
        self.awake = None

    def start(self, loop) -> None:
        self.awake = KeepAwake(self.backends)
        self.awake.start()

    def stop(self, loop, why: str) -> None:
        a, self.awake = self.awake, None
        if a:
            a.stop()


def register(registry, backends: dict | None = None) -> list[str]:
    """Register the Windows drivers on `registry`. Off Windows without injected backends nothing is registered
    (the portable drivers stay in place). Returns the kinds registered."""
    if not IS_WIN and backends is None:
        return []
    registry.drivers["scroll_native"] = lambda: WinWheelDriver(backends)
    registry.drivers["keep_awake"] = lambda: WinKeepAwakeDriver(backends)
    return ["scroll_native", "keep_awake"]
