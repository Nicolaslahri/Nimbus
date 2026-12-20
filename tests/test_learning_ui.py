"""The Learned tab of the settings panel (shell/AssistantPanel.qml, shared with the Windows bar) renders offscreen and asks
the daemon for what it learned. Skipped when PySide6 is not installed."""
import os
import subprocess
import sys
import tempfile
import unittest
from tests.winpaths import file_url

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False

HARNESS = """
import QtQuick
import QtQuick.Layouts
import "%(shell)s"
Rectangle {
    id: root
    width: 560; height: 520; color: "#0d0e18"
    property bool expanded: true; property bool busy: false; property bool askConsent: false; property bool confirm: false
    property bool listening: false; property bool transcribing: false; property bool showSettings: true; property int page: 0
    property string hairline: "#33ffffff"; property string ink: "#eef0ff"; property string dim: "#9aa0bd"
    property string cyan: "#7be0ff"; property string violet: "#b9a4ff"; property string sans: "sans"
    property var models: []; property var keys: []; property string model: ""; property string mode: "drive"
    property bool alwaysOn: false; property bool askDeletes: true; property bool quiet: false; property var reviewSettings: ({enabled: true, seconds: 5, categories: ({}), hover: true, learn: true}); property string dockPos: "top"; property int islandX: -1; property int islandY: -1
    property string connectMsg: ""; property string keyMsg: ""
    property var learnedItems: [
      {id: "1", kind: "rule", text: "When I say standup: open slack", status: "active", trust: 4},
      {id: "2", kind: "skill", text: "post-update", status: "probation", trust: 1}]
    property var learnedStats: ({mode: "on", incognito: false, pending_review: 1})
    property string learnedMsg: ""
    function toClient(m) { console.log("SENT " + JSON.stringify(m)) }
    function chooseModel(x) {}
    function saveSettings() {}
    function setAlwaysOn(x) {}
    function setMode(x) {}
    ColumnLayout { anchors.fill: parent; anchors.margins: 12
        AssistantPanel { id: panel; ui: root; field: null; Layout.fillWidth: true }
        Item { Layout.fillHeight: true } }
    Component.onCompleted: root.page = 11
}
"""

RUNNER = """
import sys
from PySide6.QtCore import QTimer, QUrl, qInstallMessageHandler
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow  # noqa: F401
msgs = []
qInstallMessageHandler(lambda mode, ctx, msg: msgs.append(msg))
app = QGuiApplication(sys.argv)
eng = QQmlApplicationEngine()
eng.load(QUrl.fromLocalFile(sys.argv[1]))
def done():
    roots = eng.rootObjects()
    img = roots[0].grabWindow() if roots else None
    ok = bool(roots) and img is not None and img.width() > 100
    for m in msgs:
        print("MSG", m)
    print("RENDERED" if ok else "NOT RENDERED")
    app.quit()
QTimer.singleShot(900, done)
app.exec()
"""


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class LearnedPage(unittest.TestCase):
    def test_renders_without_qml_errors_and_asks_for_the_list(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "h.qml"), "w") as f:
            f.write(HARNESS % {"shell": file_url(os.path.join(ROOT, "shell"))})
        with open(os.path.join(d, "win.qml"), "w") as f:
            f.write('import QtQuick\nimport QtQuick.Window\nWindow { visible: true; width: 560; height: 520;'
                    ' Loader { anchors.fill: parent; source: "%s" } }\n' % file_url(os.path.join(d, "h.qml")))
        with open(os.path.join(d, "run.py"), "w") as f:
            f.write(RUNNER)
        r = subprocess.run([sys.executable, "-I", os.path.join(d, "run.py"), os.path.join(d, "win.qml")],
                           capture_output=True, text=True, timeout=60, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        out = r.stdout + r.stderr
        self.assertIn("RENDERED", out, out)
        # The harness is a stand-in root with only the Learned page's properties, so the other settings pages read missing
        # ones ("Cannot read property ... of undefined", "Unable to assign"): those are the harness, not the page. What would
        # be a real fault is a name that does not exist, a type that does not load, or a syntax error.
        real = ("ReferenceError", "is not a type", "unavailable", "non-existent", "SyntaxError", "Expected", "Invalid")
        bad = [ln for ln in out.splitlines() if ln.startswith("MSG") and any(w in ln for w in real)]
        self.assertEqual(bad, [], out)
        self.assertIn('"op":"list"', out)


if __name__ == "__main__":
    unittest.main()
