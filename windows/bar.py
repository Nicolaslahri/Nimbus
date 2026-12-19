"""Nimbus bar for Windows: a frameless Qt Quick window that hosts nimbusd.py and voice/listen.py.

Run it with the venv's pythonw (windows\\install.ps1 sets that up as a Start-up shortcut):
    pythonw windows\\bar.py [--no-voice]
Ctrl+Space shows or hides the bar, Ctrl+Alt+Space taps to talk. The tray icon quits.
Written for Windows 10/11 and not yet run on a real Windows machine; the Qt side also runs on Linux for testing.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

if sys.platform == "win32":  # winfix-r3:bar  Qt puts the GUI thread in a single-threaded COM apartment (OleInitialize);
    # a library that joined it first as multi-threaded (comtypes, pythoncom) made later Qt COM calls fail with an
    # RPC_E_* code. Saying "apartment" up front makes any such library agree with Qt.
    sys.coinit_flags = 0x2

if sys.platform == "win32":  # winfix-r3:updater  swap in a pending venv before Qt (inside that venv) loads
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import updater as _updater
        if _updater.prelaunch(relaunch=[sys.executable, str(Path(__file__).resolve())] + sys.argv[1:]):
            sys.exit(0)
    except SystemExit:
        raise
    except Exception:
        pass

from PySide6.QtCore import QAbstractNativeEventFilter, Property, QObject, QRect, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QFontDatabase, QGuiApplication, QIcon, QRegion
from PySide6.QtQuick import QQuickView
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

WIN = sys.platform == "win32"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import win_bar_support as support  # noqa: E402  (Qt-free helpers: autostart, single instance, drawing bookkeeping)
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import win_dpi  # noqa: E402  (pure DPI/monitor arithmetic shared with desktop.py)
import win_proc  # noqa: E402  (kill_tree: end a child and everything it started)

if WIN:
    # Per-monitor v2 is Qt 6's default; stating it keeps the overlay maths right even if that default moves.
    os.environ.setdefault("QT_QPA_PLATFORM", "windows:dpiawareness=2")
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
import win_store  # noqa: E402
DATA = Path(win_store.data_root() or (Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "nimbus"))  # NIMBUS_DATA overrides
WIN_W, WIN_H, MARGIN = 760, 700, 24  # the window never resizes; the mask makes everything outside the bar click-through


_QT_LEVEL = {0: "debug", 1: "warning", 2: "critical", 3: "fatal", 4: "info"}
_qt_handler = None   # winfix-r3:bar  kept alive: Qt holds only a bare pointer to the callback


def format_qt_message(mode, context, message: str) -> str | None:  # winfix-r3:bar
    """One bar-errors.log line for a Qt / QML message, or None for chatter not worth keeping (Qt's own debug lines).
    QML's console.warn / console.error and every binding or type error come through here, with their file:line."""
    level = _QT_LEVEL.get(int(getattr(mode, "value", mode)), "log")
    category = getattr(context, "category", None) or "default"
    if level in ("debug", "info") and category not in ("qml", "js"):   # console.log in QML is "qml"/"js" debug
        return None
    where = ""
    f, n = getattr(context, "file", None), getattr(context, "line", 0)
    if f:
        where = f"{f}:{n}: " if n else f"{f}: "
    return f"{time.strftime('%H:%M:%S')} [{category}] {level}: {where}{message}"


def install_qt_message_handler() -> bool:  # winfix-r3:bar
    """Route Qt's own output into sys.stderr (which setup_logging pointed at bar-errors.log). Under pythonw Qt's default
    handler writes to a console that does not exist, so a QML error or console.warn vanished."""
    global _qt_handler
    try:
        from PySide6.QtCore import qInstallMessageHandler
    except ImportError:
        return False

    def handler(mode, context, message) -> None:
        try:
            line = format_qt_message(mode, context, message)
            if line and sys.stderr is not None:
                print(line, file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001  (a logging problem must never take the GUI down)
            pass
    _qt_handler = handler
    qInstallMessageHandler(handler)
    return True


_crash_filter = None   # winfix-r4:overlay-tests  keeps the ctypes callback alive


def _install_crash_filter(faulthandler) -> bool:
    """Windows: dump every thread's Python traceback from the unhandled-exception filter, which runs only for a crash
    nothing handled. faulthandler.enable() hooks the first-chance path instead and writes "Windows fatal exception: code
    0x8001010d" for exceptions the program survives."""
    global _crash_filter
    if _crash_filter is not None:
        return True
    try:
        import ctypes
        out = sys.stderr

        @ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
        def _filter(_info):
            try:
                out.write("Windows fatal exception (unhandled)\n")
                faulthandler.dump_traceback(file=out, all_threads=True)
            except Exception:  # noqa: BLE001
                pass
            return 0   # EXCEPTION_CONTINUE_SEARCH: Windows carries on with its own crash handling
        ctypes.windll.kernel32.SetUnhandledExceptionFilter(_filter)
        _crash_filter = _filter
        return True
    except (AttributeError, OSError, ValueError, ImportError):
        return False


def enable_crash_log() -> None:  # winfix-r3:bar
    """faulthandler: a crash in native code leaves its traceback in the log. On Windows it also reports every
    first-chance COM exception that is raised and handled inside Qt or Windows ("Windows fatal exception: code
    0x8001010d" and a traceback, while the bar carries on), so main() turns it on only after start-up is over."""
    if sys.stderr is None or getattr(sys.stderr, "closed", False):
        return
    try:
        import faulthandler
        if sys.platform == "win32":   # winfix-r4:overlay-tests  faulthandler.enable() there also logs first-chance exceptions
            _install_crash_filter(faulthandler)   # (COM 0x8001010d, 0x406d1388 ...) that Qt/Windows handle; log real crashes only
        elif not faulthandler.is_enabled():
            faulthandler.enable(sys.stderr)
    except (RuntimeError, ValueError, OSError, AttributeError):
        pass


def setup_logging(crash_log: bool = True) -> Path | None:  # winfix-r2:bar-install
    """pythonw has no console: sys.stderr and sys.stdout are None, so every print(..., file=sys.stderr) and every Qt or
    QML warning vanished. Point them at <data>\\bar-errors.log (rotated at 1 MB; `*-errors.log*` is what debug reports
    and the uninstaller already know), and let a crash in native code leave its traceback there too."""
    if sys.stderr is not None and getattr(sys.stderr, "isatty", lambda: False)():
        return None   # a terminal run keeps its terminal
    path = DATA / "bar-errors.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.exists() and path.stat().st_size > 1_000_000:
                os.replace(path, path.with_suffix(".log.1"))
        except OSError:
            pass
        f = open(path, "a", buffering=1, encoding="utf-8", errors="replace")
    except OSError:
        return None
    sys.stderr = f
    if sys.stdout is None:
        sys.stdout = f
    install_qt_message_handler()   # winfix-r3:bar
    if crash_log:
        enable_crash_log()
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "nimbus bar starting, pid", os.getpid(), file=f)
    return path


def system_event(message: int, wparam: int) -> str | None:  # winfix-r2:bar-install
    """What a Windows message means to the bar: "resume" (sleep/hibernate ended), "unlock" (session unlocked or
    reconnected), "lock", "display" (monitors added, removed or resized), "dpi" (the window crossed to a monitor with
    different scaling) or None. Pure, so it can be tested without Windows."""
    if message == 0x0218:  # WM_POWERBROADCAST: PBT_APMRESUMEAUTOMATIC / PBT_APMRESUMESUSPEND
        return "resume" if wparam in (0x12, 0x07) else None
    if message == 0x02B1:  # WM_WTSSESSION_CHANGE: WTS_CONSOLE_CONNECT, WTS_REMOTE_CONNECT, SESSION_LOCK, SESSION_UNLOCK
        return {0x1: "unlock", 0x3: "unlock", 0x7: "lock", 0x8: "unlock"}.get(wparam)
    if message == 0x007E:  # WM_DISPLAYCHANGE
        return "display"
    if message == 0x02E0:  # WM_DPICHANGED
        return "dpi"
    return None


_u32 = None


def user32():
    """user32 with the argument and return types of every call this bar makes. Without them ctypes passes a handle as a
    32-bit int, which is only right while handles happen to be small."""
    global _u32
    if _u32 is None:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        u.GetAsyncKeyState.restype = ctypes.c_short
        u.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
        u.RegisterHotKey.restype = wintypes.BOOL
        u.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        u.UnregisterHotKey.restype = wintypes.BOOL
        u.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
        u.SetWindowDisplayAffinity.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = (wintypes.HWND,)
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.c_void_p)
        u.GetMonitorInfoW.restype = wintypes.BOOL
        u.EnumDisplayMonitors.argtypes = (wintypes.HDC, ctypes.POINTER(wintypes.RECT), ctypes.c_void_p, wintypes.LPARAM)
        u.EnumDisplayMonitors.restype = wintypes.BOOL
        _u32 = u
    return _u32


