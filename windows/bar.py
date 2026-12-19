"""Nimbus bar for Windows: a frameless Qt Quick window that hosts nimbusd.py and voice/listen.py.

Run it with the venv's pythonw (windows\\install.ps1 sets that up as a Start-up shortcut):
    pythonw windows\\bar.py [--no-voice] [--first-run] [--setup] [--settings [SECTION]]
Ctrl+Space shows or hides the bar, Ctrl+Alt+Space taps to talk; the other keys (stop, repeat, "what is this?", quick
note) and all of them can be changed on the bar's Hotkeys page (hotkeys.py). The tray icon has "Set up Nimbus", "Settings" and Quit.
--first-run (what install.ps1 passes) opens the setup wizard once; windows\\install.ps1 also leaves first-run.json
in %LOCALAPPDATA%\\nimbus, which this file reads. --setup always reopens the wizard.
Written for Windows 10/11 and not yet run on a real Windows machine; the Qt side also runs on Linux for testing.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, Property, QObject, QRect, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QFontDatabase, QGuiApplication, QIcon, QImage, QRegion
from PySide6.QtQuick import QQuickView
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

WIN = sys.platform == "win32"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import win_bar_support as support  # noqa: E402  (Qt-free helpers: autostart, single instance, drawing bookkeeping)
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import profiles  # noqa: E402
import win_dpi  # noqa: E402  (pure DPI/monitor arithmetic shared with desktop.py)

if WIN:
    # Per-monitor v2 is Qt 6's default; stating it keeps the overlay maths right even if that default moves.
    os.environ.setdefault("QT_QPA_PLATFORM", "windows:dpiawareness=2")
    os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "1")
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "nimbus"
WIN_W, WIN_H, MARGIN = 760, 700, 24  # the window never resizes; the mask makes everything outside the bar click-through
FIRST_RUN = DATA / "first-run.json"      # written by install.ps1 (and read here); see read_first_run()
INSTALL_LOG = DATA / "install.log"
HOTKEYS_FILE = DATA / "hotkeys.json"     # shortcuts the user changed in the wizard: {"toggle": "Ctrl+Space", "talk": ...}
DEFAULT_HOTKEYS = {"toggle": "Ctrl+Space", "talk": "Ctrl+Alt+Space"}
# What first-run.json holds and the type each field must have; anything else is dropped, a wrong type is ignored.
FIRST_RUN_FIELDS = {"fromInstaller": bool, "os": str, "claudeNew": bool, "voice": bool, "elevated": bool,
                    "logPath": str, "installedAt": str, "consumedAt": str}


# ---------------------------------------------------------------- command line and first run

def parse_args(argv: list[str]) -> argparse.Namespace:
    """The bar's own flags; anything else (Qt's) is left alone. --settings may name a section."""
    ap = argparse.ArgumentParser(prog="bar.py", add_help=False)
    ap.add_argument("--no-voice", action="store_true")
    ap.add_argument("--first-run", action="store_true")
    ap.add_argument("--setup", action="store_true")
    ap.add_argument("--relaunched", action="store_true")   # an update started this bar: wait for the old one to let go
    ap.add_argument("--settings", nargs="?", const="setup", default=None)
    ns, rest = ap.parse_known_args(argv)
    ns.rest = rest
    ns.voice = not ns.no_voice and not os.environ.get("NIMBUS_NO_VOICE")
    return ns


def read_first_run(path: Path | None = None) -> dict | None:
    """first-run.json as a dict holding only the known fields with the right types, or None when there is none or it
    is not a JSON object. `consumed` says the wizard was already opened for it."""
    try:
        raw = json.loads((path or FIRST_RUN).read_text(encoding="utf-8-sig"))  # PowerShell's Set-Content may add a BOM
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    out = {k: v for k, v in raw.items() if k in FIRST_RUN_FIELDS and isinstance(v, FIRST_RUN_FIELDS[k])}
    out.setdefault("os", "windows")
    out["consumed"] = bool(out.get("consumedAt"))
    return out


def consume_first_run(path: Path | None = None, now: str | None = None) -> None:
    """Remember that the wizard was opened for this file, so a plain restart does not open it again."""
    path = path or FIRST_RUN
    try:
        d = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(d, dict) and not d.get("consumedAt"):
            d["consumedAt"] = now or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            path.write_text(json.dumps(d, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass


def wizard_wanted(args: argparse.Namespace, first_run: dict | None) -> bool:
    """Open the wizard at start: when asked (--first-run, --setup), or the installer left a file not used yet."""
    return bool(args.first_run or args.setup or (first_run and not first_run.get("consumed")))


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


_user32_module = user32   # register_hotkeys() has a parameter of the same name
# Hero orb: the big orb is centred in the window, ORB_CY_FROM_BOTTOM in from the bottom edge (bar.qml's orbInset keeps
# the same number, and pushes the orb up for the largest sizes so the caption still fits under it).
ORB_CY_FROM_BOTTOM = 84
HERO_ORB_PX = 112
HERO_HIT = 0.92  # the clickable disc is 92 % of the orb diameter: the bloom around it is not clickable


def find_python() -> str:
    """The venv python.exe the installer made; else the interpreter we run in (pythonw has no console streams)."""
    for v in (os.environ.get("NIMBUS_VENV", ""), str(DATA / "venv")):
        p = Path(v) / "Scripts" / "python.exe" if WIN else Path(v) / "bin" / "python"
        if v and p.exists():
            return str(p)
    exe = Path(sys.executable)
    if WIN and exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


class Child:
    """A child process whose stdout lines go to `on_line` (any thread) and which is restarted when it dies."""

    def __init__(self, name: str, argv: list[str], on_line, on_exit=None, retries: int | None = None,
                 quit_msg: str = "quit") -> None:
        self.name, self.argv, self.on_line, self.on_exit, self.quit_msg = name, argv, on_line, on_exit, quit_msg
        self.retries = retries  # None: restart forever
        self.proc: subprocess.Popen | None = None
        self.lock = threading.Lock()
        self.stopping = False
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

    def stop(self) -> None:
        self.stopping = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.stdin.write((self.quit_msg + "\n").encode())
                p.stdin.flush()
            except OSError:
                pass
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()


def mask_region(rects) -> QRegion:
    """The click mask for a list of [x, y, w, h] or [x, y, w, h, shape] rectangles (window coordinates).

    shape "e" (or 1 / true) makes that entry an ellipse inscribed in the rectangle: the hero orb is round, and the
    bloom and corners around it must stay click-through. Anything malformed or empty is skipped, never raised.
    """
    region = QRegion()
    for r in rects if isinstance(rects, (list, tuple)) else []:
        try:
            x, y, w, h = (int(round(float(v))) for v in r[:4])
        except (TypeError, ValueError, IndexError):
            continue
        if w <= 0 or h <= 0:
            continue
        round_ = len(r) > 4 and r[4] in ("e", 1, True)
        region = region.united(QRegion(QRect(x, y, w, h), QRegion.Ellipse) if round_ else QRegion(QRect(x, y, w, h)))
    return region


def fill_to_image(sw: float, sh: float, iw: float, ih: float, rx: float, ry: float, rw: float, rh: float):
    """A screen rectangle -> the same rectangle in wallpaper-image pixels, for a wallpaper shown as "Fill" (scaled to
    cover the screen, centred, the overflow cropped): Windows' default. Returns (x, y, w, h), clipped to the image."""
    if min(sw, sh, iw, ih) <= 0:
        return None
    k = max(sw / iw, sh / ih)
    ox, oy = (sw - iw * k) / 2, (sh - ih * k) / 2
    x0, y0 = max(0.0, (rx - ox) / k), max(0.0, (ry - oy) / k)
    x1, y1 = min(float(iw), (rx + rw - ox) / k), min(float(ih), (ry + rh - oy) / k)
    if x1 - x0 < 1 or y1 - y0 < 1:
        return None
    return x0, y0, x1 - x0, y1 - y0


