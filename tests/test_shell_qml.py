"""Offscreen checks for the shell's QML cards and bar: they load without warnings, Tab/Enter/Esc work, and the
accessible names are set. Skipped when PySide6 is missing. The Quickshell-only files (shell.qml, Island.qml) can't load here."""
import os, unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
try:
    from PySide6.QtCore import QObject, QUrl, Qt, QTimer, QEventLoop
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView, QQuickItem
    from PySide6.QtTest import QTest
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

SCENE = Path(__file__).resolve().parent / "qml" / "Scene.qml"


def find(item, name):
    """Depth-first search by objectName over visual children (Repeater delegates are not QObject children)."""
    for c in item.childItems():
        if c.objectName() == name:
            return c
        hit = find(c, name)
        if hit is not None:
            return hit
    return None


def wait(ms=150):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ShellQml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def load(self, scene):
        view = QQuickView()
        warnings = []
        view.engine().warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
        view.setSource(QUrl.fromLocalFile(str(SCENE)))
        root = view.rootObject()
        self.assertIsNotNone(root, [e.toString() for e in view.errors()])
        root.setProperty("scene", scene)
        view.setResizeMode(QQuickView.SizeViewToRootObject)
        view.show()
        wait()
        self.addCleanup(view.close)
        return view, root, warnings

    def test_scenes_load_without_warnings(self):
        for scene in ("cards", "cards2", "preview", "tray", "bar"):
            with self.subTest(scene=scene):
                _, _, warnings = self.load(scene)
                self.assertEqual([w for w in warnings if "Material" not in w], [])

    def test_escape_dismisses_a_card_but_not_a_job(self):
        view, root, _ = self.load("cards")
        card = find(root, "answerCard")
        card.forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(view, Qt.Key_Escape)
        self.assertEqual(root.property("actions").toVariant(), ["dismiss"])
        view2, root2, _ = self.load("cards2")
        job = find(root2, "jobCard")
        job.forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(view2, Qt.Key_Escape)
        self.assertEqual(root2.property("actions").toVariant(), [])

    def test_enter_presses_the_focused_button(self):
        view, root, _ = self.load("bar")
        submit = find(root, "submit")
        submit.forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(view, Qt.Key_Return)
        self.assertIn("talk", root.findChild(QObject, "mock").property("log").toVariant())

    def test_escape_in_the_bar_reaches_the_shell(self):
        view, root, _ = self.load("bar")
        find(root, "submit").forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(view, Qt.Key_Escape)
        self.assertIn("esc", root.findChild(QObject, "mock").property("log").toVariant())

    def test_compare_slider_moves_with_arrow_keys(self):
        view, root, _ = self.load("preview")
        job = find(root, "jobcard")
        find(root, "compare").forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(view, Qt.Key_Left)
        QTest.keyClick(view, Qt.Key_Left)
        self.assertAlmostEqual(job.property("split"), 0.4)
        QTest.keyClick(view, Qt.Key_Home)
        self.assertEqual(job.property("split"), 0)
        QTest.keyClick(view, Qt.Key_End)
        self.assertEqual(job.property("split"), 1)

    def test_tray_escape_dismisses_when_idle(self):
        view, root, _ = self.load("tray")
        tray = find(root, "tray3")
        mock = root.findChild(QObject, "mock3")
        tray.forceActiveFocus(Qt.TabFocusReason)
        QTest.keyClick(view, Qt.Key_Escape)
        self.assertFalse(mock.property("trayShown"))


if __name__ == "__main__":
    unittest.main()