def in_venv() -> bool:
    """True when this bar runs inside a virtual environment (a clone's venv or the installer's)."""
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def _console_python(exe: Path) -> str:
    """pythonw has no console streams, so the children get its python.exe sibling."""
    if WIN and exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


def find_python() -> str:
    """The interpreter for nimbusd.py and listen.py. An explicit NIMBUS_VENV wins; a bar running inside a venv keeps
    its own (so a clone's bar never starts the installed venv's daemon); else the installer's venv under NIMBUS_DATA
    (or %LOCALAPPDATA%\\nimbus); else the interpreter we run in."""
    def venv_python(v: str) -> Path:
        return Path(v) / "Scripts" / "python.exe" if WIN else Path(v) / "bin" / "python"
    explicit = os.environ.get("NIMBUS_VENV", "")
    if explicit and venv_python(explicit).exists():
        return str(venv_python(explicit))
    if in_venv():
        return _console_python(Path(sys.executable))
    if (DATA / "venv").exists() and venv_python(str(DATA / "venv")).exists():
        return str(venv_python(str(DATA / "venv")))
    return _console_python(Path(sys.executable))


def relaunch_python() -> str:
    """The interpreter that restarts the bar itself: the one running it when that is a venv, else the one the
    children use, as pythonw when there is one (no console window)."""
    if in_venv() or not WIN:
        return sys.executable
    exe = Path(find_python())
    if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
        return str(exe.parent / "pythonw.exe")
    return str(exe)