def mean_luma(img) -> float:
    """Mean Rec.709 luminance 0..1 of a QImage (sampled on a 16 x 16 grid); -1 for a null image."""
    if img is None or img.isNull():
        return -1.0
    small = img.scaled(16, 16, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB32)
    tot = 0.0
    for y in range(16):
        for x in range(16):
            c = small.pixelColor(x, y)
            tot += 0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF()
    return tot / 256.0


def orb_rect(d: float = HERO_ORB_PX) -> list:
    """The default hero orb hit ellipse, as a mask entry: used until bar.qml reports the real shape."""
    hit = d * HERO_HIT
    return [WIN_W / 2 - hit / 2, WIN_H - ORB_CY_FROM_BOTTOM - hit / 2, hit, hit, "e"]


class WindowMover(QObject):
    """Moves the (fixed size) bar window so it follows the cursor while the left button is held: the orb is live under
    the pointer, not a ghost. Not startSystemMove: Windows keeps a dragged window's top on screen, and the bar sits at
    the bottom of a tall see-through window, so the orb stopped halfway up. Polled on a precise 4 ms timer (faster than
    a 240 Hz monitor) and the window is only touched when the cursor really moved. `cursor` and `button_down` are
    injectable so the follow logic is testable without a real mouse."""
    finished = Signal(int, int)   # where the window was dropped (after the keep-on-screen pull-back)

    def __init__(self, view, cursor=None, button_down=None, interval: int = 4, parent=None):
        super().__init__(parent)
        self.view = view
        self._cursor = cursor or self._qt_cursor
        self._down = button_down or self._left_down
        self.active = False
        self._start = (0, 0)
        self._origin = (0, 0)
        self._last = None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(interval)
        self.timer.timeout.connect(self.step)

    @staticmethod
    def _qt_cursor():
        from PySide6.QtGui import QCursor
        p = QCursor.pos()
        return p.x(), p.y()

    @staticmethod
    def _left_down() -> bool:
        if WIN:
            import ctypes
            return bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
        return bool(QGuiApplication.mouseButtons() & Qt.LeftButton)

    def begin(self) -> bool:
        if self.active:
            return False
        self._start = self._cursor()
        self._origin = (self.view.x(), self.view.y())
        self._last = self._origin
        self.active = True
        self.timer.start()
        return True

    def step(self) -> None:
        if not self.active:
            return
        cx, cy = self._cursor()
        pos = (self._origin[0] + cx - self._start[0], self._origin[1] + cy - self._start[1])
        if pos != self._last:
            self._last = pos
            self.view.setPosition(*pos)
        if not self._down():       # left button released (also catches a press that ended before the first tick)
            self.end()

    def end(self) -> None:
        if not self.active:
            return
        self.active = False
        self.timer.stop()
        place(self.view, (self.view.x(), self.view.y()))   # pulled back if the bar was dropped off every screen
        save_position(self.view)
        self.finished.emit(self.view.x(), self.view.y())


