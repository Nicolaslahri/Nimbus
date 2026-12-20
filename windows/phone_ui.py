"""Phone access on the Windows bar: the pairing card, the Phone access card and the "a phone is watching your screen"
banner. The Linux shell mounts the same three components (shell/PhonePairCard.qml, PhoneDevices.qml,
PhoneIndicator.qml) inside shell.qml; here they live in two small frameless windows so windows/bar.qml stays as it is:

    cards   top centre, 640 wide, only while a pairing is going on or Phone access is open
    banner  top left, only while a phone is streaming the screen; it has no close button, only Stop

Both are driven by the JSON events nimbusd sends the bar, and answer with {"cmd": "phone", "what": ...} lines.

  daemon -> bar   {"ev": "phone_pair_card", "data": {id, state: waiting|request|approved|denied|expired|closed,
                       url, qr: ["0101..", ...], where, server_fp, expires_ms | expires_in_s, total_s,
                       device: {name, platform, fingerprint}}}
                  {"ev": "phone_devices", "data": {enabled, allow_lan, push, screen_view, max_devices, listening,
                       devices: [{id, name, platform, fingerprint, last_seen, online}]}}
                  {"ev": "phone_indicator", "data": {active, device, since_ms, fps}}
  bar -> daemon   {"cmd": "phone", "what": "pair_start" | "pair_cancel" {id} | "pair_decision" {id, approve}
                       | "revoke" {id} | "revoke_all" | "setting" {key, value} | "stop_screen" | "refresh"}

Nothing here decides anything: it shows what the daemon says and sends the user's answer. If the daemon goes away
(reset()), the banner and cards go with it, so a dead stream never leaves a banner behind or hides a live one.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

WIN = sys.platform == "win32"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".cache") / "nimbus"

PHONE_EVENTS = ("phone_pair_card", "phone_devices", "phone_indicator")
COMPONENTS = ("PhonePairCard.qml", "PhoneDevices.qml", "PhoneIndicator.qml", "NimbusButton.qml")
CARD_W, TOP_GAP, SIDE_GAP = 640, 16, 16

# One host for both windows (mode "cards" or "banner"): the same `ui` surface the Linux shell root offers.
HOST_QML = r"""
import QtQuick
import QtQuick.Layouts