class Child:
    """A child process whose stdout lines go to `on_line` (any thread) and which is restarted when it dies."""

    def __init__(self, name: str, argv: list[str], on_line, on_exit=None, retries: int | None = None,
                 quit_msg: str = "quit", start: bool = True) -> None:
        self.name, self.argv, self.on_line, self.on_exit, self.quit_msg = name, argv, on_line, on_exit, quit_msg
        self.retries = retries  # None: restart forever
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.stopping = False
        self.started = False
        if start:
            self.start()

    def start(self) -> None:  # winfix-r3:bar  the bar starts its children after the orb is on screen (see main)
        with self.lock:
            if self.started or self.stopping:
                return
            self.started = True
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        # NIMBUS_BAR_PID: the venv python.exe is a launcher, so the daemon's parent is not the bar; this lets the daemon
        # tell the bar's window from the user's (list / focus / close / screenshots must skip it).
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1",
               "NIMBUS_BAR_PID": str(os.getpid())}
        quick = 0
        DATA.mkdir(parents=True, exist_ok=True)
        self.errlog = DATA / f"{self.name}-errors.log"   # tracebacks and warnings: what a debug report needs
        while not self.stopping:
            t0 = time.time()
            err = None
            try:
                try:
                    if self.errlog.exists() and self.errlog.stat().st_size > 1_000_000:
                        os.replace(self.errlog, self.errlog.with_suffix(".log.1"))
                except OSError:  # Windows refuses to replace a file another process still holds: keep appending
                    pass
                err = open(self.errlog, "ab")
                self.proc = subprocess.Popen(
                    self.argv, cwd=str(ROOT), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=err, bufsize=0,
                    creationflags=0x08000000 if WIN else 0)  # CREATE_NO_WINDOW: no console flashing up
                for raw in iter(self.proc.stdout.readline, b""):
                    line = raw.decode("utf-8", "replace").strip()
                    if line:
                        self.on_line(line)
            except OSError as e:
                self.on_line(json.dumps({"error": f"{self.name}: {e}"}))
            finally:
                if err:  # the child has its own handle; ours would block log rotation on Windows
                    err.close()
            if self.stopping:
                return
            if self.on_exit:
                self.on_exit()
            # A child that dies at once (a missing package, say) is not restarted forever.
            quick = quick + 1 if time.time() - t0 < 8 else 0
            if self.retries is not None and quick >= self.retries:
                last = ""
                try:  # the last line of the error log usually says what is wrong (a missing package, no microphone)
                    last = [x for x in self.errlog.read_text("utf-8", "replace").splitlines() if x.strip()][-1][:160]
                except (OSError, IndexError):
                    pass
                self.on_line(json.dumps({"error": f"{self.name.capitalize()} stopped: {last or 'unknown error'} "
                                                  f"(details in {self.errlog})"}))
                return
            time.sleep(1.5)

    def write(self, text: str) -> None:
        with self.lock:
            p = self.proc
            if p and p.poll() is None and p.stdin:
                try:
                    p.stdin.write((text.rstrip("\n") + "\n").encode("utf-8"))
                    p.stdin.flush()
                except OSError:
                    pass

    def stop(self, deadline: float | None = None) -> None:
        """Ask the child to quit, wait until `deadline` (time.monotonic, default 2 s from now), then kill its whole
        process tree: on Windows the venv python.exe is a launcher, and killing only it orphans the real child."""
        self.stopping = True
        p = self.proc
        if p and p.poll() is None:
            if deadline is None:
                deadline = time.monotonic() + 2
            try:
                p.stdin.write((self.quit_msg + "\n").encode())
                p.stdin.flush()
            except (OSError, ValueError, AttributeError):
                pass
            try:
                p.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                win_proc.kill_tree(p, win=WIN)
                try:
                    p.wait(1)
                except subprocess.TimeoutExpired:
                    pass


# The elevated sign-in task windows\\install.ps1 -Elevated registers; a NIMBUS_DATA install gets its own (winfix-r2:bar-install).
AUTOSTART_TASK = "Nimbus" + win_proc.instance_suffix()


def _run_cmd(argv: list[str], timeout: float = 15):
    """True/False for success, except for `schtasks /Query ... /XML`, which returns the XML text (or "" when it failed)
    so the caller can tell an enabled task from a disabled one."""
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                           creationflags=0x08000000 if WIN else 0)
        if argv[:2] == ["schtasks", "/Query"] and "/XML" in argv:
            return r.stdout.decode("utf-8", "replace").replace("\x00", "") if r.returncode == 0 else ""
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return "" if "/XML" in argv else False


def autostart_task_state(run=None):
    """None = no such task, False = registered but Disabled (starts nothing at sign-in), True = enabled. The state is
    read from the task's XML (<Settings><Enabled>), which is the same on every Windows language."""
    if run is None and not WIN:
        return None
    out = (run or _run_cmd)(["schtasks", "/Query", "/TN", AUTOSTART_TASK, "/XML"])
    if not out:
        return None
    if isinstance(out, bool):   # a runner that only says whether the task exists
        return True
    import re
    m = re.search(r"<Enabled>\s*(true|false)\s*</Enabled>", out, re.I)
    return not (m and m.group(1).lower() == "false")


def autostart_task_exists(run=None) -> bool:
    """True only for a task that will really start Nimbus at sign-in (a Disabled one does not count)."""
    return bool(autostart_task_state(run))


def autostart_enabled(env=None, run=None) -> bool:
    """On when either mechanism is registered and live (the Start-up shortcut or the installer's enabled scheduled task)."""
    return support.autostart_enabled(env) or autostart_task_exists(run)


def set_autostart(on: bool, bar_py: Path, argv_extra: list[str], python: str, run_ps, env=None, run=None) -> bool:
    """One mechanism only, or Nimbus starts twice at sign-in. On: the non-elevated Start-up shortcut, and the
    elevated task is removed; if that removal is refused (it needs admin) the task stays as the single mechanism and
    no shortcut is written. Off: both are removed. Returns the state afterwards."""
    run = run or _run_cmd
    if on:
        if autostart_task_state(run) is not None:   # registered, enabled or not: try to take it away
            run(["schtasks", "/Delete", "/TN", AUTOSTART_TASK, "/F"])
        if autostart_task_exists(run):
            return True   # the task still starts Nimbus; a shortcut as well would double it
        # no task, or one that is Disabled and starts nothing: the shortcut is the mechanism
        return support.set_autostart(True, bar_py, argv_extra, python, run_ps, env)
    support.set_autostart(False, bar_py, argv_extra, python, run_ps, env)
    if autostart_task_state(run) is not None:
        run(["schtasks", "/Delete", "/TN", AUTOSTART_TASK, "/F"])
    return autostart_enabled(env, run)