class Bridge(QObject):
    """What bar.qml sees as `bridge`."""
    client = Signal(str)       # a JSON line from nimbusd.py
    voice = Signal(str)        # a JSON line from voice/listen.py
    toggled = Signal()         # Ctrl+Space
    talkPressed = Signal()     # Ctrl+Alt+Space
    pttPressed = Signal()      # push-to-talk hotkey went down (keyboard hook)
    pttReleased = Signal()     # ... and came up
    dictatePressed = Signal()  # Ctrl+Alt+D: dictation mode on or off
    promptHotkey = Signal(str)  # a saved prompt's own hotkey ("prompt_hotkeys" in config.json)
    shown = Signal()           # the window was just shown
    relaunch = Signal()        # an update landed: start a fresh bar and quit this one
    openWizard = Signal(str)   # the tray item "Set up Nimbus": show the setup wizard (at this step id, "" = where it was)
    openSettings = Signal(str) # show the Settings window at this section id
    hotkeyAction = Signal(str)  # a hotkey other than open / talk fired: stop, repeat, askscreen, note
    hotkeysChanged = Signal()  # the Hotkeys page saved new keys: register them again
    feedbackChanged = Signal() # the Feedback setting (quiet | normal | detailed): the overlays follow the bar
    moveFinished = Signal()    # a drag of the window ended (the orb was dropped; position saved)
    movingChanged = Signal()

    def __init__(self, view: QQuickView | None, avatar: str, voice_on: bool, args: argparse.Namespace | None = None) -> None:
        super().__init__()
        self.view, self._avatar = view, avatar  # view may be set a little later: the children start before the window
        self.args = args or parse_args([])
        self.first_run = read_first_run()
        self.hotkeys = load_hotkeys()
        self.hotkey_failures: list[dict] = []   # kept for the whole session, so the wizard can show them whenever it opens
        self.user32 = None
        self.draws = support.DrawTracker()
        self._feedback = "normal"
        self.last_run = ""     # id of the run in progress (from nimbusd's events; "" when none), so a crash can name it
        self.mover = None          # WindowMover, made on the first drag
        self.settings_path = DATA / "settings.json"
        # Lines that arrive before the QML has connected to the signals are held, then replayed in order (flush()).
        self._hold: list[tuple[str, str]] | None = []
        self._hold_lock = threading.Lock()
        self.nimbusd = Child("nimbusd", [find_python(), str(ROOT / "nimbusd_boot.py")], self._client_line, self._client_died,
                             quit_msg='{"cmd":"quit"}')
        # When the speech process stops, bar.qml is told (like the Linux bar's onExited), so it can say that it is
        # restarting, or that it keeps stopping, instead of going quiet.
        self.voice_proc = Child("voice", [find_python(), str(ROOT / "voice" / "listen.py")], self._voice_line,
                                lambda: (self._voice_died(), self._deliver("voice", json.dumps({"ev": "exited"}))), retries=3) if voice_on else None

    # lines arrive on reader threads; emitting a Signal from there is queued to the GUI thread by Qt
    def _client_line(self, line: str) -> None:
        if '"ev": "updated"' in line or '"ev":"updated"' in line:
            self.updated = True
        if '"run"' in line or '"exit"' in line:  # every event of a run carries its id (feedback design, section 2)
            try:
                o = json.loads(line)
                d = o.get("data") or {}
                if o.get("ev") == "exit":
                    self.last_run = ""
                elif isinstance(d.get("run"), str) and d["run"]:
                    self.last_run = d["run"]
            except (ValueError, AttributeError):
                pass
        if '"ev": "hotkeys"' in line:
            self.hotkeysChanged.emit()
        self.draws.on_line(line)
        self._deliver("client", line)

    def _voice_line(self, line: str) -> None:
        self._deliver("voice", line)

    def _deliver(self, kind: str, line: str) -> None:
        with self._hold_lock:
            if self._hold is not None:
                self._hold.append((kind, line))
                return
        (self.client if kind == "client" else self.voice).emit(line)

    def flush(self) -> None:
        """The QML is loaded and listening: replay what the children said while it was loading."""
        with self._hold_lock:
            held, self._hold = self._hold or [], None
            for kind, line in held:
                (self.client if kind == "client" else self.voice).emit(line)

    @Slot(str)
    def _on_client_line(self, line: str) -> None:
        """GUI thread (a bound QObject slot is queued there): a mode that frees a hotkey (Gaming frees Ctrl+Space).
        RegisterHotKey belongs to the thread that calls it, so this must not run on the reader thread."""
        if not WIN:
            return
        off = profiles.hotkeys_off_from_line(line)
        if off is not None:
            _profile_off[:] = off
            if _reapply_hotkeys:
                _reapply_hotkeys[0]()

    def _crash_raw(self) -> str:
        """The last line of nimbusd's error log: goes to the `raw` field (log only, never on screen)."""
        try:
            lines = [x for x in self.nimbusd.errlog.read_text("utf-8", "replace").splitlines() if x.strip()]
            return lines[-1][:300] if lines else ""
        except (OSError, AttributeError):
            return ""

    def _voice_died(self) -> None:
        # Like the Linux bar: the speech side is gone until it restarts, so nothing is listening any more.
        self.voice.emit(json.dumps({"ready": False, "listening": False, "speaking": False}))

    def _client_died(self) -> None:
        if getattr(self, "updated", False):  # the daemon exited to load an update: the bar's own files changed too
            self.relaunch.emit()
            return
        # Same as the Linux bar: the run that was going is over, and the daemon comes back on its own. The reason is
        # said in plain words with a way forward (never the exception text; that goes to `raw` and the error log).
        run, now = self.last_run, int(time.time() * 1000)
        self._deliver("client", json.dumps({"ev": "conn", "data": {
            "state": "restarted", "since": now, "detail": "Nimbus", "fix": None}}))
        if run:  # a run was going: say so in plain words, with a way forward
            self._deliver("client", json.dumps({"ev": "fail", "data": {
                "run": run, "step": "", "source": "app", "partial": [], "raw": self._crash_raw(),
                "reason": "Nimbus's agent stopped unexpectedly and is starting again.",
                "fix": {"id": "retry", "label": "Try again"}}}))
            self._deliver("client", json.dumps({"ev": "exit", "data": {
                "run": run, "ok": False, "outcome": "failed", "verified": False,
                "error": "The agent stopped; restarting it", "stop_reason": ""}}))
        self.last_run = ""

    avatarUrl = Property(str, lambda self: self._avatar, constant=True)

    @Slot(str)
    def send(self, line: str) -> None:
        # Shortcuts belong to this process (RegisterHotKey is per thread), so the wizard's hotkey commands end here.
        if '"hotkey_probe"' in line or '"hotkeys_set"' in line:
            try:
                msg = json.loads(line)
            except ValueError:
                msg = {}
            if msg.get("cmd") in ("hotkey_probe", "hotkeys_set") and self.handle_hotkey_cmd(msg):
                return
        """Every command from bar.qml goes to nimbusd as it is (run, esc, stop, confirm, card, fix, undo, pause,
        resume, takeover, feedback ...). `feedback` is also remembered here so the overlay windows follow it."""
        if '"feedback"' in line:
            try:
                o = json.loads(line)
                if o.get("cmd") == "feedback" and o.get("level") in ("quiet", "normal", "detailed"):
                    self.setFeedback(o["level"])
            except ValueError:
                pass
        self.nimbusd.write(line)

    def handle_hotkey_cmd(self, msg: dict) -> bool:
        """hotkey_probe {combo} -> hotkey_result; hotkeys_set {id|action: toggle|talk, combo} rebinds, then is also
        passed to the daemon (returns False) so it stores the choice. True = answered here, do not forward."""
        if self.user32 is None:
            return False
        combo = str(msg.get("combo") or "")
        if msg["cmd"] == "hotkey_probe":
            if combo in self.hotkeys.values():
                res = hotkey_result(combo, True)
            else:
                ok = probe_combo(self.user32, combo)
                alt = None
                if not ok:
                    alt = next((a for names in ALTERNATIVES.values() for a in names if a != combo and probe_combo(self.user32, a)), None)
                res = hotkey_result(combo, ok, alternative=alt)
            self.client.emit(json.dumps({"ev": "hotkey_result", "data": res}))
            return True
        name = str(msg.get("action") or msg.get("id") or "")
        if name in DEFAULT_HOTKEYS:
            res = _hk_rebind[0](name, combo) if _hk_rebind else rebind_hotkey(self.user32, name, combo, self.hotkeys)
            self.hotkey_failures = [f for f in self.hotkey_failures if f.get("action") != name]
            if not res["ok"]:
                self.hotkey_failures.append({**res, "action": name})
            self.client.emit(json.dumps({"ev": "hotkey_result", "data": {**res, "action": name}}))
        return False

    @Slot(result=str)
    def startMode(self) -> str:
        """'force' (--setup), 'auto' (--first-run, or first-run.json not used yet: open unless setup is already done),
        'no'."""
        if self.args.setup:
            return "force"
        return "auto" if wizard_wanted(self.args, self.first_run) else "no"

    @Slot(result=str)
    def firstRunInfo(self) -> str:
        return json.dumps(self.first_run or {})

    @Slot()
    def consumeFirstRun(self) -> None:
        consume_first_run()

    @Slot(result=str)
    def logPath(self) -> str:
        return str((self.first_run or {}).get("logPath") or INSTALL_LOG)

    @Slot()
    def openLog(self) -> None:
        """Settings > Setup links here: the installer's log, in the user's own text editor."""
        from PySide6.QtGui import QDesktopServices
        p = Path(self.logPath())
        if p.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    @Slot(result=str)
    def hotkeyState(self) -> str:
        """What is bound and which defaults another program took: the wizard asks again whenever it opens."""
        return json.dumps({"hotkeys": self.hotkeys, "failed": self.hotkey_failures})

    @Slot(result=str)
    def extraSections(self) -> str:
        return json.dumps(settings_sections(ROOT / "shell" / "ui"))

    @Slot()
    def raiseWindow(self) -> None:
        bring_to_front(self.view)

    # What the Settings pages (Setup, Discover) read: the latest `onboarding` object, as JSON, with a change signal.
    onboardingChanged = Signal()

    def _get_ob(self) -> str:
        return getattr(self, "_ob", "{}")

    onboardingState = Property(str, _get_ob, notify=onboardingChanged)

    @Slot(str)
    def publishOnboarding(self, text: str) -> None:
        self._ob = text
        self.onboardingChanged.emit()

    @Slot(str, str)
    def sendCommand(self, cmd: str, payload_json: str) -> None:
        """A page's command to the daemon: the payload (a JSON object) plus the command name, as one line."""
        try:
            payload = json.loads(payload_json or "{}")
        except ValueError:
            payload = {}
        if isinstance(payload, dict):
            self.send(json.dumps({**payload, "cmd": cmd}))

    @Slot(str)
    def runFixCommand(self, cmd: str) -> None:
        """The one fix button of a Setup row (see fix_command)."""
        verb, _, arg = cmd.partition(":")
        if verb == "open_url" and arg.startswith(("https://", "http://")):
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(arg))
        elif verb == "wizard" and arg:
            self.showWizard(arg)
        else:
            msg = fix_command(cmd)
            if msg:
                self.send(json.dumps(msg))

    @Slot(str)
    def showWizard(self, step: str) -> None:
        """A Settings page's "Fix" / "Run full setup again": reopen the wizard (at a step id, "" = where it was)."""
        self.openWizard.emit(step)

    @Slot(str)
    def setFeedback(self, level: str) -> None:
        if level in ("quiet", "normal", "detailed") and level != self._feedback:
            self._feedback = level
            self.feedbackChanged.emit()

    feedback = Property(str, lambda self: self._feedback, notify=feedbackChanged)

    @Slot(str)
    def voiceSend(self, line: str) -> None:
        if self.voice_proc:
            self.voice_proc.write(line)

    @Slot(result=str)
    def themeInfo(self) -> str:
        """Windows look for the shared Theme: accent colour, text scale, transparency, high contrast (JSON)."""
        return json.dumps(windows_theme())

    @Slot(result=str)
    def loadSettings(self) -> str:
        try:
            return self.settings_path.read_text(encoding="utf-8")
        except OSError:
            return "{}"

    @Slot(float, float, float, result=float)
    def orbLuma(self, cx: float, cy: float, d: float) -> float:
        """Luminance 0..1 of the desktop wallpaper behind the orb (centre cx, cy in window pixels, orb diameter d), or
        -1 when it cannot be known (not Windows, a slideshow mid-change, a wallpaper that is not a file). The QML turns
        it into how dark the faint vignette is: a bright wallpaper needs more."""
        try:
            return self._orb_luma(cx, cy, d)
        except Exception:  # noqa: BLE001  (a probe must never hurt the bar)
            return -1.0

    def _wallpaper(self):
        """The wallpaper as a QImage (cached by path and mtime), a flat colour image, or None."""
        import ctypes
        from PySide6.QtGui import QColor
        buf = ctypes.create_unicode_buffer(520)
        ctypes.windll.user32.SystemParametersInfoW(0x73, 520, buf, 0)   # SPI_GETDESKWALLPAPER
        path = buf.value
        if path and os.path.exists(path):
            key = (path, os.path.getmtime(path))
            if getattr(self, "_wp_key", None) != key:
                img = QImage(path)
                if not img.isNull() and img.width() > 640:   # keep it small: only its mean colour under the orb matters
                    img = img.scaledToWidth(640, Qt.SmoothTransformation)
                self._wp_key, self._wp_img = key, img
            return self._wp_img
        import winreg  # a solid colour desktop: HKCU\Control Panel\Colors, "Background" = "r g b"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Colors") as k:
            r, g, b = (int(v) for v in winreg.QueryValueEx(k, "Background")[0].split()[:3])
        img = QImage(4, 4, QImage.Format_RGB32)
        img.fill(QColor(r, g, b))
        return img

    def _orb_luma(self, cx: float, cy: float, d: float) -> float:
        if not WIN:
            return -1.0
        v = self.view
        sc = v.screen()
        g = sc.geometry()
        img = self._wallpaper()
        if img is None or img.isNull():
            return -1.0
        r = d * 1.75 / 2   # the canvas the bloom is drawn on
        gx, gy = v.x() + cx - r - g.x(), v.y() + cy - r - g.y()
        box = fill_to_image(g.width(), g.height(), img.width(), img.height(), gx, gy, 2 * r, 2 * r)
        if box is None:
            return -1.0
        x, y, w, h = (int(round(t)) for t in box)
        return mean_luma(img.copy(x, y, max(1, w), max(1, h)))

    @Slot()
    def startMove(self) -> None:
        """Follow the cursor until the left button is let go (see WindowMover); saves the spot when dropped."""
        if self.mover is None:
            self.mover = WindowMover(self.view, parent=self)
            self.mover.finished.connect(self._moved)
        if self.mover.begin():
            self.movingChanged.emit()

    def _moved(self, _x: int, _y: int) -> None:
        self.movingChanged.emit()
        self.moveFinished.emit()

    @Property(bool, notify=movingChanged)
    def moving(self) -> bool:
        return bool(self.mover and self.mover.active)

    @Slot(str, bool)
    def drawingGone(self, did: str, clicked: bool) -> None:
        """The overlay removed a drawing. A click on the last one tells the daemon, like the Linux bar does."""
        if self.draws.gone(did, clicked):
            self.nimbusd.write(json.dumps({"cmd": "draw_cleared"}))

    @Slot()
    def resetPosition(self) -> None:
        place(self.view, None)
        save_position(self.view)

    @Slot(str)
    def placeBar(self, position: str) -> None:
        """Move the bar to a named spot (bottom, bottom-left, bottom-right) on the screen it is on."""
        sys.path.insert(0, str(ROOT))
        import themes
        app = QGuiApplication.instance()
        scr = self.view.screen() or app.primaryScreen()
        g = scr.availableGeometry()
        pos = themes.window_origin(position, (g.x(), g.y(), g.width(), g.height()), WIN_W, WIN_H, MARGIN)
        if pos:
            place(self.view, pos)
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
        self.view.setMask(mask_region(rects))

    @Slot()
    def quit(self) -> None:
        QApplication.quit()

    def shutdown(self) -> None:
        for c in (self.nimbusd, self.voice_proc):
            if c:
                c.stop()


