"""Shared helper for tests/test_settings_wiring_*.py: one settings page, a mock host `ui`, and the wiring file
(shell/settings_wiring/<name>.js) attached exactly as SettingsAppBody.attach() would. Offscreen Qt only."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.winpaths import file_url  # noqa: E402

try:
    from PySide6.QtCore import QObject, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

import time  # noqa: E402

TEMPLATE = """
import QtQuick
import "%(shell_ui)s"
import "%(wiring)s" as W
Item {
    id: root
    width: 900; height: 1400
    property var sent: []
    property var trigger: null
    property var extra: []
    // the page's own signal, fired from Python: {sig: "profile", args: [...]}
    onTriggerChanged: if (trigger) page[trigger.sig].apply(page, trigger.args)
    QtObject {
        id: ui
        objectName: "ui"
        %(props)s
        function toClient(o) { root.sent = root.sent.concat([o]) }
        function send(t) { root.extra = root.extra.concat([["send", t]]) }
        function copyText(t) { root.extra = root.extra.concat([["copy", t]]) }
        function openFullSettings(s) { root.extra = root.extra.concat([["open", s || ""]]) }
    }
    %(page)s {
        id: page
        objectName: "page"
        anchors.fill: parent
    }
    Component.onCompleted: W.attach(ui, page, Qt%(extra_args)s)
}
"""


def pump(secs: float = 0.2) -> None:
    end = time.time() + secs
    while time.time() < end:
        QGuiApplication.processEvents()
        time.sleep(0.01)


def plain(v):
    return v.toVariant() if hasattr(v, "toVariant") else v


class WiredPage:
    def __init__(self, page: str, wiring: str, props: str = "", extra_args: str = ""):
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        d = tempfile.mkdtemp(prefix="wiring_")
        path = os.path.join(d, "S.qml")
        with open(path, "w") as f:
            f.write(TEMPLATE % dict(shell_ui=file_url(ROOT / "shell" / "ui"), wiring=file_url(ROOT / "shell" / "settings_wiring" / wiring),
                                    page=page, props=props, extra_args=extra_args))
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(path))
        assert not self.view.errors(), [e.toString() for e in self.view.errors()]
        self.root = self.view.rootObject()
        self.view.resize(900, 700)
        self.view.show()
        pump()
        self.ui = self.root.findChild(QObject, "ui")
        self.page = self.root.findChild(QObject, "page")

    def sent(self):
        return plain(self.root.property("sent"))

    def extra(self):
        return plain(self.root.property("extra"))

    def fire(self, sig: str, *args):
        self.root.setProperty("trigger", {"sig": sig, "args": list(args), "n": time.time()})
        pump(0.05)

    def set(self, name: str, value):
        self.ui.setProperty(name, value)
        pump(0.05)

    def get(self, name: str):
        return plain(self.page.property(name))