def track_draw_line(store: dict, line: str) -> None:  # winfix-r3:bar
    """Remember the daemon's "draw" lines still on screen (id -> raw line), so the overlay windows can be rebuilt after
    sleep or a monitor change without losing them. A clear event empties it; `drawingGone` removes one."""
    if '"draw"' not in line:
        return
    try:
        o = json.loads(line)
    except ValueError:
        return
    if o.get("ev") != "draw" or not isinstance(o.get("data"), dict):
        return
    d = o["data"]
    if d.get("clear"):
        store.clear()
    elif d.get("id") is not None:
        store.pop(str(d["id"]), None)   # a re-sent id goes to the end: replay keeps arrival order
        store[str(d["id"])] = line


class Bridge(QObject):
    """What bar.qml sees as `bridge`."""
    client = Signal(str)       # a JSON line from nimbusd.py
    voice = Signal(str)        # a JSON line from voice/listen.py
    toggled = Signal()         # Ctrl+Space
    talkPressed = Signal()     # Ctrl+Alt+Space
    shown = Signal()           # the window was just shown
    relaunch = Signal()        # an update landed: start a fresh bar and quit this one
    settingsRequested = Signal()  # the tray menu's Settings

    def __init__(self, view: QQuickView, avatar: str, voice_on: bool) -> None:
        super().__init__()
        self.view, self._avatar = view, avatar
        self.settings_path = DATA / "settings.json"
        self._mask_rects: list = []   # the last rectangles QML asked for, kept to re-apply after a DPI change
        self.draws = support.DrawTracker()
        self.draw_lines: dict[str, str] = {}   # winfix-r3:bar  drawings on screen, replayed into rebuilt overlay windows
        self.nimbusd = Child("nimbusd", [find_python(), str(ROOT / "nimbusd.py")], self._client_line, self._client_died,
                             quit_msg='{"cmd":"quit"}', start=False)
        self.voice_proc = Child("voice", [find_python(), str(ROOT / "voice" / "listen.py")], self.voice.emit,
                                self._voice_died, retries=3, start=False) if voice_on else None

    def start_children(self) -> None:  # winfix-r3:bar
        """Start the daemon and the speech side. Done after the orb is on screen: both import heavy packages, and on a
        slow laptop that competed with Qt for the CPU and the disk through the first seconds."""
        for c in (self.nimbusd, self.voice_proc):
            if c:
                c.start()

    # lines arrive on reader threads; emitting a Signal from there is queued to the GUI thread by Qt
    def _client_line(self, line: str) -> None:
        if '"ev": "updated"' in line or '"ev":"updated"' in line:
            self.updated = True
        self.draws.on_line(line)
        track_draw_line(self.draw_lines, line)   # winfix-r3:bar
        self.client.emit(line)

    def _voice_died(self) -> None:
        # Like the Linux bar: the speech side is gone until it restarts, so nothing is listening any more.
        self.voice.emit(json.dumps({"ready": False, "listening": False, "speaking": False}))

    def _client_died(self) -> None:
        if getattr(self, "updated", False):  # the daemon exited to load an update: the bar's own files changed too
            self.relaunch.emit()
            return
        # Same as the Linux bar: the run that was going is over, and the daemon comes back on its own.
        self.client.emit(json.dumps({"ev": "exit", "data": {"ok": False, "error": "The agent stopped; restarting it"}}))

    avatarUrl = Property(str, lambda self: self._avatar, constant=True)

    @Slot(str)
    def send(self, line: str) -> None:
        self.nimbusd.write(line)

    @Slot(str)
    def voiceSend(self, line: str) -> None:
        if self.voice_proc:
            self.voice_proc.write(line)

    @Slot(result=str)
    def loadSettings(self) -> str:
        try:
            return self.settings_path.read_text(encoding="utf-8")
        except OSError:
            return "{}"

    @Slot()
    def startMove(self) -> None:
        """Follow the cursor until the left button is let go. Not startSystemMove: Windows keeps a dragged window's
        top on screen, and the bar sits at the bottom of a tall see-through window, so the orb stopped halfway up."""
        from PySide6.QtGui import QCursor
        import ctypes
        v = self.view
        start, origin = QCursor.pos(), v.position()
        timer = QTimer(self)
        timer.setInterval(10)

        def step():
            p = QCursor.pos()
            v.setPosition(origin.x() + p.x() - start.x(), origin.y() + p.y() - start.y())
            if not (user32().GetAsyncKeyState(0x01) & 0x8000):  # left button released
                timer.stop()
                timer.deleteLater()
                place(v, (v.x(), v.y()))  # pulled back if the bar was dropped off every screen
                save_position(v)
        timer.timeout.connect(step)
        timer.start()

    @Slot(str, bool)
    def drawingGone(self, did: str, clicked: bool) -> None:
        """The overlay removed a drawing. A click on the last one tells the daemon, like the Linux bar does."""
        self.draw_lines.pop(str(did), None)   # winfix-r3:bar
        if self.draws.gone(did, clicked):
            self.nimbusd.write(json.dumps({"cmd": "draw_cleared"}))

    @Slot()
    def resetPosition(self) -> None:
        place(self.view, None)
        save_position(self.view)

    @Slot(str)
    def saveSettings(self, text: str) -> None:
        try:
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            self.settings_path.write_text(text, encoding="utf-8")
        except OSError:
            pass

    @Slot(str)
    def setMask(self, rects_json: str) -> None:
        """Only these rectangles (window coordinates) take the mouse; the rest of the window is click-through."""
        try:
            rects = json.loads(rects_json)
        except ValueError:
            return
        self._mask_rects = rects
        self.applyMask()

    def applyMask(self) -> None:  # winfix-r2:bar-install
        region = QRegion()
        for x, y, w, h in self._mask_rects:
            region = region.united(QRegion(QRect(int(x), int(y), int(w), int(h))))
        self.view.setMask(region)

    def refreshMask(self) -> None:  # winfix-r2:bar-install
        """After the window moved to a monitor with other scaling the native click-through region is in the old
        monitor's pixels: clear it so Qt drops the stale one, then set it again from the saved rectangles."""
        if not self._mask_rects:
            return
        self.view.setMask(QRegion())
        self.applyMask()

    @Slot()
    def quit(self) -> None:
        QApplication.quit()

    def shutdown(self, budget: float = 4.0) -> None:
        """Stop both children at once: they share one deadline instead of taking their turns."""
        deadline = time.monotonic() + budget
        threads = [threading.Thread(target=c.stop, args=(deadline,), daemon=True)
                   for c in (self.nimbusd, self.voice_proc) if c]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()) + 1.5)  # a little over: kill_tree itself needs a moment