# ---------------------------------------------------------------- Windows look

def windows_theme() -> dict:
    """Read the user's Windows 11 look; every key is optional and the QML keeps its default when it is missing."""
    out: dict = {}
    if not WIN:
        return out
    try:
        import winreg
        def reg(path: str, name: str):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as k:
                    return winreg.QueryValueEx(k, name)[0]
            except OSError:
                return None
        acc = reg(r"Software\Microsoft\Windows\DWM", "AccentColor")  # 0xAABBGGRR
        if isinstance(acc, int):
            out["accent"] = "#%02x%02x%02x" % (acc & 0xFF, (acc >> 8) & 0xFF, (acc >> 16) & 0xFF)
        pers = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        trans = reg(pers, "EnableTransparency")
        if trans is not None:
            out["reduceTransparency"] = not bool(trans)
        scale = reg(r"Software\Microsoft\Accessibility", "TextScaleFactor")  # percent
        if isinstance(scale, int) and 100 <= scale <= 225:
            out["textScale"] = scale / 100.0
    except Exception:
        pass
    try:
        import ctypes
        class HC(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwFlags", ctypes.c_uint), ("lpszDefaultScheme", ctypes.c_wchar_p)]
        hc = HC(ctypes.sizeof(HC), 0, None)
        if ctypes.windll.user32.SystemParametersInfoW(0x42, hc.cbSize, ctypes.byref(hc), 0):  # SPI_GETHIGHCONTRAST
            out["highContrast"] = bool(hc.dwFlags & 1)  # HCF_HIGHCONTRASTON
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- ResultCard

QML_SHARED = ("CommandBar.qml", "AssistantPanel.qml", "NimbusButton.qml", "SignalWave.qml",
              "PermissionPrompt.qml", "ResultCard.qml", "JobCard.qml", "TaskTray.qml", "DiagnoseCard.qml",
              "ReviewPill.qml", "ReviewBadge.qml", "MicCard.qml", "OfflineBadge.qml", "ApiPage.qml", "UsageCard.qml",
              "StickyBoard.qml", "ShotAnnotator.qml", "WidgetView.qml", "WidgetNode.qml", "WidgetCard.qml",
              "WidgetGallery.qml", "ProfileChip.qml", "QuickPalette.qml", "PaletteModel.qml", "AppearancePage.qml",
              "HeroOrb.qml", "CardStack.qml")   # the last two: the hero orb and its card stack
QML_FILES = QML_SHARED + ("HeroLogic.js",)  # the orb's copy list (the tests and docs use this name); the script is shared_components()' too

def shared_components() -> list[Path]:
    """Every shell/*.qml (and the *.js helpers they import) the Windows bar can load: all of them except the Quickshell hosts (shell.qml, Island.qml and
    anything else that imports Quickshell). One design, two hosts: new shared cards (FeedbackState, StatusLine,
    TaskTray, FailureCard, ChangeReceipt, PermissionPrompt, RunControls, BackgroundList, ConnectionNotice ...)
    arrive here without a list to keep in step."""
    out = []
    for f in sorted(p for pat in ("*.qml", "*.js") for p in (ROOT / "shell").glob(pat)):
        if f.name in ("shell.qml", "Island.qml"):
            continue
        if "import Quickshell" in f.read_text(encoding="utf-8", errors="replace"):
            continue
        out.append(f)
    return out
# The Settings window on Windows hosts the two onboarding pages (Setup, Discover). Those pages are plain data-in
# components (ob / items in, signals out) and SettingsWindow gives a page no data, so each is wrapped in a small
# generated component that reads the daemon state through `bridge` and sends the page's signals back through it.
# The wrappers are written next to the pages by build_qml(); a page whose file is missing is left out.
SETTINGS_EXTRA = [("setup", "Setup", "task_alt", "SetupPage.qml", "WinSetupPage.qml"),
                  ("discover", "Discover", "explore", "DiscoverPage.qml", "WinDiscoverPage.qml")]

WRAPPERS = {
    "WinSetupPage.qml": """import QtQuick
import "OnboardingWizard"

// Generated by windows/bar.py: Settings > Setup with the daemon's state wired in, and a link to the install log.
Item {
    id: root
    property string sectionId: ""
    property string query: ""
    property bool embedded: false
    function focusSetting(key) { page.focusSetting(key) }
    readonly property var st: { try { return JSON.parse(bridge.onboardingState) } catch (e) { return ({}) } }
    implicitWidth: 640
    implicitHeight: page.implicitHeight + logLink.height + Look.stack
    SetupPage {
        id: page
        width: parent.width
        sectionId: root.sectionId
        query: root.query
        embedded: root.embedded
        ob: root.st.ob || ({})
        osName: "windows"
        providerName: root.st.provider || ""
        localOnly: root.st.localOnly === true
        onSetupFix: id => bridge.sendCommand("setup_fix", JSON.stringify({ id: id }))
        onOpenWizard: (step, mode) => bridge.showWizard(mode === "full" ? "all" : step)
        onRunFullSetup: bridge.showWizard("all")
        onCommand: cmd => bridge.runFixCommand(cmd)
    }
    // The installer's log, for when setup failed or something looks half done. Opens in the user's text editor.
    Text {
        id: logLink
        anchors.top: page.bottom
        anchors.topMargin: Look.stack
        anchors.left: parent.left
        anchors.leftMargin: 2
        text: qsTr("Open the install log")
        font.family: Look.sans; font.pixelSize: Look.sizeDetail; color: Look.cyan
        font.underline: logArea.containsMouse
        Accessible.role: Accessible.Link
        Accessible.name: text
        Accessible.onPressAction: bridge.openLog()
        MouseArea { id: logArea; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: bridge.openLog() }
    }
}
""",
    "WinDiscoverPage.qml": """import QtQuick

// Generated by windows/bar.py: Settings > Discover with the daemon's `tips` list wired in.
DiscoverPage {
    id: page
    readonly property var st: { try { return JSON.parse(bridge.onboardingState) } catch (e) { return ({}) } }
    items: st.tips && st.tips.items ? st.tips.items : []
    loading: st.tips === undefined || st.tips === null
    Component.onCompleted: bridge.sendCommand("tips_list", "{}")
    onReload: bridge.sendCommand("tips_list", "{}")
    onSetOff: (id, off) => bridge.sendCommand("tips_off", JSON.stringify({ id: id, off: off }))
    onTryIt: item => {
        const a = item.action || ({})
        if (a.cmd) bridge.sendCommand(a.cmd, JSON.stringify(a.payload || ({})))
        bridge.sendCommand("tips_dismiss", JSON.stringify({ id: item.id, accepted: true }))
    }
}
""",
}


def settings_sections(ui_dir: Path) -> list[dict]:
    return [{"id": i, "label": label, "icon": icon, "source": wrapper}
            for i, label, icon, page, wrapper in SETTINGS_EXTRA if (ui_dir / page).is_file()]


def fix_command(cmd: str) -> dict | None:
    """What a Setup row's fix button (Copy.qml fixCommand: "verb" or "verb:argument") means as a daemon command.
    None = nothing to send (a link is opened by the caller, or the verb is the wizard's own)."""
    verb, _, arg = str(cmd).partition(":")
    if verb in ("setup_fix", "perm_open_settings", "rescan") and arg:
        return {"cmd": verb, **({"ids": [arg]} if verb == "rescan" else {"id": arg})}
    if verb == "tts_set":
        return {"cmd": "tts_set", "mode": arg or "off"}
    if verb in ("signin", "local_scan", "pair_rotate"):
        return {"cmd": verb}
    if verb == "restart_daemon":
        return {"cmd": "quit"}      # the bar restarts the daemon when it exits
    return None


def _write_if_changed(dst: Path, data: bytes) -> None:
    """Write dst only when its bytes differ (see _copy_if_changed)."""
    try:
        if dst.stat().st_size == len(data) and dst.read_bytes() == data:
            return
    except OSError:
        pass
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)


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
    """Place the Windows host and the shared Qt Quick files in one component directory."""
    dest.mkdir(parents=True, exist_ok=True)
    import shutil
    # The arc animations (shell/arc) are imported as "arc" by the shared files and as "../shell/arc" by bar.qml.
    # Copy the folder beside the others so both resolve, and point bar.qml at the copy.
    import shutil
    arc_src = ROOT / "shell" / "arc"
    for src in sorted(arc_src.rglob("*")):
        if src.is_file() and "__pycache__" not in src.parts:
            out = dest / "arc" / src.relative_to(arc_src)
            out.parent.mkdir(parents=True, exist_ok=True)
            _copy_if_changed(src, out)
    bar = (HERE / "bar.qml").read_text(encoding="utf-8").replace('import "../shell/arc"', 'import "arc"').replace('import "../shell/HeroLogic.js"', 'import "HeroLogic.js"').encode("utf-8")
    shared = {f.name: f for f in shared_components()}
    for n in QML_SHARED:  # a name in the fixed list that shared_components() would skip is still copied
        shared.setdefault(n, ROOT / "shell" / n)
    pairs = [(bar, dest / "bar.qml"), ((HERE / "widget_host.qml").read_bytes(), dest / "widget_host.qml"),
             ((HERE / "LiveStrip.qml").read_bytes(), dest / "LiveStrip.qml")]  # LiveStrip: the island's pills, in the column
    pairs += [(f.read_bytes(), dest / name) for name, f in shared.items()]
    for data, dst in pairs:
        try:
            if dst.stat().st_size == len(data) and dst.read_bytes() == data:
                continue  # unchanged: leave the file (and its mtime, which Qt's compiled-QML cache goes by) alone
        except OSError:
            pass
        dst.write_bytes(data)
    # the shared UI surfaces and tokens (Theme, Type, BarShell, OnboardingWizard/**, SettingsWindow/** ...) live in ./ui.
    # Copied file by file and only when the bytes differ, so Qt's compiled-QML cache stays valid between starts.
    ui, ui_src = dest / "ui", ROOT / "shell" / "ui"
    keep = set()
    for src in sorted(ui_src.rglob("*")):
        if src.is_file() and "__pycache__" not in src.parts:
            rel = src.relative_to(ui_src)
            keep.add(rel)
            (ui / rel).parent.mkdir(parents=True, exist_ok=True)
            _copy_if_changed(src, ui / rel)
    for name, text in WRAPPERS.items():
        keep.add(Path(name))
        _write_if_changed(ui / name, text.encode("utf-8"))
    for old in sorted(ui.rglob("*"), reverse=True) if ui.exists() else []:   # files that left shell/ui must not linger
        if old.is_file() and old.relative_to(ui) not in keep:
            old.unlink(missing_ok=True)
    return dest / "bar.qml"


