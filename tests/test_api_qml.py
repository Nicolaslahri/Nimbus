"""The APIs settings page loads in Qt Quick (offscreen) and matches the shared components. Skipped without PySide6."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

try:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
except ImportError:  # pragma: no cover
    QQuickView = None

SHELL = Path(__file__).resolve().parent.parent / "shell"
HARNESS = """
import QtQuick
import QtQuick.Layouts
Rectangle {
    width: 600; height: 600
    QtObject {
        id: ui
        property string sans: "sans"; property color cyan: "#83e4fa"; property color violet: "#bdaaff"
        property color ink: "#f5f5ff"; property color dim: "#b0b4ce"; property color hairline: "#24ffffff"
        property var apis: [{name: "a", base_url: "https://h", auth: "bearer", has_secret: true, ops: 3, writes: 1}]
        property string apiMsg: ""
        function toClient(m) {}
    }
    ApiPage { objectName: "page"; ui: ui; width: 560; chosen: "a"; authKind: "basic" }
}
"""


@unittest.skipIf(QQuickView is None, "PySide6 is not installed")
class ApiPageLoads(unittest.TestCase):
    def test_loads_without_errors(self):
        app = QGuiApplication.instance() or QGuiApplication([])
        with tempfile.TemporaryDirectory() as d:
            for n in ("ApiPage.qml", "NimbusButton.qml"):
                shutil.copy(SHELL / n, d)
            Path(d, "Harness.qml").write_text(HARNESS, encoding="utf-8")
            v = QQuickView()
            v.setSource(QUrl.fromLocalFile(os.path.join(d, "Harness.qml")))
            self.assertEqual([e.toString() for e in v.errors()], [])
            self.assertIsNotNone(v.rootObject())
            page = v.rootObject().findChild(object, "page")
            self.assertGreater(page.property("implicitHeight"), 100)
            self.assertIs(page.property("adding"), False)
            del v, app


if __name__ == "__main__":
    unittest.main()