# ---------------------------------------------------------------- ResultCard

def _copy_if_changed(src: Path, dst: Path) -> None:
    """Write dst only when its bytes differ. Qt keeps a compiled copy of every QML file and trusts it while the file's
    modified time is unchanged; rewriting identical files on each start made it compile all of them again each time."""
    data = src.read_bytes()
    try:
        if dst.stat().st_size == len(data) and dst.read_bytes() == data:
            return
    except OSError:
        pass
    dst.write_bytes(data)


def build_qml(dest: Path) -> Path:
    """Place the Windows host and shared Qt Quick controls in one component directory."""
    dest.mkdir(parents=True, exist_ok=True)
    _copy_if_changed(HERE / "bar.qml", dest / "bar.qml")
    for name in ("CommandBar.qml", "AssistantPanel.qml", "NimbusButton.qml", "SignalWave.qml",
                 "PermissionPrompt.qml", "ResultCard.qml", "JobCard.qml", "TaskTray.qml", "SetupCard.qml"):
        _copy_if_changed(ROOT / "shell" / name, dest / name)
    return dest / "bar.qml"


# ---------------------------------------------------------------- Windows glue

class HotkeyFilter(QAbstractNativeEventFilter):
    """RegisterHotKey posts WM_HOTKEY to this thread's queue; Qt hands it to us here."""
    WM_HOTKEY = 0x0312

    def __init__(self, actions: dict[int, callable], on_system=None) -> None:
        super().__init__()
        self.actions = actions
        self.on_system = on_system   # winfix-r2:bar-install  called with system_event()'s word; never swallows the message

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_generic_MSG" or event_type == "windows_generic_MSG":
            import ctypes
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam in self.actions:
                self.actions[msg.wParam]()
                return True, 0
            if self.on_system:
                what = system_event(msg.message, int(msg.wParam))
                if what:
                    try:
                        self.on_system(what)
                    except Exception as e:  # noqa: BLE001  (an exception here must not break Qt's message loop)
                        print("nimbus bar: system event", what, "failed:", e, file=sys.stderr)
        return False, 0


def register_hotkeys(again: bool = False) -> list[str]:
    """Ctrl+Space (toggle) and Ctrl+Alt+Space (talk). Returns the ones another program already owns.
    `again`: drop our own registrations first (after sleep or a session unlock, so they are made afresh)."""
    u = user32()
    if again:
        for i in (1, 2):
            u.UnregisterHotKey(None, i)
    MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_SPACE = 0x1, 0x2, 0x4000, 0x20
    failed = []
    if not u.RegisterHotKey(None, 1, MOD_CONTROL | MOD_NOREPEAT, VK_SPACE):
        failed.append("Ctrl+Space")
    if not u.RegisterHotKey(None, 2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE):
        failed.append("Ctrl+Alt+Space")
    return failed


def exclude_from_capture(view: QQuickView) -> bool:
    """Keep the bar out of screenshots (WDA_EXCLUDEFROMCAPTURE, Windows 10 2004+): the model must not see its own bar.
    Before 2004 that flag is refused, so fall back to WDA_MONITOR (the bar shows as a black box in a capture rather
    than as a second copy of itself). Says on stderr when neither worked; returns whether one did."""
    hwnd = int(view.winId())
    u = user32()
    for flag in (0x11, 0x01):  # WDA_EXCLUDEFROMCAPTURE, WDA_MONITOR
        try:
            if u.SetWindowDisplayAffinity(hwnd, flag):
                return True
        except OSError:
            break
    print("nimbus bar: could not hide the bar from screenshots", file=sys.stderr)
    return False


# ---------------------------------------------------------------- overlay: the pointer and drawings

def _monitor_rects() -> dict:
    """Windows: device name -> physical rect (left, top, right, bottom) of every monitor."""
    import ctypes
    from ctypes import wintypes
    out: dict = {}

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", ctypes.c_wchar * 32)]
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, _hdc, _rc, _lp):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32().GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            out[mi.szDevice] = (r.left, r.top, r.right, r.bottom)
        return 1
    user32().EnumDisplayMonitors(None, None, proc(cb), 0)
    return out