# ---------------------------------------------------------------- Windows glue

# Modes (profiles) can free a hotkey for other programs. The profile names map onto the Hotkeys page actions.
_PROFILE_HOTKEY = {"toggle_bar": "toggle", "push_to_talk": "talk", "stop": "stop"}
_profile_off: list = []          # profile hotkey names the current mode frees
_reapply_hotkeys: list = []      # [function] set once the Windows hotkeys are registered
_hk_rebind: list = []            # [function(name, combo) -> hotkey_result]: the wizard moves a shortcut through the Hotkeys store


class HotkeyFilter(QAbstractNativeEventFilter):
    """RegisterHotKey posts WM_HOTKEY to this thread's queue; Qt hands it to us here."""
    WM_HOTKEY = 0x0312

    def __init__(self, actions: dict[int, callable]) -> None:
        super().__init__()
        self.actions = actions  # hotkey id -> function; hotkeys.WindowsBackend keeps the ids up to date

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_generic_MSG" or event_type == "windows_generic_MSG":
            import ctypes
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam in self.actions():
                self.actions()[msg.wParam]()
                return True, 0
        return False, 0


def register_prompt_hotkeys(actions: dict, make) -> list[str]:
    """config.json {"prompt_hotkeys": {"ctrl+alt+1": "standup"}}: one global hotkey per saved prompt shortcut."""
    import ctypes
    import json as _json
    sys.path.insert(0, str(ROOT))
    import prompts
    try:
        with open(os.path.join(prompts.config_dir(), "config.json"), encoding="utf-8") as f:
            wanted = _json.load(f).get("prompt_hotkeys") or {}
    except (OSError, ValueError):
        return []
    failed = []
    for i, (spec, name) in enumerate(sorted(wanted.items())):
        parsed = prompts.parse_hotkey(spec)
        if parsed and ctypes.windll.user32.RegisterHotKey(None, 100 + i, parsed[0], parsed[1]):
            actions[100 + i] = make(str(name))
        else:
            failed.append(spec)
    return failed


MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN, "super": MOD_WIN}
_KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "backspace": 0x08, "esc": 0x1B, "escape": 0x1B,
         "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
         "pageup": 0x21, "pagedown": 0x22}
# Offered when a default is taken ("Ctrl+Space is used by another program. Pick another."): the first free one wins.
ALTERNATIVES = {"toggle": ["Ctrl+Shift+Space", "Ctrl+Alt+B", "Ctrl+Alt+N"], "talk": ["Ctrl+Shift+Alt+Space", "Ctrl+Alt+T", "Ctrl+Alt+M"]}


def parse_combo(combo: str) -> tuple[int, int] | None:
    """'Ctrl+Alt+Space' -> (modifiers, virtual-key); None when it is not a shortcut RegisterHotKey can take (it needs a
    modifier and exactly one key)."""
    mods, key = 0, None
    for part in (p.strip() for p in str(combo).split("+")):
        low = part.lower()
        if low in _MODS:
            mods |= _MODS[low]
        elif key is None and low in _KEYS:
            key = _KEYS[low]
        elif key is None and len(part) == 1 and part.isalnum():
            key = ord(part.upper())
        elif key is None and low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 24:
            key = 0x70 + int(low[1:]) - 1
        else:
            return None
    return (mods, key) if mods and key else None


def load_hotkeys(path: Path | None = None) -> dict:
    """The two shortcuts: the defaults, with whatever the user chose in the wizard on top."""
    out = dict(DEFAULT_HOTKEYS)
    try:
        d = json.loads((path or HOTKEYS_FILE).read_text(encoding="utf-8"))
        for k in out:
            if isinstance(d.get(k), str) and parse_combo(d[k]):
                out[k] = d[k]
    except (OSError, ValueError, AttributeError):
        pass
    return out


def save_hotkeys(hk: dict, path: Path | None = None) -> None:
    try:
        p = path or HOTKEYS_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(hk), encoding="utf-8")
    except OSError:
        pass


def probe_combo(user32, combo: str, ids=(0x5F01,)) -> bool:
    """True when no other program holds `combo`: register it and let go at once."""
    parsed = parse_combo(combo)
    if not parsed:
        return False
    hid = ids[0]
    if user32.RegisterHotKey(None, hid, parsed[0] | MOD_NOREPEAT, parsed[1]):
        user32.UnregisterHotKey(None, hid)
        return True
    return False


def hotkey_result(combo: str, ok: bool, conflict_with: str | None = None, alternative: str | None = None) -> dict:
    """The `hotkey_result` event the wizard's shortcut step reads (plan section 9, hotkey)."""
    out: dict = {"combo": combo, "ok": ok}
    if not ok:
        out["conflict_with"] = conflict_with or "another program"
        if alternative:
            out["alternative"] = alternative
    return out


def register_hotkeys(hotkeys: dict | None = None, user32=None) -> list[dict]:
    """Register the toggle (id 1) and talk (id 2) shortcuts. Returns one `hotkey_result` per shortcut that another
    program already owns (each with a free alternative when one is found); an empty list means both are bound."""
    if user32 is None:
        user32 = _user32_module()
    hk = hotkeys or load_hotkeys()
    failed = []
    for hid, name in ((1, "toggle"), (2, "talk")):
        combo = hk.get(name) or DEFAULT_HOTKEYS[name]
        parsed = parse_combo(combo)
        if parsed and user32.RegisterHotKey(None, hid, parsed[0] | MOD_NOREPEAT, parsed[1]):
            continue
        alt = next((a for a in ALTERNATIVES[name] if a != combo and probe_combo(user32, a)), None)
        res = hotkey_result(combo, False, alternative=alt)
        res["action"] = name
        failed.append(res)
    return failed


ACTIONS_HOTKEY = "Ctrl+Alt+M"   # actions on the selection; fixed (not one of the shortcuts the wizard rebinds)


def register_actions_hotkey(user32=None) -> dict | None:
    """Register Ctrl+Alt+M (id 3). None when it is bound, else the hotkey_result for the wizard's hotkey list."""
    if user32 is None:
        user32 = _user32_module()
    if user32.RegisterHotKey(None, 3, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x4D):
        return None
    res = hotkey_result(ACTIONS_HOTKEY, False)
    res["action"] = "actions"
    return res