Item {
    id: root
    property string mode: "cards"
    property var phonePair: null
    property var phoneDevices: null
    property var phoneIndicator: null
    property bool showPhone: false
    // Python hands state over as JSON text ("" = none): a Python None would arrive as undefined, not null.
    property string pairJson: ""
    property string devicesJson: ""
    property string indicatorJson: ""
    onPairJsonChanged: phonePair = pairJson === "" ? null : JSON.parse(pairJson)
    onDevicesJsonChanged: phoneDevices = devicesJson === "" ? null : JSON.parse(devicesJson)
    onIndicatorJsonChanged: phoneIndicator = indicatorJson === "" ? null : JSON.parse(indicatorJson)
    readonly property bool expanded: true
    readonly property bool reduceMotion: false
    readonly property real fs: 1.0              // text scale: NimbusButton reads it
    readonly property bool iconFont: Qt.fontFamilies().includes("Material Symbols Rounded")   // NimbusButton asks the root once
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    readonly property string sans: Qt.platform.os === "windows" ? "Segoe UI" : "Rubik"

    signal command(string line)
    signal layoutChanged()

    readonly property bool wanted: mode === "cards" ? (phonePair !== null || showPhone)
                                                    : (phoneIndicator !== null && phoneIndicator.active === true)
    width: mode === "cards" ? 640 : pill.implicitWidth
    height: mode === "cards" ? Math.max(1, column.implicitHeight) : pill.implicitHeight
    onWantedChanged: layoutChanged()

    function phoneCmd(what, extra) { command(JSON.stringify(Object.assign({ cmd: "phone", what: what }, extra || {}))) }
    function phoneDismissPair() { phonePair = null }
    function closePhone() { showPhone = false }

    ColumnLayout {
        id: column
        visible: root.mode === "cards"
        width: 640; spacing: 10
        PhonePairCard { ui: root; visible: root.phonePair !== null }
        PhoneDevices { ui: root; visible: root.showPhone && root.phonePair === null }
    }
    PhoneIndicator { id: pill; ui: root; visible: root.mode === "banner" && root.wanted }
}
"""


def is_phone_line(line: str) -> bool:
    """Cheap test on a raw daemon line, so the bar parses JSON only for the events that are ours."""
    return '"phone_' in line and ('"ev": "phone_' in line or '"ev":"phone_' in line)


def build_qml(dest: Path) -> Path:
    """Copy the shared components next to the host so one import directory holds everything."""
    dest.mkdir(parents=True, exist_ok=True)
    for name in COMPONENTS:
        (dest / name).write_bytes((ROOT / "shell" / name).read_bytes())
    host = dest / "phone_host.qml"
    host.write_text(HOST_QML, encoding="utf-8")
    return host


def _exclude_from_capture(view: QQuickView) -> None:
    """Keep the pairing card (it shows a one-time code) out of screenshots the model sees. Windows 10 2004+."""
    if not WIN:
        return
    import ctypes
    try:
        ctypes.windll.user32.SetWindowDisplayAffinity(int(view.winId()), 0x11)
    except OSError:
        pass


class PhoneUI(QObject):
    """Owns the two windows. Feed it daemon lines with on_line(); it emits `command` lines for the daemon."""

    command = Signal(str)

    def __init__(self, qml_dir: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.host = build_qml(qml_dir or DATA / "qml-phone")
        self.cards = self._make_view("cards")
        self.banner = self._make_view("banner")
        self.ok = self.cards is not None and self.banner is not None
        self._captured: set[int] = set()

    # ---- windows
    def _make_view(self, mode: str):
        view = QQuickView()
        view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                      | (Qt.WindowDoesNotAcceptFocus if mode == "banner" else Qt.Widget))
        view.setColor(Qt.transparent)
        view.setResizeMode(QQuickView.SizeViewToRootObject)
        view.setInitialProperties({"mode": mode})
        view.setSource(QUrl.fromLocalFile(str(self.host)))
        if view.status() == QQuickView.Error:
            for e in view.errors():
                print("phone ui:", e.toString(), file=sys.stderr)
            return None
        root = view.rootObject()
        root.command.connect(self.command)
        root.layoutChanged.connect(lambda m=mode: self._sync(m))
        return view

    def _screen(self):
        app = QGuiApplication.instance()
        return app.primaryScreen().availableGeometry() if app and app.primaryScreen() else None

    def _sync(self, mode: str) -> None:
        view = self.cards if mode == "cards" else self.banner
        if view is None:
            return
        root = view.rootObject()
        if not root.property("wanted"):
            view.hide()
            return
        g = self._screen()
        if g is not None:
            if mode == "cards":
                view.setPosition(g.x() + (g.width() - CARD_W) // 2, g.y() + TOP_GAP + 56)
            else:
                view.setPosition(g.x() + SIDE_GAP, g.y() + TOP_GAP - 2)
        if not view.isVisible():
            view.show()
        if id(view) not in self._captured:
            self._captured.add(id(view))
            if mode == "cards":
                _exclude_from_capture(view)

    # ---- state
    def _set(self, name: str, value) -> None:
        for view in (self.cards, self.banner):
            if view is not None:
                view.rootObject().setProperty(name, value)

    def get(self, name: str):
        """Current value of a host property (tests, and a way to see the state from bar.py)."""
        return self.cards.rootObject().property(name) if self.cards is not None else None

    @Slot(str)
    def on_line(self, line: str) -> bool:
        """Handle one raw line from nimbusd. Returns True when it was a phone event (it is ignored otherwise)."""
        if not is_phone_line(line):
            return False
        try:
            o = json.loads(line)
        except ValueError:
            return False
        ev, d = o.get("ev"), o.get("data")
        if ev == "phone_pair_card":
            if not d or d.get("state") == "closed":
                self._set("pairJson", "")
            else:
                self._set("pairJson", json.dumps(dict(d, recv=int(time.time() * 1000))))
                self._set("showPhone", False)
        elif ev == "phone_devices":
            self._set("devicesJson", json.dumps(d) if d else "")
        elif ev == "phone_indicator":
            self._set("indicatorJson", json.dumps(d) if d and d.get("active") is True else "")
        else:
            return False
        return True

    @Slot()
    def open(self) -> None:
        """Show the Phone access card (the tray menu's "Phone access...")."""
        self._set("showPhone", True)

    @Slot()
    def reset(self) -> None:
        """The daemon is gone: whatever it was showing is not true any more. The screen banner goes first."""
        self._set("indicatorJson", "")
        self._set("pairJson", "")
        self._set("devicesJson", "")
        self._set("showPhone", False)

    def shutdown(self) -> None:
        for view in (self.cards, self.banner):
            if view is not None:
                view.hide()