class OverlayScreen(QObject):
    """One monitor's overlay window. Nimbus speaks in physical desktop pixels; Qt draws in this window's own
    device-independent pixels, so local() converts (and says whether the point is on this monitor at all)."""

    def __init__(self, screen, rect) -> None:
        super().__init__()
        self.screen = screen
        self.rect = rect  # physical (l, t, r, b)
        self._dpr = win_dpi.screen_dpr(rect, self._geo(), screen.devicePixelRatio() or 1.0)
        self.view = QQuickView()
        self.view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                           | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.view.setColor(Qt.transparent)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.setScreen(screen)
        self.view.setGeometry(screen.geometry())
        self._shown_once = False
        self._hit_cls = None
        self._hits: list = []  # pooled HitWindows (windows/overlay_hits.py): clicking a drawing dismisses it

    def _geo(self) -> tuple:
        g = self.screen.geometry()
        return g.x(), g.y(), g.width(), g.height()

    def refresh(self, rect) -> None:
        """The monitor changed (resolution, scaling, moved): take its new physical rect and scale."""
        self.rect = rect
        self._dpr = win_dpi.screen_dpr(rect, self._geo(), self.screen.devicePixelRatio() or 1.0)
        self.dprChanged.emit()

    dprChanged = Signal()
    dpr = Property(float, lambda self: self._dpr, notify=dprChanged)

    @Slot(float, float, result="QVariantMap")
    def local(self, x: float, y: float) -> dict:
        return win_dpi.to_local(x, y, self.rect, self._dpr)

    dismissed = Signal(str)  # the user clicked drawing <id> away

    @Slot("QVariantList")
    def setHits(self, rects) -> None:
        """QML says where each drawing can be clicked (window coordinates); lay one small hit window over each."""
        from overlay_hits import make_hit_window_class, plan_hits
        if self._hit_cls is None:
            self._hit_cls = make_hit_window_class()
        g = self.screen.geometry()
        plan = plan_hits(rects, g.width(), g.height())
        while len(self._hits) < len(plan):
            self._hits.append(self._hit_cls(self.dismissed.emit))
        for i, w in enumerate(self._hits):
            if i >= len(plan):
                w.did = ""
                w.hide()
                continue
            did, x, y, ww, hh = plan[i]
            w.did = did
            w.setScreen(self.screen)
            w.setGeometry(g.x() + x, g.y() + y, ww, hh)
            if not w.isVisible():
                w.show()
                if WIN and not getattr(w, "_excluded", False):
                    exclude_from_capture(w)
                    w._excluded = True
            else:
                w.update()

    @Slot(bool)
    def setActive(self, on: bool) -> None:
        if not on:
            self.setHits([])
        if on:
            try:
                if WIN:  # scaling can change while Nimbus runs: re-read this monitor before drawing on it
                    r = win_dpi.match_screen_rect(self.screen.name(), self._geo(),
                                                  self.screen.devicePixelRatio() or 1.0, _monitor_rects())
                    if r != self.rect:
                        self.refresh(r)
                self.view.setGeometry(self.screen.geometry())
            except RuntimeError:  # the QScreen was unplugged; Overlay.build() replaces this one shortly
                return
            self.view.show()
            if not self._shown_once and WIN:
                exclude_from_capture(self.view)  # the model must not mistake the pointer for part of the page
            self._shown_once = True
        else:
            self.view.hide()
            self.setHits("[]")


class Overlay:
    def __init__(self, app, bridge) -> None:
        self.app, self.bridge = app, bridge
        self.screens: list[OverlayScreen] = []
        self.build()
        # Docking, unplugging or a resolution change adds or removes screens: one overlay window per current monitor.
        app.screenAdded.connect(lambda *_: QTimer.singleShot(500, self.build))
        app.screenRemoved.connect(lambda *_: QTimer.singleShot(500, self.build))

    def build(self) -> None:
        for o in self.screens:
            o.view.hide()
            o.view.deleteLater()
            o.deleteLater()
        self.screens = []
        rects = _monitor_rects() if WIN else {}
        for sc in self.app.screens():
            g, dpr = sc.geometry(), sc.devicePixelRatio() or 1.0
            rect = win_dpi.match_screen_rect(sc.name(), (g.x(), g.y(), g.width(), g.height()), dpr, rects)
            o = OverlayScreen(sc, rect)
            ctx = o.view.rootContext()
            ctx.setContextProperty("bridge", self.bridge)
            ctx.setContextProperty("ov", o)
            o.view.setSource(QUrl.fromLocalFile(str(HERE / "overlay.qml")))
            for e in o.view.errors():
                print("overlay:", e.toString(), file=sys.stderr)
            self.screens.append(o)
        # winfix-r3:bar  The new windows start empty: hand them the drawings that were on screen (after sleep, a dock or a
        # resolution change the user is still looking at them). Each window keeps only those on its own monitor.
        for line in list(getattr(self.bridge, "draw_lines", {}).values()):
            self.bridge.client.emit(line)


POSITION = DATA / "position.json"