def rebind_hotkey(user32, name: str, combo: str, current: dict) -> dict:
    """Move one shortcut to `combo`. The old one is kept when the new one is taken. Returns the hotkey_result."""
    hid = 1 if name == "toggle" else 2
    parsed = parse_combo(combo)
    if not parsed or name not in DEFAULT_HOTKEYS:
        return hotkey_result(combo, False, "not a valid shortcut")
    if combo == current.get(name):
        return hotkey_result(combo, True)
    user32.UnregisterHotKey(None, hid)
    if user32.RegisterHotKey(None, hid, parsed[0] | MOD_NOREPEAT, parsed[1]):
        current[name] = combo
        save_hotkeys(current)
        return hotkey_result(combo, True)
    old = parse_combo(current.get(name) or DEFAULT_HOTKEYS[name])
    if old:
        user32.RegisterHotKey(None, hid, old[0] | MOD_NOREPEAT, old[1])
    alt = next((a for a in ALTERNATIVES[name] if a != combo and probe_combo(user32, a)), None)
    return hotkey_result(combo, False, alternative=alt)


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
            self.setHits([])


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
        for d in getattr(self, "draw_screens", []):
            try:
                d.view.hide()
                d.view.deleteLater()
                d.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self.draw_screens = []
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
            # ---- drawing v2 (windows/draw_hits.py, windows/draw_overlay.qml): one masked window per monitor ----
            try:
                from draw_hits import DrawScreen
                self.draw_screens.append(DrawScreen(sc, rect, sc.name(), HERE / "draw_overlay.qml", self.bridge,
                                                    lambda obj: self.bridge.send(json.dumps(obj))))
            except Exception as e:  # noqa: BLE001  (drawings still work through the v1 overlay if this fails)
                print("draw overlay:", e, file=sys.stderr)


POSITION = DATA / "position.json"


def place(view: QQuickView, pos) -> None:
    """Put the bar window at pos (x, y), kept on a screen; None = bottom middle of the main screen."""
    app = QGuiApplication.instance()
    if pos:
        x, y = pos
        # keep the orb / bar row (the bottom 90 px of the window) on some screen, so it can always be grabbed again
        for sc in app.screens():
            g = sc.availableGeometry()
            if g.contains(int(x + WIN_W / 2), int(y + WIN_H - ORB_CY_FROM_BOTTOM)):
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


