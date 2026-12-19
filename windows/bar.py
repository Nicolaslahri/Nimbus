"""Nimbus bar for Windows: a frameless Qt Quick window that hosts nimbusd.py and voice/listen.py.

Run it with the venv's pythonw (windows\\install.ps1 sets that up as a Start-up shortcut):
    pythonw windows\\bar.py [--no-voice] [--first-run] [--setup] [--settings [SECTION]]
Ctrl+Space shows or hides the bar, Ctrl+Alt+Space taps to talk. The tray icon has "Set up Nimbus", "Settings" and Quit.
--first-run (what install.ps1 passes) opens the setup wizard once; windows\\install.ps1 also leaves first-run.json
in %LOCALAPPDATA%\\nimbus, which this file reads. --setup always reopens the wizard.
Written for Windows 10/11 and not yet run on a real Windows machine; the Qt side also runs on Linux for testing.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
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
    shown = Signal()           # the window was just shown
    relaunch = Signal()        # an update landed: start a fresh bar and quit this one
    openWizard = Signal(str)   # the tray item "Set up Nimbus": show the setup wizard (at this step id, "" = where it was)
    openSettings = Signal(str) # show the Settings window at this section id

    def __init__(self, view: QQuickView, avatar: str, voice_on: bool, args: argparse.Namespace | None = None) -> None:
        super().__init__()
        self.view, self._avatar = view, avatar
        self.args = args or parse_args([])
        self.first_run = read_first_run()
        self.hotkeys = load_hotkeys()
        self.hotkey_failures: list[dict] = []   # kept for the whole session, so the wizard can show them whenever it opens
        self.user32 = None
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
        # Shortcuts belong to this process (RegisterHotKey is per thread), so the wizard's hotkey commands end here.
        if '"hotkey_probe"' in line or '"hotkeys_set"' in line:
            try:
                msg = json.loads(line)
            except ValueError:
                msg = {}
            if msg.get("cmd") in ("hotkey_probe", "hotkeys_set") and self.handle_hotkey_cmd(msg):
                return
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
            res = rebind_hotkey(self.user32, name, combo, self.hotkeys)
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


def build_qml(dest: Path) -> Path:
    """Place the Windows host and the shared Qt Quick files in one component directory."""
    dest.mkdir(parents=True, exist_ok=True)
    import shutil
    # The arc animations (shell/arc) are imported as "arc" by the shared files and as "../shell/arc" by bar.qml.
    # Copy the folder beside the others so both resolve, and point bar.qml at the copy.
    shutil.copytree(ROOT / "shell" / "arc", dest / "arc", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    bar = (HERE / "bar.qml").read_text(encoding="utf-8")
    (dest / "bar.qml").write_text(bar.replace('import "../shell/arc"', 'import "arc"'), encoding="utf-8")
    # Every top-level shell file except the Linux host itself: the cards, the panel, the buttons.
    for f in sorted((ROOT / "shell").glob("*.qml")):
        if f.name != "shell.qml":
            (dest / f.name).write_bytes(f.read_bytes())
    # the shared UI surfaces and tokens (Theme, Type, BarShell, OnboardingWizard/**, SettingsWindow/** ...) live in ./ui
    ui = dest / "ui"
    if ui.exists():
        shutil.rmtree(ui)
    shutil.copytree(ROOT / "shell" / "ui", ui, ignore=shutil.ignore_patterns("__pycache__"))
    for name, text in WRAPPERS.items():
        (ui / name).write_text(text, encoding="utf-8")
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
        import ctypes
        user32 = ctypes.windll.user32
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
    args = parse_args(sys.argv[1:])
    voice_on = args.voice

    app = QApplication([sys.argv[0], *args.rest])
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
    bridge = Bridge(view, QUrl.fromLocalFile(str(avatar)).toString(), voice_on, args)

    def relaunch() -> None:
        bridge.shutdown()
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        # an update restarts the bar quietly: the wizard flags are for the first start only
        again = [a for a in sys.argv[1:] if a not in ("--first-run", "--setup")]
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), *again], cwd=str(ROOT),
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
    view.setMask(QRegion(QRect(0, WIN_H - 90, WIN_W, 60)))  # until the bar reports its real shape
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
        import ctypes
        bridge.user32 = ctypes.windll.user32
        failed = register_hotkeys(bridge.hotkeys, bridge.user32)
        filt = HotkeyFilter({1: hotkey_toggle, 2: talk})
        app.installNativeEventFilter(filt)
        # A shortcut another program owns is a state the wizard shows (and can fix), not a line that fades.
        bridge.hotkey_failures = failed
        for res in failed:
            QTimer.singleShot(1500, lambda r=res: bridge.client.emit(json.dumps({"ev": "hotkey_result", "data": r})))

    tray = QSystemTrayIcon(QIcon(str(avatar)), app)
    menu = QMenu()
    act_show = QAction("Open / fold the bar", menu)
    act_show.triggered.connect(hotkey_toggle)
    act_setup = QAction("Set up Nimbus", menu)
    act_setup.triggered.connect(lambda: (bring_to_front(view), bridge.openWizard.emit("")))
    act_settings = QAction("Settings", menu)
    act_settings.triggered.connect(lambda: (bring_to_front(view), bridge.openSettings.emit("")))
    act_quit = QAction("Quit Nimbus", menu)
    act_quit.triggered.connect(app.quit)
    for a in (act_show, act_setup, act_settings, act_quit):
        menu.addAction(a)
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
