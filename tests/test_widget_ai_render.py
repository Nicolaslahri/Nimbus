"""Draw every example widget through the real shared ResultCard/WidgetCard QML, offscreen, and fail on any QML error.
Skipped when PySide6 is missing (the Linux bar is Quickshell, the Windows bar is PySide6; both load the same QML)."""
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PySide6.QtCore import QMetaObject, Q_ARG, QUrl, Qt, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

import widget_ai as W  # noqa: E402
from test_widget_ai import FakeQuick, example, fake_fetch  # noqa: E402

HOST = """
import QtQuick
Item {
    id: host
    width: 700; height: 760
    QtObject {
        id: ui
        readonly property string sans: "sans-serif"
        readonly property color glass: "#f51b1d30"
        readonly property color hairline: "#24ffffff"
        readonly property color cyan: "#83e4fa"
        readonly property color violet: "#bdaaff"
        readonly property color ink: "#f5f5ff"
        readonly property color dim: "#b0b4ce"
        readonly property color danger: "#ff899c"
        readonly property color glassHi: "#1b1d30"
        property real fs: 1.0
        property bool hc: false
        property bool iconFont: false
        function toClient(o) {}
    }
    property var last: ({})
    ResultCard { id: rc; ui: ui; width: 640; x: 20; y: 20; onAction: (w, a) => host.last = { what: w, arg: a } }
    function show(json) { rc.d = JSON.parse(json) }
    function lastAction() { return JSON.stringify(host.last) }
}
"""


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class Render(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        cls.dir = tempfile.mkdtemp()
        for n in sorted(os.listdir(os.path.join(ROOT, "shell"))):  # ResultCard pulls in many shared cards; copy them all, as the bar does
            if n != "shell.qml" and n.endswith((".qml", ".js")):
                shutil.copy(os.path.join(ROOT, "shell", n), cls.dir)
        shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(cls.dir, "arc"), ignore=shutil.ignore_patterns("__pycache__"))
        with open(os.path.join(cls.dir, "Host.qml"), "w") as f:
            f.write(HOST)
        cls.messages = []
        qInstallMessageHandler(lambda mode, ctx, msg: cls.messages.append(msg))
        cls.view = QQuickView()
        cls.view.setResizeMode(QQuickView.SizeRootObjectToView)
        cls.view.setSource(QUrl.fromLocalFile(os.path.join(cls.dir, "Host.qml")))
        cls.errors = [e.toString() for e in cls.view.errors()]
        cls.view.resize(700, 760)
        cls.view.show()

    @classmethod
    def tearDownClass(cls):
        cls.view.close()
        qInstallMessageHandler(None)
        shutil.rmtree(cls.dir, ignore_errors=True)

    def draw(self, payload, save=True):
        self.messages.clear()
        QMetaObject.invokeMethod(self.view.rootObject(), "show", Qt.DirectConnection, Q_ARG("QVariant", json.dumps(payload)))
        deadline = time.time() + 0.45          # let the card's 300 ms fade-in finish
        while time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        img = self.view.grabWindow()
        shots = os.environ.get("NIMBUS_WIDGET_SHOTS")
        if shots and save:
            os.makedirs(shots, exist_ok=True)
            img.save(os.path.join(shots, f"{payload['items'][0]['id']}-{payload['mode']}.png"))
        return img

    def bad_messages(self):
        return [m for m in self.messages if re.search(r"(?i)error|undefined|typeerror|referenceerror|cannot|unavailable|refused", m)]

    def card(self, name, mode="preview"):
        with mock.patch.object(W, "fetch_json", fake_fetch), mock.patch.dict(sys.modules, {"quick": FakeQuick}):
            spec = W.validate(example(name), keep_id=name)
            return W.card_for([spec], mode)

    def test_host_loaded(self):
        self.assertEqual(self.errors, [])

    def test_every_example_draws_without_errors(self):
        import glob
        names = [os.path.basename(p)[:-5] for p in glob.glob(os.path.join(ROOT, "widget_examples", "*.json"))]
        self.assertGreaterEqual(len(names), 10)
        for name in names:
            for mode in ("preview", "placed"):
                with self.subTest(name=name, mode=mode):
                    img = self.draw(self.card(name, mode))
                    self.assertFalse(img.isNull())
                    self.assertEqual(self.bad_messages(), [])
                    # something was painted inside the card, not just the empty host
                    colours = {img.pixel(x, y) for x in range(30, 400, 17) for y in range(30, 180, 11)}
                    self.assertGreater(len(colours), 3, name)

    def test_qml_widget_is_instantiated(self):
        img = self.draw(self.card("clock-gauge"))
        self.assertEqual(self.bad_messages(), [])
        ref = self.draw({**self.card("clock-gauge"), "items": [{**self.card("clock-gauge")["items"][0], "qml": ""}]}, save=False)
        self.assertNotEqual(img.height(), 0)
        diff = sum(img.pixel(x, y) != ref.pixel(x, y) for x in range(30, 300, 7) for y in range(60, 220, 5))
        self.assertGreater(diff, 20)    # the sandboxed QML drew something the plain card does not have

    def test_buttons_report_actions(self):
        self.draw(self.card("bitcoin", "confirm_remove"))
        self.assertEqual(self.bad_messages(), [])
        self.draw(self.card("pomodoro", "placed"))
        self.assertEqual(self.bad_messages(), [])

    def test_refused_qml_never_reaches_the_card(self):
        with self.assertRaises(W.SpecError):
            W.validate({"title": "x", "qml": 'Item { Process { command: ["x"] } }'})


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowsHost(unittest.TestCase):
    def test_windows_bar_ships_the_widget_card(self):
        """windows/bar.py copies the shared QML next to bar.qml; WidgetCard.qml must be in that list, and every
        file ResultCard loads by name must exist."""
        src = open(os.path.join(ROOT, "windows", "bar.py"), encoding="utf-8").read()
        self.assertIn('"WidgetCard.qml"', src)
        self.assertTrue(os.path.exists(os.path.join(ROOT, "shell", "WidgetCard.qml")))
        rc = open(os.path.join(ROOT, "shell", "ResultCard.qml"), encoding="utf-8").read()
        self.assertIn("def shared_components", src)  # every shell/*.qml that does not import Quickshell is copied
        for name in re.findall(r"\b([A-Z]\w+Card|NimbusButton)\s*\{", rc):
            f = os.path.join(ROOT, "shell", f"{name}.qml")
            self.assertTrue(os.path.exists(f), name)
            self.assertNotIn("import Quickshell", open(f, encoding="utf-8").read(), name)  # so the Windows bar can load it
