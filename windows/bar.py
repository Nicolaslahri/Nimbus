"""Nimbus bar for Windows: a frameless Qt Quick window that hosts nimbusd.py and voice/listen.py.

Run it with the venv's pythonw (windows\\install.ps1 sets that up as a Start-up shortcut):
    pythonw windows\\bar.py [--no-voice]
Ctrl+Space shows or hides the bar, Ctrl+Alt+Space taps to talk; the other keys (stop, repeat, "what is this?", quick
note) and all of them can be changed on the bar's Hotkeys page (hotkeys.py). The tray icon quits.
Written for Windows 10/11 and not yet run on a real Windows machine; the Qt side also runs on Linux for testing.
"""
from __future__ import annotations

import collections
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, Property, QObject, QRect, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QFontDatabase, QGuiApplication, QIcon, QRegion
from PySide6.QtQuick import QQuickView
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

WIN = sys.platform == "win32"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))  # profiles.py (pure Python, shared with the daemon)
import profiles  # noqa: E402
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "nimbus"
WIN_W, WIN_H, MARGIN = 760, 700, 24  # the window never resizes; the mask makes everything outside the bar click-through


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
        env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        quick = 0
        DATA.mkdir(parents=True, exist_ok=True)
        self.errlog = DATA / f"{self.name}-errors.log"   # tracebacks and warnings: what a debug report needs
        while not self.stopping:
            t0 = time.time()
            try:
                if self.errlog.exists() and self.errlog.stat().st_size > 1_000_000:
                    os.replace(self.errlog, self.errlog.with_suffix(".log.1"))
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
    hotkeyAction = Signal(str)  # a hotkey other than open / talk fired: stop, repeat, askscreen, note
    hotkeysChanged = Signal()  # the Hotkeys page saved new keys: register them again
    feedbackChanged = Signal() # the Feedback setting (quiet | normal | detailed): the overlays follow the bar

    def __init__(self, view: QQuickView | None, avatar: str, voice_on: bool) -> None:
        super().__init__()
        self.view, self._avatar = view, avatar  # view may be set a little later: the children start before the window
        self._feedback = "normal"
        self.last_run = ""     # id of the run in progress (from nimbusd's events; "" when none), so a crash can name it
        self.settings_path = DATA / "settings.json"
        # Lines that arrive before the QML has connected to the signals are held, then replayed in order (flush()).
        self._hold: list[tuple[str, str]] | None = []
        self._hold_lock = threading.Lock()
        self.nimbusd = Child("nimbusd", [find_python(), str(ROOT / "nimbusd_boot.py")], self._client_line, self._client_died,
                             quit_msg='{"cmd":"quit"}')
        # When the speech process stops, bar.qml is told (like the Linux bar's onExited), so it can say that it is
        # restarting, or that it keeps stopping, instead of going quiet.
        self.voice_proc = Child("voice", [find_python(), str(ROOT / "voice" / "listen.py")], self._voice_line,
                                lambda: self._deliver("voice", json.dumps({"ev": "exited"})), retries=3) if voice_on else None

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
                "run": run, "ok": False, "outcome": "failed", "verified": False, "dry": False,
                "error": "The agent stopped; restarting it", "stop_reason": ""}}))
        self.last_run = ""

    avatarUrl = Property(str, lambda self: self._avatar, constant=True)

    @Slot(str)
    def send(self, line: str) -> None:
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
            if not (ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000):  # left button released
                timer.stop()
                timer.deleteLater()
                place(v, (v.x(), v.y()))  # pulled back if the bar was dropped off every screen
                save_position(v)
        timer.timeout.connect(step)
        timer.start()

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
        region = QRegion()
        for x, y, w, h in rects:
            region = region.united(QRegion(QRect(int(x), int(y), int(w), int(h))))
        self.view.setMask(region)

    @Slot()
    def quit(self) -> None:
        QApplication.quit()

    def shutdown(self) -> None:
        for c in (self.nimbusd, self.voice_proc):
            if c:
                c.stop()


# ---------------------------------------------------------------- ResultCard

