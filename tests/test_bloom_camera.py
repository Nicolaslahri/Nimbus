"""Round 22 in the real shell/shell.qml (offscreen, Quickshell stubbed): the camera-in-use bead beside the orb (on while a
feature holds the camera, amber when frames go to the cloud, Stop in its capsule, gone when nothing holds it) and the one
"Camera features paused after restart" toast with a single Resume. Windows' bar.qml feeds the same stage the same way (text check).
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_bloom_camera"""
import json, pathlib, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "morph"))
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False
if HAVE:
    import shell_harness as H


def ev(name, data):
    return "root.onClient(JSON.stringify(%s))" % json.dumps({"ev": name, "data": data})


def cam(active=True, level="local", features=("gesture-keys",)):
    return {"active": active, "level": level if active else "off", "features": list(features) if active else [], "purposes": [], "fps": 5, "killed": False}


class CameraText(unittest.TestCase):
    def test_both_hosts_keep_what_the_bead_reads_and_the_stage_draws_it(self):
        for f in ("shell/shell.qml", "windows/bar.qml"):
            src = (ROOT / f).read_text(encoding="utf-8")
            for needle in ("property var camera:", "property real cameraSeen:", "function cameraTitle(", 'root.camera = d; root.cameraSeen = Date.now()'):
                self.assertIn(needle, src, (f, needle))
        stage = (ROOT / "shell/bloom/BloomStage.qml").read_text(encoding="utf-8")
        for needle in ("CameraBead {", "camBead.hitBox", 'modes.act({ "do": "camera_stop" })'):
            self.assertIn(needle, stage, needle)
        self.assertIn('"camera_resume"', (ROOT / "shell/bloom/modes-notices/ModesState.qml").read_text(encoding="utf-8"))


@unittest.skipUnless(HAVE, "PySide6 not installed")
class CameraBeadInTheShell(unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.assertEqual(H.WARNINGS, [])
        self.h.close()

    def settle(self, ms=300, frames=30):
        for _ in range(frames):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(6)
        self.h.pump(ms)

    def bead(self, expr):
        return self.h.run("(function(b){ return %s })(root.bloomStageForTests().camBeadObj)" % expr)

    def sent(self):
        return [json.loads(x) for x in self.h.q("client", "o.writes")]

    def test_hidden_when_nothing_holds_the_camera(self):
        self.settle()
        self.assertFalse(self.bead("b.live"))
        self.assertFalse(self.bead("b.visible"))
        self.assertEqual(self.bead("b.hitBox.width"), 0)

    def test_shows_while_a_feature_holds_the_camera_and_hides_after(self):
        self.h.exec(ev("camera_settings", {"features": [{"id": "gesture-keys", "title": "Gestures"}], "killed": False}))
        self.h.exec(ev("camera", cam()))
        self.settle()
        self.assertTrue(self.bead("b.live"))
        self.assertTrue(self.bead("b.visible"))
        self.assertEqual(self.bead("b.title"), "Gestures")
        self.assertEqual(str(self.bead("String(b.tone)")), "#ff6b81")      # frames stay on this computer
        self.assertGreater(self.bead("b.hitBox.width"), 10)
        bx = self.bead("Math.round(b.hitBox.x)")
        self.assertIn(bx, [r[0] for r in json.loads(self.h.run("root.bloomStageForTests()._rects()"))], "the host's click-through mask covers the bead")
        self.h.exec(ev("camera", cam(active=False)))
        self.settle()
        self.assertFalse(self.bead("b.visible"))
        self.assertEqual(self.bead("b.hitBox.width"), 0)

    def test_goes_quiet_when_the_daemon_stops_repeating_itself(self):
        self.h.exec(ev("camera", cam()))
        self.settle()
        self.assertTrue(self.bead("b.live"))
        self.h.exec("root.cameraSeen = Date.now() - 4000")
        self.h.pump(700)
        self.assertFalse(self.bead("b.live"), "3 s without a repeat: a dead daemon cannot leave the dot on")

    def test_amber_when_frames_go_to_the_cloud(self):
        self.h.exec(ev("camera", cam(level="cloud", features=("look-at-this", "gesture-keys"))))
        self.settle()
        self.assertEqual(str(self.bead("String(b.tone)")), "#ffca89")
        self.assertIn("cloud", self.bead("b.where"))
        self.assertEqual(self.bead("b.title"), "2 features")

    def test_hover_or_click_opens_the_capsule_and_stop_reaches_the_daemon(self):
        self.h.exec(ev("camera", cam()))
        self.settle()
        self.assertFalse(self.bead("b.open"))
        self.h.exec("root.bloomStageForTests().camBeadObj.pinned = true")     # what a click on the dot does
        self.settle(100, 6)
        self.assertTrue(self.bead("b.open"))
        w0 = self.bead("b.hitBox.width")
        self.assertGreater(w0, 100, "the capsule joins the click area while open")
        self.h.exec("root.bloomStageForTests().camBeadObj.stopRequested()")
        self.assertIn({"cmd": "camera", "op": "stop_all"}, self.sent())

    def test_render_is_not_blank_and_the_dot_has_the_right_colour(self):
        self.h.exec(ev("camera", cam()))
        self.settle()
        img = self.h.snap(str(pathlib.Path(self.h.tmp) / "bead.png"))
        cx, cy = self.bead("Math.round(b.bx)"), self.bead("Math.round(b.by)")
        px = img.pixelColor(int(cx * img.devicePixelRatio()), int(cy * img.devicePixelRatio()))
        self.assertGreater(px.red(), 200)
        self.assertLess(px.green(), 170)

    def test_the_paused_toast_has_one_resume_and_it_asks_the_daemon_once(self):
        self.h.exec(ev("camera_paused", {"features": [{"id": "gesture-keys", "title": "Gestures"}, {"id": "presence-pause", "title": "Presence"}]}))
        self.settle(100, 20)
        cur = self.h.run("root.bloomStageForTests().modesObj.current")
        self.assertEqual(cur["text"], "Camera features paused after restart: Gestures, Presence")
        self.assertEqual(cur["action"], "Resume")
        self.h.exec("var m = root.bloomStageForTests().modesObj; root.bloomStageForTests().runAct({ k: m.current.act.k, d: m.current.act.d })")
        self.assertEqual([s for s in self.sent() if s.get("cmd") == "camera"], [{"cmd": "camera", "op": "resume"}])
        self.h.exec(ev("camera_paused", {"features": [{"id": "gesture-keys", "title": "Gestures"}]}))   # the daemon says it again on connect
        self.settle(100, 5)
        self.assertEqual(self.h.run("root.bloomStageForTests().modesObj.history.length"), 1, "one toast, not two")

    def test_nothing_paused_means_no_toast(self):
        self.h.exec(ev("camera_paused", {"features": []}))
        self.settle(100, 5)
        self.assertIsNone(self.h.run("root.bloomStageForTests().modesObj.current"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
