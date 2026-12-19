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

from PySide6.QtCore import QAbstractNativeEventFilter, Property, QObject, QRect, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QFontDatabase, QGuiApplication, QIcon, QImage, QRegion
from PySide6.QtQuick import QQuickView
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

WIN = sys.platform == "win32"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "nimbus"
WIN_W, WIN_H, MARGIN = 760, 700, 24  # the window never resizes; the mask makes everything outside the bar click-through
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
    shown = Signal()           # the window was just shown
    relaunch = Signal()        # an update landed: start a fresh bar and quit this one
    moveFinished = Signal()    # a drag of the window ended (the orb was dropped; position saved)
    movingChanged = Signal()

    def __init__(self, view: QQuickView, avatar: str, voice_on: bool) -> None:
        super().__init__()
        self.view, self._avatar = view, avatar
        self.mover = None          # WindowMover, made on the first drag
        self.settings_path = DATA / "settings.json"
        self.nimbusd = Child("nimbusd", [find_python(), str(ROOT / "nimbusd.py")], self._client_line, self._client_died,
                             quit_msg='{"cmd":"quit"}')
        self.voice_proc = Child("voice", [find_python(), str(ROOT / "voice" / "listen.py")], self.voice.emit,
                                retries=3) if voice_on else None

    # lines arrive on reader threads; emitting a Signal from there is queued to the GUI thread by Qt
    def _client_line(self, line: str) -> None:
        if '"ev": "updated"' in line or '"ev":"updated"' in line:
            self.updated = True
        self.client.emit(line)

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
        self.view.setMask(mask_region(rects))

    @Slot()
    def quit(self) -> None:
        QApplication.quit()

    def shutdown(self) -> None:
        for c in (self.nimbusd, self.voice_proc):
            if c:
                c.stop()


# ---------------------------------------------------------------- ResultCard

# The shared Qt Quick files bar.qml loads from the folder beside it (one copy of each lives in shell/).
QML_FILES = ("CommandBar.qml", "AssistantPanel.qml", "NimbusButton.qml", "SignalWave.qml",
             "PermissionPrompt.qml", "ResultCard.qml", "JobCard.qml", "TaskTray.qml", "SetupCard.qml",
             "ReviewPill.qml", "ReviewBadge.qml", "HeroOrb.qml", "CardStack.qml", "HeroLogic.js")


def build_qml(dest: Path) -> Path:
    """Place the Windows host and shared Qt Quick controls in one component directory."""
    dest.mkdir(parents=True, exist_ok=True)
    # The arc animations (shell/arc) are imported as "arc" by the shared files and as "../shell/arc" by bar.qml.
    # Copy the folder beside the others so both resolve, and point bar.qml at the copy.
    import shutil
    shutil.copytree(ROOT / "shell" / "arc", dest / "arc", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    bar = (HERE / "bar.qml").read_text(encoding="utf-8")
    bar = bar.replace('import "../shell/arc"', 'import "arc"').replace('import "../shell/HeroLogic.js"', 'import "HeroLogic.js"')
    (dest / "bar.qml").write_text(bar, encoding="utf-8")
    for name in QML_FILES:
        (dest / name).write_bytes((ROOT / "shell" / name).read_bytes())
    return dest / "bar.qml"


# ---------------------------------------------------------------- Windows glue

class HotkeyFilter(QAbstractNativeEventFilter):
    """RegisterHotKey posts WM_HOTKEY to this thread's queue; Qt hands it to us here."""
    WM_HOTKEY = 0x0312

    def __init__(self, actions: dict[int, callable]) -> None:
        super().__init__()
        self.actions = actions

    def nativeEventFilter(self, event_type, message):
        if event_type == b"windows_generic_MSG" or event_type == "windows_generic_MSG":
            import ctypes
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self.WM_HOTKEY and msg.wParam in self.actions:
                self.actions[msg.wParam]()
                return True, 0
        return False, 0


def register_hotkeys() -> list[str]:
    """Ctrl+Space (toggle) and Ctrl+Alt+Space (talk). Returns the ones another program already owns."""
    import ctypes
    u = ctypes.windll.user32
    MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_SPACE = 0x1, 0x2, 0x4000, 0x20
    failed = []
    if not u.RegisterHotKey(None, 1, MOD_CONTROL | MOD_NOREPEAT, VK_SPACE):
        failed.append("Ctrl+Space")
    if not u.RegisterHotKey(None, 2, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE):
        failed.append("Ctrl+Alt+Space")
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

    view = QQuickView()
    view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
    view.setColor(Qt.transparent)
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    avatar = ROOT / "shell" / "assets" / "avatar.png"
    bridge = Bridge(view, QUrl.fromLocalFile(str(avatar)).toString(), voice_on)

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

    overlay = Overlay(app, bridge)  # noqa: F841  (kept alive for the app's lifetime)
    view.setMask(mask_region([orb_rect()]))  # until the bar reports its real shape: the orb, round
    view.show()
    if WIN:
        exclude_from_capture(view)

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
        filt = HotkeyFilter({1: hotkey_toggle, 2: talk})
        app.installNativeEventFilter(filt)
        if failed:
            QTimer.singleShot(1500, lambda: bridge.client.emit(json.dumps(
                {"ev": "status", "data": "Hotkey taken by another program: " + ", ".join(failed) + " (use the tray icon)"})))

    tray = QSystemTrayIcon(QIcon(str(avatar)), app)
    menu = QMenu()
    act_show = QAction("Open / fold the bar", menu)
    act_show.triggered.connect(hotkey_toggle)
    act_quit = QAction("Quit Nimbus", menu)
    act_quit.triggered.connect(app.quit)
    menu.addAction(act_show)
    menu.addAction(act_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: hotkey_toggle() if r == QSystemTrayIcon.Trigger else None)
    tray.setToolTip("Nimbus")
    tray.show()

    app.aboutToQuit.connect(bridge.shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
