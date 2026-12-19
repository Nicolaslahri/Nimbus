"""Offscreen render of the Talkback settings page and the speaking wave (PySide6 only; skipped without it)."""
import json
import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QObject, QUrl, QMetaObject, Q_ARG
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # pragma: no cover
    HAVE_QT = False

SHELL = Path(__file__).resolve().parent.parent / "shell"

# A stand-in for the host (shell.qml / windows/bar.qml): every property the panel and wave read.
HOST = r'''
import QtQuick
Item {
    id: host
    width: 520; height: 640
    property string sent: ""
    property int saves: 0
    QtObject {
        id: ui
        objectName: "ui"
        readonly property string sans: "Sans"
        readonly property color hairline: "#24ffffff"
        readonly property color cyan: "#83e4fa"
        readonly property color violet: "#bdaaff"
        readonly property color ink: "#f5f5ff"
        readonly property color dim: "#b0b4ce"
        property bool expanded: true
        property bool busy: false
        property bool askConsent: false
        property var confirm: null
        property bool listening: false
        property bool hearing: false
        property bool transcribing: false
        property bool showSettings: true
        property int page: 3
        property real level: 0
        property var models: []
        property var keys: []
        property string model: ""
        property string mode: "drive"
        property bool alwaysOn: false
        property bool askDeletes: false
        property string dockPos: "top"
        property real islandX: -1
        property real islandY: -1
        property string connectMsg: ""
        property string keyMsg: ""
        property bool ttsEnabled: false
        property string ttsVoice: "atlas"
        property real ttsSpeed: 1.0
        property real ttsVolume: 0.9
        property real ttsFormality: 0.5
        property string ttsTest: "Good evening."
        property var ttsVoices: [
            {id: "atlas", name: "Atlas", style: "British male butler", lang: "en", beta: false, note: ""},
            {id: "isla", name: "Isla", style: "British female", lang: "en", beta: false, note: ""},
            {id: "meera", name: "Meera", style: "Hindi female", lang: "hi", beta: true, note: "Needs Devanagari text"}]
        property bool speaking: false
        property real speakLevel: 0.5
        property string ttsPreviewing: ""
        property string ttsMsg: ""
        function ttsConfig() { return {enabled: ttsEnabled, voice: ttsVoice, speed: ttsSpeed, volume: ttsVolume, formality: ttsFormality} }
        function saveSettings() { host.saves++ }
        function toClient(m) { host.sent += JSON.stringify(m) + "\n" }
        function setMode(m) {}
        function setAlwaysOn(v) {}
        function chooseModel(m) {}
    }
    Rectangle { anchors.fill: parent; color: "#0b0c14" }
    TextEdit { id: field }
    AssistantPanel { id: panel; objectName: "panel"; ui: ui; field: field; width: parent.width; y: 10 }
    SignalWave { id: wave; objectName: "wave"; ui: ui; x: 10; y: 560; width: 300; height: 64 }
}
'''


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class TalkbackUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.tmp = Path(os.environ.get("TMPDIR", "/tmp")) / "nimbus_talkback_ui"
        cls.tmp.mkdir(exist_ok=True)
        for f in SHELL.glob("*.qml"):
            (cls.tmp / f.name).write_bytes(f.read_bytes())
        (cls.tmp / "Host.qml").write_text(HOST)

    def setUp(self):
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(str(self.tmp / "Host.qml")))
        self.assertEqual(self.view.status(), QQuickView.Ready, [e.toString() for e in self.view.errors()])
        self.view.resize(520, 640)
        self.view.show()
        self.host = self.view.rootObject()
        self.ui = self.host.findChild(QObject, "ui")
        self.panel = self.host.findChild(QObject, "panel")
        self.wave = self.host.findChild(QObject, "wave")
        self.assertTrue(self.ui and self.panel and self.wave)
        self.app.processEvents()

    def tearDown(self):
        self.view.close()
        self.view.deleteLater()

    def sent(self):
        return [json.loads(s) for s in self.host.property("sent").splitlines()]

    def grab(self):
        self.app.processEvents()
        return self.view.grabWindow()

    def test_talkback_page_renders(self):
        img = self.grab()
        self.assertFalse(img.isNull())
        colours = {img.pixel(x, y) for x in range(0, img.width(), 7) for y in range(0, img.height(), 7)}
        self.assertGreater(len(colours), 8, "page looks blank")
        self.assertGreater(self.panel.property("implicitHeight"), 250)
        img.save(str(self.tmp / "talkback_page.png"))

    def test_toggle_sends_config(self):
        self.ui.setProperty("ttsEnabled", True)
        QMetaObject.invokeMethod(self.panel, "ttsCommit")
        self.app.processEvents()
        msg = [m for m in self.sent() if m["cmd"] == "tts_config"][-1]
        self.assertIs(msg["tts"]["enabled"], True)
        self.assertEqual(msg["tts"]["voice"], "atlas")
        self.assertGreaterEqual(self.host.property("saves"), 1)

    def test_preview_sends_sample_and_second_click_stops(self):
        QMetaObject.invokeMethod(self.panel, "ttsPreview", Q_ARG("QVariant", "isla"))
        self.app.processEvents()
        m = self.sent()[-1]
        self.assertEqual((m["cmd"], m["voice"]), ("tts_preview", "isla"))
        self.assertEqual(m["text"], "Good evening.")
        self.assertEqual(self.ui.property("ttsPreviewing"), "isla")
        QMetaObject.invokeMethod(self.panel, "ttsPreview", Q_ARG("QVariant", "isla"))
        self.assertEqual(self.sent()[-1]["cmd"], "tts_stop")
        self.assertEqual(self.ui.property("ttsPreviewing"), "")

    def test_speaking_wave_paints_warm_and_stops(self):
        wave = self.wave
        self.ui.setProperty("speaking", True)
        self.app.processEvents()
        self.assertTrue(wave.property("talking"))
        import time
        end = time.time() + 1.0
        while time.time() < end:  # the canvas paints on the next frames
            self.app.processEvents()
            time.sleep(0.02)
        img = self.grab()
        warm = 0
        dpr = img.devicePixelRatio() or 1.0  # the grab is in device pixels
        for x in range(0, int(320 * dpr)):
            for y in range(int(556 * dpr), min(img.height(), int(628 * dpr))):
                c = img.pixelColor(x, y)
                if c.red() > 40 and c.red() > c.blue() + 6:
                    warm += 1
        self.assertGreater(warm, 0, "no warm wave pixels while speaking")
        self.ui.setProperty("speaking", False)
        self.app.processEvents()
        self.assertFalse(wave.property("talking"))

    def test_listening_beats_talking(self):
        wave = self.wave
        self.ui.setProperty("speaking", True)
        self.ui.setProperty("listening", True)
        self.app.processEvents()
        self.assertFalse(wave.property("talking"))


if __name__ == "__main__":
    unittest.main()