QML_SHARED = ("CommandBar.qml", "AssistantPanel.qml", "NimbusButton.qml", "SignalWave.qml",
              "PermissionPrompt.qml", "ResultCard.qml", "JobCard.qml", "TaskTray.qml", "SetupCard.qml", "DiagnoseCard.qml",
              "ReviewPill.qml", "ReviewBadge.qml", "MicCard.qml", "OfflineBadge.qml", "ApiPage.qml", "UsageCard.qml",
              "StickyBoard.qml", "ShotAnnotator.qml", "WidgetView.qml", "WidgetNode.qml", "WidgetCard.qml",
              "WidgetGallery.qml", "ProfileChip.qml", "QuickPalette.qml", "PaletteModel.qml", "AppearancePage.qml")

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


def build_qml(dest: Path) -> Path:
    """Place the Windows host and shared Qt Quick controls in one component directory."""
    dest.mkdir(parents=True, exist_ok=True)
    # The arc animations (shell/arc) are imported as "arc" by the shared files and as "../shell/arc" by bar.qml.
    # Copy the folder beside the others so both resolve, and point bar.qml at the copy.
    import shutil
    shutil.copytree(ROOT / "shell" / "arc", dest / "arc", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    bar = (HERE / "bar.qml").read_text(encoding="utf-8").replace('import "../shell/arc"', 'import "arc"').encode("utf-8")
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
    return dest / "bar.qml"


# ---------------------------------------------------------------- Windows glue

# Modes (profiles) can free a hotkey for other programs. The profile names map onto the Hotkeys page actions.
_PROFILE_HOTKEY = {"toggle_bar": "toggle", "push_to_talk": "talk", "stop": "stop"}
_profile_off: list = []          # profile hotkey names the current mode frees
_reapply_hotkeys: list = []      # [function] set once the Windows hotkeys are registered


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


def exclude_from_capture(view: QQuickView) -> None:
    """Keep the bar out of screenshots (WDA_EXCLUDEFROMCAPTURE, Windows 10 2004+): the model must not see its own bar."""
    import ctypes
    try:
        ctypes.windll.user32.SetWindowDisplayAffinity(int(view.winId()), 0x11)
    except OSError:
        pass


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
        if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            out[mi.szDevice] = (r.left, r.top, r.right, r.bottom)
        return 1
    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    return out


class OverlayScreen(QObject):
    """One monitor's overlay window. Nimbus speaks in physical desktop pixels; Qt draws in this window's own
    device-independent pixels, so local() converts (and says whether the point is on this monitor at all)."""

    def __init__(self, screen, rect) -> None:
        super().__init__()
        self.screen = screen
        self.rect = rect  # physical (l, t, r, b)
        self._dpr = screen.devicePixelRatio() or 1.0
        self.view = QQuickView()
        self.view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                           | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.view.setColor(Qt.transparent)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.setScreen(screen)
        self.view.setGeometry(screen.geometry())
        self._shown_once = False

    dpr = Property(float, lambda self: self._dpr, constant=True)

    @Slot(float, float, result="QVariantMap")
    def local(self, x: float, y: float) -> dict:
        l, t, r, b = self.rect
        return {"x": (x - l) / self._dpr, "y": (y - t) / self._dpr, "on": l <= x < r and t <= y < b}

    @Slot(bool)
    def setActive(self, on: bool) -> None:
        if on:
            self.view.setGeometry(self.screen.geometry())
            self.view.show()
            if not self._shown_once and WIN:
                exclude_from_capture(self.view)  # the model must not mistake the pointer for part of the page
            self._shown_once = True
        else:
            self.view.hide()


class Overlay:
    def __init__(self, app, bridge) -> None:
        rects = _monitor_rects() if WIN else {}
        self.screens = []
        self.draw_screens = []
        for sc in app.screens():
            g, dpr = sc.geometry(), sc.devicePixelRatio() or 1.0
            rect = rects.get(sc.name()) or (round(g.x() * dpr), round(g.y() * dpr),
                                            round((g.x() + g.width()) * dpr), round((g.y() + g.height()) * dpr))
            o = OverlayScreen(sc, rect)
            ctx = o.view.rootContext()
            ctx.setContextProperty("bridge", bridge)
            ctx.setContextProperty("ov", o)
            o.view.setSource(QUrl.fromLocalFile(str(HERE / "overlay.qml")))
            for e in o.view.errors():
                print("overlay:", e.toString(), file=sys.stderr)
            self.screens.append(o)
            # ---- drawing v2 (windows/draw_hits.py, windows/draw_overlay.qml): one masked window per monitor ----
            try:
                from draw_hits import DrawScreen
                self.draw_screens.append(DrawScreen(sc, rect, sc.name(), HERE / "draw_overlay.qml", bridge,
                                                    lambda obj: bridge.send(json.dumps(obj))))
            except Exception as e:  # noqa: BLE001  (drawings still work through the v1 overlay if this fails)
                print("draw overlay:", e, file=sys.stderr)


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
        d = json.loads(POSITION.read_text())
        return d["x"], d["y"]
    except (OSError, ValueError, KeyError):
        return None


def save_position(view: QQuickView) -> None:
    try:
        POSITION.parent.mkdir(parents=True, exist_ok=True)
        POSITION.write_text(json.dumps({"x": view.x(), "y": view.y()}))
    except OSError:
        pass


def bring_to_front(view: QQuickView) -> None:
    view.show()
    view.raise_()
    view.requestActivate()
    if WIN:
        import ctypes
        ctypes.windll.user32.SetForegroundWindow(int(view.winId()))


def main() -> int:
    if WIN:  # one bar at a time
        import ctypes
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\NimbusBar")
        if ctypes.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return 0
    voice_on = "--no-voice" not in sys.argv and not os.environ.get("NIMBUS_NO_VOICE")

    app = QApplication(sys.argv)
    app.setApplicationName("Nimbus")
    app.setQuitOnLastWindowClosed(False)

    # Icon font for the cards (their glyph names are ligatures); windows/fonts/ is filled by install.ps1 and optional.
    for f in (HERE / "fonts").glob("*.ttf"):
        QFontDatabase.addApplicationFont(str(f))

    # The daemon and the voice process take seconds to come up (Python imports, the speech model), so they start
    # first and boot while Qt builds the window and compiles the QML.
    avatar = ROOT / "shell" / "assets" / "avatar.png"
    bridge = Bridge(None, QUrl.fromLocalFile(str(avatar)).toString(), voice_on)

    view = QQuickView()
    view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
    view.setColor(Qt.transparent)
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    bridge.view = view

    def relaunch() -> None:
        bridge.shutdown()
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]], cwd=str(ROOT),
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
    view.setMask(QRegion(QRect(0, WIN_H - 90, WIN_W, 60)))  # until the bar reports its real shape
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

    filt = None
    if WIN:
        sys.path.insert(0, str(ROOT))
        import hotkeys
        backend = hotkeys.WindowsBackend()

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
            elif action == "stop":
                bridge.hotkeyAction.emit(action)  # does not need the bar in front
            else:
                bring_to_front(view)
                bridge.hotkeyAction.emit(action)

        applied: list = []

        def register() -> None:
            freed = {_PROFILE_HOTKEY[n] for n in _profile_off if n in _PROFILE_HOTKEY}
            keys = {a: ("" if a in freed else c) for a, c in hotkeys.load().items()}   # a freed action registers no chord
            if applied and applied[0] == keys:  # the page was only opened: nothing changed
                return
            applied[:] = [keys]
            r = backend.apply(keys)
            if r.get("failed"):
                taken = ", ".join(keys[a] for a in r["failed"])
                QTimer.singleShot(1500, lambda: bridge.client.emit(json.dumps(
                    {"ev": "status", "data": "Hotkey taken by another program: " + taken + " (change it on the Hotkeys page)"})))

        register()
        _reapply_hotkeys[:] = [register]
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

    tray = QSystemTrayIcon(QIcon(str(avatar)), app)
    menu = QMenu()
    act_show = QAction("Open / fold the bar", menu)
    act_show.triggered.connect(hotkey_toggle)
    act_quit = QAction("Quit Nimbus", menu)
    act_quit.triggered.connect(app.quit)
    menu.addAction(act_show)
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

    app.aboutToQuit.connect(bridge.shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
