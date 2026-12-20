"""The Premiere companion panel, mounted: PremiereHost shows it only for an active `premiere_ui` event, hides it when the daemon
says Premiere is not active, and its buttons send the daemon commands premiere_panel.py reads. Both hosts mount it.
Offscreen Qt only: no real window, no Premiere.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_premiere_panel_qml
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

try:
    from PySide6.QtCore import QMetaObject, Qt, QPoint, Q_ARG
    from PySide6.QtTest import QTest
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

from tests.test_settings_entry import Scene, pump, walk  # noqa: E402  (offscreen scene helpers)

HOST = """
import QtQuick
import QtQuick.Layouts
import "%(shell_ui)s"
Item {
    width: 520; height: 640
    QtObject {
        id: ui
        objectName: "ui"
        property string sent: ""
        property string said: ""
        property string sans: "sans-serif"
        property real fs: 1
        property bool hc: false
        function toClient(o) { sent += JSON.stringify(o) + "\n" }
        function send(t) { said += t + "\n" }
    }
    ColumnLayout {
        anchors.fill: parent
        PremiereHost { id: host; objectName: "host"; ui: ui }
    }
    function feed(ev, json) { host.handles(ev) && host.onEvent(ev, JSON.parse(json)) }
    function fire(name, a, b, c) { host.panel[name](a, b, c) }
}
"""

ACTIVE = {"active": True, "bridge": "connected", "project": "Spring ad.prproj",
          "sequence": {"name": "Main cut", "fps": 25.0, "dur": 90.0}, "playhead": 12.5,
          "ops": [{"id": "p1", "label": "Cut the silences", "status": "proposed", "range": [10, 30]},
                  {"id": "h5", "label": "Add captions", "status": "applied"}],
          "markers": [{"t": 3.0, "label": "Hook"}], "prompts": [], "error": "", "loading": False}


def clicks(s, text):
    """Click the visible item whose text is `text` with a real mouse event."""
    it = next(i for i in walk(s.root) if i.property("text") == text and i.isVisible() and i.width() > 0)
    p = it.mapToScene(it.boundingRect().center())
    QTest.mouseClick(s.view, Qt.LeftButton, Qt.NoModifier, QPoint(int(p.x()), int(p.y())))
    pump(0.1)


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Mounted(unittest.TestCase):
    def feed(self, s, data):
        QMetaObject.invokeMethod(s.root, "feed", Q_ARG("QVariant", "premiere_ui"), Q_ARG("QVariant", json.dumps(data)))
        pump(0.15)

    def sent(self, s):
        return [json.loads(x) for x in s.find("ui").property("sent").splitlines()]

    def test_hidden_until_the_daemon_says_premiere_is_active(self):
        s = Scene(HOST)
        host = s.find("host")
        self.assertFalse(host.isVisible())
        self.assertEqual(host.property("height"), 0)
        self.feed(s, ACTIVE)
        self.assertTrue(host.isVisible())
        shown = s.shown_texts()
        self.assertIn("Spring ad.prproj", shown)
        self.assertIn("Cut the silences", shown)
        self.assertIn("Add captions", shown)
        self.assertTrue(any("Main cut" in t and "at 0:13" in t for t in shown), shown)   # sequence + playhead
        self.feed(s, {"active": False})
        self.assertFalse(host.isVisible())
        self.assertEqual(host.property("height"), 0)

    def test_other_events_are_not_taken(self):
        s = Scene(HOST)
        QMetaObject.invokeMethod(s.root, "feed", Q_ARG("QVariant", "wallet"), Q_ARG("QVariant", "{}"))
        self.assertFalse(s.find("host").isVisible())

    def test_apply_button_sends_the_apply_command(self):
        s = Scene(HOST)
        self.feed(s, ACTIVE)
        clicks(s, "Apply")
        self.assertIn({"cmd": "premiere_panel", "op": "apply", "id": "p1"}, self.sent(s))

    def test_undo_button_sends_the_undo_command(self):
        s = Scene(HOST)
        self.feed(s, ACTIVE)
        clicks(s, "Undo")
        self.assertIn({"cmd": "premiere_panel", "op": "undo", "id": "h5"}, self.sent(s))

    def test_rate_reconnect_and_followup(self):
        s = Scene(HOST)
        self.feed(s, ACTIVE)
        for args in (("rate", "h5", "good", ""), ("reconnect", "", "", "")):
            QMetaObject.invokeMethod(s.root, "fire", Q_ARG("QVariant", args[0]), Q_ARG("QVariant", args[1]),
                                     Q_ARG("QVariant", args[2]), Q_ARG("QVariant", args[3]))
        # signals with different arities: drive them through the real handlers
        QMetaObject.invokeMethod(s.root, "fire", Q_ARG("QVariant", "askFollowup"), Q_ARG("QVariant", "make it tighter"),
                                 Q_ARG("QVariant", ""), Q_ARG("QVariant", ""))
        pump(0.05)
        sent = self.sent(s)
        self.assertIn({"cmd": "premiere_panel", "op": "rate", "id": "h5", "verdict": "good", "note": ""}, sent)
        self.assertIn({"cmd": "premiere_panel", "op": "reconnect"}, sent)
        self.assertEqual(s.find("ui").property("said").splitlines(), ["make it tighter"])

    def test_disconnected_bridge_offers_reconnect_and_blocks_apply(self):
        s = Scene(HOST)
        self.feed(s, dict(ACTIVE, bridge="disconnected"))
        self.assertIn("Premiere is not connected", s.shown_texts())
        clicks(s, "Reconnect")
        self.assertIn({"cmd": "premiere_panel", "op": "reconnect"}, self.sent(s))
        before = len(self.sent(s))
        apply_btn = next(i for i in walk(s.root) if i.property("text") == "Apply" and i.isVisible())
        self.assertFalse(apply_btn.property("enabled"))
        clicks(s, "Apply")
        self.assertEqual(len(self.sent(s)), before, "no edit goes out while Premiere is not connected")


class BothHostsMountIt(unittest.TestCase):
    """shell.qml (Linux) and windows/bar.qml (Windows) cannot load offscreen; check the wiring in their source."""

    def check(self, path):
        src = (ROOT / path).read_text(encoding="utf-8")
        self.assertRegex(src, r"UI\.PremiereHost\s*\{\s*id:\s*premiereHostObj;\s*ui:\s*root;")
        self.assertRegex(src, r"if \(premiereHostObj\.handles\(o\.ev\)\) \{ premiereHostObj\.onEvent\(o\.ev, d\); return \}")
        self.assertRegex(src, r"\[[^\]]*walletCards,[^\]]*premiereHostObj")          # in the hit / mask list

    def test_linux_shell(self):
        self.check("shell/shell.qml")

    def test_windows_bar(self):
        self.check("windows/bar.qml")

    def test_component_is_registered_and_the_event_name_matches_the_daemon(self):
        self.assertIn("PremiereHost 1.0 PremiereHost.qml", (ROOT / "shell/ui/qmldir").read_text(encoding="utf-8"))
        import premiere_panel
        self.assertIn('"%s"' % premiere_panel.EVENT, (ROOT / "shell/ui/PremiereHost.qml").read_text(encoding="utf-8"))
        self.assertIn('cmd: "premiere_panel"', (ROOT / "shell/ui/PremiereHost.qml").read_text(encoding="utf-8"))
        self.assertIn('elif cmd == "premiere_panel"', (ROOT / "nimbusd.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
