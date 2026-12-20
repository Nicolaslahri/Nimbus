"""Offscreen render of Settings > Voice (ui/VoicePage.qml + shell/VoiceBridge.qml) and the speaking wave.

PySide6 only; skipped without it. The page is fed what voice/talkback/page.py really describes for a few machines
(nothing installed, Kokoro installed but not downloaded, eSpeak present), so the engine list, the voice list, the
download button and the "can't speak yet" warning are checked against the daemon's own output."""
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QObject, QUrl, QMetaObject, Q_ARG, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # pragma: no cover
    HAVE_QT = False

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice.talkback import page as tb_page  # noqa: E402
from voice.talkback import system  # noqa: E402

SHELL = ROOT / "shell"

# A stand-in for the host (shell.qml / windows/bar.qml): the properties and functions VoiceBridge and the wave read.
HOST = r'''
import QtQuick
import "file:%(shell)s"
import "file:%(ui)s"
Item {
    id: host
    width: 700; height: 760
    property string sent: ""
    QtObject {
        id: ui
        objectName: "ui"
        property var ttsInfo: null
        property string ttsMsg: ""
        property string ttsPreviewing: ""
        property bool speaking: false
        property bool readAnswers: false
        property real speakLevel: 0.5
        property bool listening: false
        property bool hearing: false
        property bool busy: false
        property bool hc: false
        function toClient(m) { host.sent += JSON.stringify(m) + "\n" }
    }
    Rectangle { anchors.fill: parent; color: "#0b0c14" }
    VoiceBridge { id: vb; objectName: "vb"; ui: ui }
    VoicePage {
        id: page
        objectName: "page"
        x: 10; y: 10; width: 680; height: 600
        embedded: %(embedded)s
        Component.onCompleted: vb.attach(page)
    }
    SignalWave { id: wave; objectName: "wave"; ui: ui; x: 10; y: 640; width: 300; height: 64 }
}
'''


def machine(kokoro=(False, False), kinds=(), voices=None, hub=True, pocket=False):
    """The page's `tts` event for a computer that has exactly these things."""
    state = {"installed": kokoro[0], "downloaded": kokoro[1], "hub": hub}
    with mock.patch.object(tb_page, "kokoro_state", return_value=state), \
            mock.patch.object(system, "available_kinds", return_value=list(kinds)), \
            mock.patch.object(system, "voice_names", side_effect=lambda k: list((voices or {}).get(k, []))), \
            mock.patch.object(tb_page, "_has", side_effect=lambda m: pocket if m == "pocket_tts" else hub):
        return json.loads(json.dumps(tb_page.describe({})))


def prop(o, name):
    try:
        return o.property(name)
    except RuntimeError:        # a property of a type PySide cannot convert (an accessibility role): not one we look for
        return None