def place(view: QQuickView, pos) -> None:
    """Put the bar window at pos (x, y), kept on a screen; None = bottom middle of the main screen."""
    app = QGuiApplication.instance()
    if pos:
        x, y = pos
        # keep the bar row (the bottom 90 px of the window) on some screen, so it can always be grabbed again
        for sc in app.screens():
            g = sc.availableGeometry()
            if g.contains(int(x + WIN_W / 2), int(y + WIN_H - 50)):
                view.setPosition(int(x), int(y))
                return
    scr = app.primaryScreen().availableGeometry()
    view.setPosition(scr.x() + (scr.width() - WIN_W) // 2, scr.y() + scr.height() - WIN_H - MARGIN)


def load_position():
    try:
        d = json.loads(POSITION.read_text("utf-8"))
        return d["x"], d["y"]
    except (OSError, ValueError, KeyError):
        return None


def save_position(view: QQuickView) -> None:
    try:
        POSITION.parent.mkdir(parents=True, exist_ok=True)
        POSITION.write_text(json.dumps({"x": view.x(), "y": view.y()}), "utf-8")
    except OSError:
        pass


def bring_to_front(view: QQuickView) -> None:
    view.show()
    view.raise_()
    view.requestActivate()
    if WIN:
        import ctypes
        user32().SetForegroundWindow(int(view.winId()))


class _Hop(QObject):  # winfix-r2:bar-install
    """Run a function on the GUI thread from a worker thread (the queued-signal way)."""
    call = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.call.connect(self._run)

    @Slot(object)
    def _run(self, fn) -> None:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print("nimbus bar: callback failed:", e, file=sys.stderr)


def in_background(hop: _Hop, work, then) -> None:  # winfix-r2:bar-install
    """schtasks and PowerShell take seconds: run `work()` on a thread, then `then(result)` on the GUI thread."""
    def go() -> None:
        try:
            result = work()
        except Exception as e:  # noqa: BLE001
            print("nimbus bar: background job failed:", e, file=sys.stderr)
            result = None
        hop.call.emit(lambda: then(result))
    threading.Thread(target=go, daemon=True).start()


def main() -> int:
    setup_logging(crash_log=not WIN)  # winfix-r2:bar-install  winfix-r3:bar: on Windows faulthandler waits until start-up is over
    if WIN:  # one bar at a time
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        # a bar started by an update's relaunch waits for the old one to let go of the mutex
        wait = 15.0 if "--relaunched" in sys.argv else 0.0
        if not support.acquire_single_instance(lambda: k.CreateMutexW(None, False, "Local\\NimbusBar" + win_proc.instance_suffix()),
                                               ctypes.get_last_error, wait, close=k.CloseHandle):
            return 0
    if "--relaunched" in sys.argv:
        sys.argv.remove("--relaunched")
    voice_on = "--no-voice" not in sys.argv and not os.environ.get("NIMBUS_NO_VOICE")

    # Where Qt keeps its compiled QML: in our own data folder, so it works when the app folder cannot be written to.
    cache = DATA / "qmlcache"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("QML_DISK_CACHE_PATH", str(cache))
    except OSError:
        pass

    app = QApplication(sys.argv)
    app.setApplicationName("Nimbus")
    app.setQuitOnLastWindowClosed(False)

    # Icon font for the cards (their glyph names are ligatures); windows/fonts/ is filled by install.ps1 and optional.
    fonts = list((HERE / "fonts").glob("*.ttf"))
    for f in fonts:
        if QFontDatabase.addApplicationFont(str(f)) < 0:
            print("nimbus bar: could not load the font", f, "(cards show icon names as text)", file=sys.stderr)
    if not fonts:  # winfix-r2:bar-install  windows/fonts is not in git: install.ps1 downloads it (-NoFont skips that)
        print("nimbus bar: no icon font in", HERE / "fonts", "- result cards fall back to icon names as text; "
              "run windows\\install.ps1 again to fetch it", file=sys.stderr)

    view = QQuickView()
    view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
    view.setColor(Qt.transparent)
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    avatar = ROOT / "shell" / "assets" / "avatar.png"
    bridge = Bridge(view, QUrl.fromLocalFile(str(avatar)).toString(), voice_on)

    def relaunch() -> None:
        bridge.shutdown()
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([relaunch_python(), str(Path(__file__).resolve()), *sys.argv[1:], "--relaunched"], cwd=str(ROOT),
                         creationflags=flags, close_fds=True)
        app.quit()
    bridge.relaunch.connect(relaunch)
    view.rootContext().setContextProperty("bridge", bridge)

    view.resize(WIN_W, WIN_H)
    place(view, load_position())
    saver = QTimer(singleShot=True, interval=600)  # save once the drag has settled
    no_save = {"until": 0.0}   # winfix-r2:bar-install  a move the system forced (monitor unplugged) is not the user's choice
    saver.timeout.connect(lambda: None if time.monotonic() < no_save["until"] else save_position(view))
    view.xChanged.connect(lambda _v: saver.start())
    view.yChanged.connect(lambda _v: saver.start())
    qml = build_qml(DATA / "qml")
    view.setSource(QUrl.fromLocalFile(str(qml)))
    if view.status() == QQuickView.Error:
        for e in view.errors():
            print(e.toString(), file=sys.stderr)
        return 1

    keep: dict = {}  # holds the overlay for the app's lifetime

    def make_overlay() -> None:
        keep["overlay"] = Overlay(app, bridge)
    # winfix-r3:bar  Start-up order, so the orb is on screen first: the window and its QML, then (once the event loop
    # has painted it) the daemon and the speech side, then the tray menu, then one Qt Quick window per monitor for
    # overlay.qml (a pointer or drawing is never wanted in the first moments), then the crash log. Everything that
    # used to run before app.exec() competed with the first paint.
    QTimer.singleShot(250, bridge.start_children)
    QTimer.singleShot(1500, make_overlay)
    if WIN:
        QTimer.singleShot(8000, enable_crash_log)
    view.setMask(QRegion(QRect(0, WIN_H - 90, WIN_W, 60)))  # until the bar reports its real shape
    view.show()
    if WIN:
        exclude_from_capture(view)
    hop = _Hop()

    # winfix-r2:bar-install  Monitors come and go (dock, lid, RDP), the machine sleeps, the session locks, scaling
    # changes: put the bar back on a screen, and re-make what Windows may have dropped. Debounced: these arrive in bursts.
    def refit() -> None:
        saved = load_position()
        place(view, saved if saved else (view.x(), view.y()))
        no_save["until"] = time.monotonic() + 1.5   # ... and must not overwrite where the user left the bar
        if view.width() != WIN_W or view.height() != WIN_H:
            view.resize(WIN_W, WIN_H)
        bridge.refreshMask()

    pending = {"resume": False}
    refit_timer = QTimer(singleShot=True, interval=400)

    def after_event() -> None:
        refit()
        if pending["resume"]:   # sleep or a locked session: hotkeys, capture exclusion and the overlay windows afresh
            pending["resume"] = False
            if WIN:
                failed = register_hotkeys(again=True)
                if failed:
                    print("nimbus bar: hotkeys not re-registered:", ", ".join(failed), file=sys.stderr)
                exclude_from_capture(view)
            if keep.get("overlay"):
                keep["overlay"].build()
            if view.isVisible():
                view.raise_()
    refit_timer.timeout.connect(after_event)

    def on_system(what: str) -> None:
        if what in ("resume", "unlock"):
            pending["resume"] = True
        if what != "lock":
            refit_timer.start()   # restarts the 400 ms wait when several arrive together

    def watch_screen(sc) -> None:
        for sig in ("geometryChanged", "availableGeometryChanged", "logicalDotsPerInchChanged"):
            getattr(sc, sig).connect(lambda *_: refit_timer.start())
        sc.physicalDotsPerInchChanged.connect(lambda *_: refit_timer.start())
    for sc_ in app.screens():
        watch_screen(sc_)
    app.screenAdded.connect(lambda sc: (watch_screen(sc), refit_timer.start()))
    app.screenRemoved.connect(lambda *_: refit_timer.start())
    app.primaryScreenChanged.connect(lambda *_: refit_timer.start())
    view.screenChanged.connect(lambda *_: refit_timer.start())   # crossed to a monitor with other scaling

    def talk() -> None:
        if not view.isVisible():
            bring_to_front(view)
        bridge.talkPressed.emit()

    # The window stays up (collapsed it is only the orb, everything else click-through); the hotkey expands or
    # folds the bar in QML, and takes the keyboard so you can type at once.
    def hotkey_toggle() -> None:
        bring_to_front(view)
        bridge.toggled.emit()
        bridge.shown.emit()

    filt = None
    if WIN:
        failed = register_hotkeys()
        filt = HotkeyFilter({1: hotkey_toggle, 2: talk}, on_system)
        app.installNativeEventFilter(filt)
        try:  # WM_WTSSESSION_CHANGE: lock / unlock / reconnect of this session
            import ctypes
            wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
            wts.WTSRegisterSessionNotification.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
            wts.WTSRegisterSessionNotification.restype = ctypes.c_int
            if not wts.WTSRegisterSessionNotification(int(view.winId()), 0):  # NOTIFY_FOR_THIS_SESSION
                print("nimbus bar: could not watch session lock/unlock", file=sys.stderr)
        except OSError as e:
            print("nimbus bar: session notifications unavailable:", e, file=sys.stderr)
        if failed:
            QTimer.singleShot(1500, lambda: bridge.client.emit(json.dumps(
                {"ev": "status", "data": "Hotkey taken by another program: " + ", ".join(failed) + " (use the tray icon)"})))

    def setup_tray() -> None:  # winfix-r3:bar  built a moment after the orb is up (the menu and its autostart probe)
        ico = HERE / "nimbus.ico"
        tray = QSystemTrayIcon(QIcon(str(ico if ico.exists() else avatar)), app)
        menu = QMenu()
        act_show = QAction("Open / fold the bar", menu)
        act_show.triggered.connect(hotkey_toggle)
        act_talk = QAction("Talk (Ctrl+Alt+Space)", menu)
        act_talk.triggered.connect(talk)
        act_settings = QAction("Settings", menu)

        def open_settings() -> None:
            bring_to_front(view)
            bridge.settingsRequested.emit()
            bridge.shown.emit()
        act_settings.triggered.connect(open_settings)
        act_debug = QAction("Save a debug report", menu)
        act_debug.triggered.connect(lambda: (bring_to_front(view), bridge.send(json.dumps({"cmd": "debug"}))))
        act_auto = QAction("Start with Windows", menu)
        act_auto.setCheckable(True)

        def run_ps(script: str) -> bool:
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                   capture_output=True, timeout=30, creationflags=0x08000000 if WIN else 0)
                return r.returncode == 0
            except (OSError, subprocess.SubprocessError):
                return False

        def toggle_autostart(on: bool) -> None:
            # schtasks and PowerShell can take many seconds (and a hung one up to their timeouts): off the GUI thread
            act_auto.setEnabled(False)
            bar_py, extra, py = Path(__file__).resolve(), sys.argv[1:], find_python()

            def done(now) -> None:
                act_auto.setEnabled(True)
                if now is None:
                    now = autostart_cache["on"]
                autostart_cache["on"] = bool(now)
                act_auto.setChecked(bool(now))
                if bool(now) != on:
                    bridge.client.emit(json.dumps({"ev": "status", "data": "Could not change Start with Windows"}))
            in_background(hop, lambda: set_autostart(on, bar_py, extra, py, run_ps), done)
        act_auto.triggered.connect(toggle_autostart)

        autostart_cache = {"on": False}

        def refresh_autostart() -> None:
            act_auto.setChecked(autostart_cache["on"])   # last known answer at once; the real one follows
            in_background(hop, autostart_enabled, lambda v: (autostart_cache.__setitem__("on", bool(v)), act_auto.setChecked(bool(v)))
                          if v is not None and act_auto.isEnabled() else None)
        act_quit = QAction("Quit Nimbus", menu)
        act_quit.triggered.connect(app.quit)
        for a_ in (act_show, act_talk, act_settings, act_debug):
            menu.addAction(a_)
        if WIN:
            menu.aboutToShow.connect(refresh_autostart)
            refresh_autostart()   # warm the cache before the menu is first opened
            menu.addAction(act_auto)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda r: hotkey_toggle() if r == QSystemTrayIcon.Trigger else None)
        tray.setToolTip("Nimbus")
        tray.show()
        keep["tray"], keep["menu"] = tray, menu   # the tray does not own its menu: both must outlive this function

    QTimer.singleShot(600, setup_tray)

    app.aboutToQuit.connect(bridge.shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