def main() -> int:
    if WIN:  # one bar at a time
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        # a bar started by an update's relaunch waits for the old one to let go of the mutex
        wait = 15.0 if "--relaunched" in sys.argv else 0.0
        if not support.acquire_single_instance(lambda: k.CreateMutexW(None, False, "Local\\NimbusBar"),
                                               ctypes.get_last_error, wait, close=k.CloseHandle):
            return 0
    args = parse_args(sys.argv[1:])
    voice_on = args.voice

    # Where Qt keeps its compiled QML: in our own data folder, so it works when the app folder cannot be written to.
    cache = DATA / "qmlcache"
    try:
        cache.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("QML_DISK_CACHE_PATH", str(cache))
    except OSError:
        pass

    app = QApplication([sys.argv[0], *args.rest])
    app.setApplicationName("Nimbus")
    app.setQuitOnLastWindowClosed(False)

    # Icon font for the cards (their glyph names are ligatures); windows/fonts/ is filled by install.ps1 and optional.
    for f in (HERE / "fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(f))

    # The daemon and the voice process take seconds to come up (Python imports, the speech model), so they start
    # first and boot while Qt builds the window and compiles the QML.
    avatar = ROOT / "shell" / "assets" / "avatar.png"
    bridge = Bridge(None, QUrl.fromLocalFile(str(avatar)).toString(), voice_on, args)

    view = QQuickView()
    view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
    view.setColor(Qt.transparent)
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    bridge.view = view

    def relaunch() -> None:
        bridge.shutdown()
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        # an update restarts the bar quietly: the wizard flags are for the first start only
        again = [a for a in sys.argv[1:] if a not in ("--first-run", "--setup", "--relaunched")]
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *again, "--relaunched"], cwd=str(ROOT),
                         creationflags=flags, close_fds=True)
        app.quit()
    bridge.relaunch.connect(relaunch)
    view.rootContext().setContextProperty("bridge", bridge)

    view.resize(WIN_W, WIN_H)
    place(view, load_position())
    saver = QTimer(singleShot=True, interval=600)  # save once the drag has settled
    saver.timeout.connect(lambda: save_position(view))
    view.xChanged.connect(lambda _v: saver.start())
    view.yChanged.connect(lambda _v: saver.start())
    qml = build_qml(DATA / "qml")
    view.setSource(QUrl.fromLocalFile(str(qml)))
    if view.status() == QQuickView.Error:
        for e in view.errors():
            print(e.toString(), file=sys.stderr)
        return 1
    bridge.flush()

    from widgets_win import WidgetManager  # desktop widgets: one window each, drawn by shell/WidgetView.qml
    widget_windows = WidgetManager(bridge.send, DATA / "qml")
    bridge.client.connect(widget_windows.on_line)
    QTimer.singleShot(3000, widget_windows.request_list)
    app.aboutToQuit.connect(widget_windows.close)
    keep: dict = {}  # holds the overlay for the app's lifetime

    def make_overlay() -> None:
        keep["overlay"] = Overlay(app, bridge)
    # One Qt Quick window per monitor, each compiling and running overlay.qml: built after the bar is on screen, so
    # it does not delay the first paint (a pointer or drawing is never wanted in the first moments).
    QTimer.singleShot(500, make_overlay)
    view.setMask(mask_region([orb_rect()]))  # until the bar reports its real shape: the orb, round
    view.show()
    if WIN:
        exclude_from_capture(view)
    # The pointer/drawing overlay (one window and one QML load per monitor) is built once the bar is on screen: the
    # first thing it shows is a task's first step, seconds away, so it is off the path to a visible bar.
    overlays: list = []
    QTimer.singleShot(40, lambda: overlays.append(Overlay(app, bridge)))

    def talk() -> None:
        if not view.isVisible():
            bring_to_front(view)
        bridge.talkPressed.emit()

    # The window stays up (collapsed it is only the orb, everything else click-through); the hotkey expands or
    # folds the bar in QML, and takes the keyboard so you can type at once.
    def region_ask() -> None:  # Ctrl+Alt+R: drag a rectangle, then ask about it (the daemon runs the picker)
        bridge.send(json.dumps({"cmd": "region_start"}) + "\n")

    def hotkey_toggle() -> None:
        bring_to_front(view)
        bridge.toggled.emit()
        bridge.shown.emit()

    # Keys come from hotkeys.py (defaults, plus what the user changed on the Hotkeys page).
    def prompt_key(name: str):
        def fire() -> None:
            bring_to_front(view)
            bridge.promptHotkey.emit(name)
            bridge.shown.emit()
        return fire

    def actions_menu() -> None:
        bridge.send(json.dumps({"cmd": "actions_menu"}) + "\n")

    filt = None
    if WIN:
        sys.path.insert(0, str(ROOT))
        import hotkeys
        backend = hotkeys.WindowsBackend()
        bridge.user32 = user32()   # the setup wizard probes shortcuts with it (hotkey_probe)

        def fire(action: str) -> None:
            if action == "toggle":
                hotkey_toggle()
            elif action == "talk":
                talk()
            elif action == "region":
                region_ask()  # circle-ask: drag a rectangle, then ask about it
            elif action == "dictate":
                bridge.dictatePressed.emit()
            elif action == "dictate_talk":
                pass  # push to dictate is a Linux key (a held key needs the bar's own hook on Windows)
            elif action == "actions":
                actions_menu()  # no bring_to_front: the daemon copies the selection from the app that still has focus
            elif action == "stop":
                bridge.hotkeyAction.emit(action)  # does not need the bar in front
            else:
                bring_to_front(view)
                bridge.hotkeyAction.emit(action)

        applied: list = []
        last_failed: list = []

        def rebind(name: str, combo: str) -> dict:
            """The wizard's hotkeys_set: one shortcut moves, through the same Hotkeys-page store and backend."""
            st = hotkeys.set_binding(name, combo, backend)
            if st.get("error"):
                return hotkey_result(combo, False, st["error"])
            applied.clear()
            register()
            if name in last_failed:
                return hotkey_result(combo, False, alternative=next((x for x in ALTERNATIVES.get(name, []) if x != combo and probe_combo(bridge.user32, x)), None))
            return hotkey_result(combo, True)

        def register() -> None:
            freed = {_PROFILE_HOTKEY[n] for n in _profile_off if n in _PROFILE_HOTKEY}
            keys = {a: ("" if a in freed else c) for a, c in hotkeys.load().items()}   # a freed action registers no chord
            if applied and applied[0] == keys:  # the page was only opened: nothing changed
                return
            applied[:] = [keys]
            r = backend.apply(keys)
            if r.get("failed"):
                # A shortcut another program owns is also a state the setup wizard shows (and can fix).
                for a in r["failed"]:
                    res = hotkey_result(keys[a], False, alternative=next((x for x in ALTERNATIVES.get(a, []) if x != keys[a] and probe_combo(bridge.user32, x)), None))
                    res["action"] = a
                    bridge.hotkey_failures = [f for f in bridge.hotkey_failures if f.get("action") != a] + [res]
                    QTimer.singleShot(1500, lambda r_=res: bridge.client.emit(json.dumps({"ev": "hotkey_result", "data": r_})))
            last_failed[:] = list(r.get("failed") or [])

        register()
        _reapply_hotkeys[:] = [register]
        _hk_rebind[:] = [rebind]
        prompt_actions: dict = {}
        register_prompt_hotkeys(prompt_actions, prompt_key)  # config.json "prompt_hotkeys": one global key per saved prompt
        filt = HotkeyFilter(lambda: {**{hid: (lambda a=a: fire(a)) for hid, a in backend.ids.items()}, **prompt_actions})
        app.installNativeEventFilter(filt)
        bridge.hotkeysChanged.connect(register)
        bridge.client.connect(bridge._on_client_line)  # a mode (Gaming) can free a hotkey: see _on_client_line
        app.aboutToQuit.connect(backend.release)

    ptt_hook = None
    if WIN:
        sys.path.insert(0, str(ROOT))
        import ptt

        def ptt_event(ev: str) -> None:  # runs inside the keyboard hook: only emit a signal
            (bridge.pttPressed if ev == "down" else bridge.pttReleased).emit()

        def ptt_bind(cfg: dict) -> None:
            nonlocal ptt_hook
            if ptt_hook:
                ptt_hook.stop()
                ptt_hook = None
            if not cfg.get("enabled"):
                return
            try:
                hook = ptt.WinHook(cfg["key"], ptt_event)
                if hook.start():
                    ptt_hook = hook
                    return
            except (OSError, ValueError, AttributeError):
                pass
            bridge.client.emit(json.dumps({"ev": "status", "data": "Push-to-talk key could not be installed"}))

        ptt_pending: collections.deque = collections.deque()

        def ptt_follow(line: str) -> None:  # the daemon reports every change of the setting (any thread)
            try:
                o = json.loads(line)
            except ValueError:
                return
            if o.get("ev") == "ptt" and isinstance(o.get("data"), dict) and not o["data"].get("error"):
                ptt_pending.append(o["data"])

        def ptt_drain() -> None:  # the hook must be installed on the GUI thread: it needs that thread's message loop
            cfg = None
            while ptt_pending:
                cfg = ptt_pending.popleft()
            if cfg is not None:
                ptt_bind(cfg)

        ptt_timer = QTimer(app)
        ptt_timer.timeout.connect(ptt_drain)
        ptt_timer.start(250)
        bridge.client.connect(ptt_follow)
        ptt_bind(ptt.load())
        app.aboutToQuit.connect(lambda: ptt_hook and ptt_hook.stop())

    ico = HERE / "nimbus.ico"
    tray = QSystemTrayIcon(QIcon(str(ico if ico.exists() else avatar)), app)
    menu = QMenu()
    act_show = QAction("Open / fold the bar", menu)
    act_show.triggered.connect(hotkey_toggle)
    act_setup = QAction("Set up Nimbus", menu)
    act_setup.triggered.connect(lambda: (bring_to_front(view), bridge.openWizard.emit("")))
    act_talk = QAction("Talk (Ctrl+Alt+Space)", menu)
    act_talk.triggered.connect(talk)
    act_settings = QAction("Settings", menu)

    def open_settings() -> None:
        bring_to_front(view)
        bridge.openSettings.emit("")
        bridge.shown.emit()
    act_settings.triggered.connect(open_settings)
    act_actions = QAction("Actions on the selection (Ctrl+Alt+A)", menu)
    act_actions.triggered.connect(actions_menu)
    act_debug = QAction("Save a debug report", menu)
    act_debug.triggered.connect(lambda: (bring_to_front(view), bridge.send(json.dumps({"cmd": "debug"}))))
    act_auto = QAction("Start with Windows", menu)
    act_auto.setCheckable(True)

    run_ps = support.run_powershell

    def toggle_autostart(on: bool) -> None:
        now = support.set_autostart(on, Path(__file__).resolve(),
                                    [a for a in sys.argv[1:] if a not in ("--first-run", "--setup", "--relaunched")], find_python(), run_ps)
        act_auto.setChecked(now)
        if now != on:
            bridge.client.emit(json.dumps({"ev": "status", "data": "Could not change Start with Windows"}))
    act_auto.triggered.connect(toggle_autostart)
    act_quit = QAction("Quit Nimbus", menu)
    act_quit.triggered.connect(app.quit)
    for a_ in (act_show, act_actions, act_talk, act_setup, act_settings, act_debug):
        menu.addAction(a_)
    if WIN:
        menu.aboutToShow.connect(lambda: act_auto.setChecked(support.autostart_enabled()))
        menu.addAction(act_auto)
    menu.addSeparator()
    # Accessibility, also by keyboard in the bar: Ctrl+= / Ctrl+- text size, Ctrl+Shift+H contrast, Ctrl+Shift+R read aloud
    for label, msg in (("Larger text", {"op": "text_step", "dir": 1}), ("Smaller text", {"op": "text_step", "dir": -1}),
                       ("Toggle high contrast", {"op": "contrast_toggle"}), ("Read the last answer aloud", {"op": "read"}),
                       ("Read answers aloud: on or off", {"op": "autoread_toggle"}),
                       ("Stop reading", {"op": "stop"})):
        act = QAction(label, menu)
        act.triggered.connect(lambda _=False, m=msg: bridge.send(json.dumps({"cmd": "a11y", **m})))
        menu.addAction(act)
    menu.addSeparator()
    menu.addAction(act_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: hotkey_toggle() if r == QSystemTrayIcon.Trigger else None)
    tray.setToolTip("Nimbus")
    tray.show()
    if args.settings is not None:
        QTimer.singleShot(800, lambda: bridge.openSettings.emit(args.settings))

    app.aboutToQuit.connect(bridge.shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