def children(root):
    out, todo, seen = [], [root], set()
    while todo:
        o = todo.pop()
        if id(o) in seen:
            continue
        seen.add(id(o))
        out.append(o)
        todo.extend(o.children())
        if hasattr(o, "childItems"):
            todo.extend(o.childItems())
    return out


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class VoicePageUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.tmp = Path(os.environ.get("TMPDIR", "/tmp")) / "nimbus_talkback_ui"
        cls.tmp.mkdir(exist_ok=True)

    def open(self, info, embedded=True):
        host = HOST % {"shell": SHELL.as_posix(), "ui": (SHELL / "ui").as_posix(), "embedded": "true" if embedded else "false"}
        src = self.tmp / "Host.qml"
        src.write_text(host)
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(str(src)))
        self.assertEqual(self.view.status(), QQuickView.Ready, [e.toString() for e in self.view.errors()])
        self.view.resize(700, 760)
        self.view.show()
        self.host = self.view.rootObject()
        self.ui = self.host.findChild(QObject, "ui")
        self.page = self.host.findChild(QObject, "page")
        self.wave = self.host.findChild(QObject, "wave")
        self.assertTrue(self.ui and self.page and self.wave)
        if info is not None:
            self.ui.setProperty("ttsInfo", info)
        self.pump()

    def pump(self, secs=0.0):
        end = time.time() + secs
        self.app.processEvents()
        while time.time() < end:
            self.app.processEvents()
            time.sleep(0.02)

    def tearDown(self):
        v = getattr(self, "view", None)
        if v:
            v.close()
            v.deleteLater()

    def sent(self):
        return [json.loads(s) for s in self.host.property("sent").splitlines()]

    def titles(self):
        """Visible title labels in the page (role "title"): the heading that the window already draws."""
        return [o for o in children(self.page) if prop(o, "role") == "title" and prop(o, "visible") and prop(o, "text") == "Voice"]

    def texts(self):
        return [str(prop(o, "text")) for o in children(self.page) if prop(o, "visible") and isinstance(prop(o, "text"), str) and prop(o, "text")]

    # -- what the page shows for each machine

    def test_nothing_installed_warns_and_lists_no_voice(self):
        self.open(machine())
        self.assertTrue(self.page.property("noEngine"))
        self.assertEqual(self.page.property("active"), "")
        self.assertEqual(len(self.page.property("voices")), 0)
        shown = " ".join(self.texts())
        self.assertIn("can't speak yet", shown)
        self.assertIn("pip install kokoro", shown)               # the hint names what is missing
        self.assertNotIn("Download voices", shown)               # nothing to download until Kokoro itself is installed

    def test_kokoro_not_downloaded_offers_download_not_warning(self):
        self.open(machine(kokoro=(True, False)))
        self.assertFalse(self.page.property("noEngine"))
        self.assertTrue(self.page.property("needsDownload"))
        shown = " ".join(self.texts())
        self.assertNotIn("can't speak yet", shown)
        self.assertIn("Download voices (~350 MB)", shown)
        names = [v["name"] for v in self.page.property("voices")] if hasattr(self.page.property("voices"), "toVariant") else None
        if names is not None:
            self.assertIn("Atlas", names)
        QMetaObject.invokeMethod(self.page, "ttsDownload")
        self.pump()
        self.assertEqual(self.sent()[-1], {"cmd": "tts_download"})

    def test_download_progress_shows_percent_and_hides_button(self):
        info = machine(kokoro=(True, False))
        info["download"] = {**info["download"], "state": "running", "percent": 42, "stage": "Downloading voice engine"}
        self.open(info)
        shown = " ".join(self.texts())
        self.assertIn("42%", shown)
        self.assertNotIn("Download voices (~350 MB)", shown)

    def test_download_error_offers_retry(self):
        info = machine(kokoro=(True, False))
        info["download"] = {**info["download"], "state": "error", "error": "no network"}
        self.open(info)
        shown = " ".join(self.texts())
        self.assertIn("no network", shown)
        self.assertIn("Try again", shown)

    def test_espeak_is_listed_and_speaks_so_no_warning(self):
        self.open(machine(kinds=["espeak"], voices={"espeak": ["en-gb", "en-us", "hi"]}))
        self.assertFalse(self.page.property("noEngine"))
        self.assertEqual(self.page.property("active"), "system")
        engines = [e["id"] for e in self.page.property("engines")]
        self.assertEqual(engines[:4], ["auto", "kokoro", "pocket", "system"])
        voices = [v["id"] for v in self.page.property("voices")]
        self.assertEqual(voices, ["en-gb", "en-us", "hi"])
        self.assertNotIn("can't speak yet", " ".join(self.texts()))
        QMetaObject.invokeMethod(self.page, "ttsPreview")        # Preview speaks a sample
        self.pump()
        m = self.sent()[-1]
        self.assertEqual(m["cmd"], "tts_preview")
        self.assertTrue(m["text"])
        self.assertEqual(self.ui.property("ttsPreviewing"), "en-gb")

    def test_kokoro_voices_are_the_talkback_voices(self):
        self.open(machine(kokoro=(True, True)))
        self.assertEqual(self.page.property("active"), "kokoro")
        ids = [v["id"] for v in self.page.property("voices")]
        self.assertEqual(ids, ["atlas", "sterling", "isla", "aria", "meera", "arjun"])

    # -- the heading

    def test_embedded_page_has_no_second_voice_heading(self):
        self.open(machine(kokoro=(True, True)), embedded=True)
        self.assertEqual(self.titles(), [])

    def test_standalone_page_keeps_its_heading(self):
        self.open(machine(kokoro=(True, True)), embedded=False)
        self.assertEqual(len(self.titles()), 1)

    # -- changes go to the daemon

    def test_replies_toggle_and_speed_go_to_talkback(self):
        self.open(machine(kokoro=(True, True)))
        QMetaObject.invokeMethod(self.page, "ttsSet", Q_ARG("QVariant", {"replies": True}))
        self.pump()
        self.assertEqual(self.sent()[-1], {"cmd": "tts_set", "changes": {"replies": True}})
        for r in (1.1, 1.2, 1.3):                                    # a slider drag: one command with the last value
            QMetaObject.invokeMethod(self.page, "ttsSet", Q_ARG("QVariant", {"rate": r}))
        self.pump(0.4)
        sets = [m for m in self.sent() if m["cmd"] == "tts_set" and "rate" in m["changes"]]
        self.assertEqual(len(sets), 1)
        self.assertAlmostEqual(sets[0]["changes"]["rate"], 1.3)

    def test_page_shows_what_the_daemon_reports(self):
        info = machine(kokoro=(True, True))
        info.update(replies=True, rate=1.4, voice="isla")
        self.open(info)
        self.assertTrue(self.page.property("replies"))
        self.assertAlmostEqual(self.page.property("rate"), 1.4)
        self.assertEqual(self.page.property("voice"), "isla")

    def test_read_aloud_uses_the_accessibility_setting(self):
        self.open(machine(kokoro=(True, True)))
        QMetaObject.invokeMethod(self.page, "ttsSet", Q_ARG("QVariant", {"readAloud": True}))
        self.pump()
        self.assertEqual(self.sent()[-1], {"cmd": "a11y", "op": "autoread", "on": True})
        self.assertFalse([m for m in self.sent() if m["cmd"] == "tts_set"])

    def test_asks_the_daemon_for_the_state_when_it_opens(self):
        self.open(None)
        self.assertEqual(self.sent()[0], {"cmd": "tts_get"})
        self.assertTrue(self.page.property("loading"))

    def test_page_renders(self):
        self.open(machine(kokoro=(True, True)))
        img = self.view.grabWindow()
        self.assertFalse(img.isNull())
        colours = {img.pixel(x, y) for x in range(0, img.width(), 7) for y in range(0, img.height(), 7)}
        self.assertGreater(len(colours), 8, "page looks blank")
        img.save(str(self.tmp / "voice_page.png"))

    # -- the speaking wave (unchanged behaviour: warm while Nimbus talks, listening wins)

    def test_speaking_wave_paints_warm_and_stops(self):
        self.open(None)
        self.ui.setProperty("speaking", True)
        self.pump()
        self.assertTrue(self.wave.property("talking"))
        self.pump(1.0)
        img = self.view.grabWindow()
        warm = 0
        dpr = img.devicePixelRatio() or 1.0
        for x in range(0, int(320 * dpr)):
            for y in range(int(636 * dpr), min(img.height(), int(708 * dpr))):
                c = img.pixelColor(x, y)
                if c.red() > 40 and c.red() > c.blue() + 6:
                    warm += 1
        self.assertGreater(warm, 0, "no warm wave pixels while speaking")
        self.ui.setProperty("speaking", False)
        self.pump()
        self.assertFalse(self.wave.property("talking"))

    def test_listening_beats_talking(self):
        self.open(None)
        self.ui.setProperty("speaking", True)
        self.ui.setProperty("listening", True)
        self.pump()
        self.assertFalse(self.wave.property("talking"))


if __name__ == "__main__":
    unittest.main()
