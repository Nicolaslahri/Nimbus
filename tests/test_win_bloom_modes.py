"""The Modes and Notices of the bloom in the Windows host (windows/bar.qml offscreen, mock bridge): the same daemon events become the
same pills and toasts. Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_win_bloom_modes"""
import sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import win_bloom_harness as W


class WinModes(W.Host):
    def settle(self, frames=20):
        for _ in range(frames):
            W.QMetaObject.invokeMethod(self.stage(), "step", W.Qt.DirectConnection, W.Q_ARG("QVariant", 1 / 30))
            W.spin(8)
        W.spin(300)

    def beat(self):
        return self.stage().property("beatId")

    def test_dictation_focus_and_a_toast_reach_the_stage(self):
        self.bridge.feed("dictation", {"active": True, "last": "send it to Maya", "app": "Notes"})
        self.settle()
        self.assertEqual(self.beat(), "dictation")
        self.bridge.feed("dictation", {"active": False, "last": ""})
        self.bridge.feed("card", {"type": "timer", "id": "f1", "label": "Deep work", "ends": time.time() + 600, "total": 1500, "focus": True})
        self.settle()
        self.assertEqual(self.beat(), "focus-session")
        self.root.setProperty("card", None)
        self.bridge.feed("usage_alert", {"text": "Usage limit is close"})
        self.settle()
        self.assertEqual(self.js("root.bloomStageForTests().modesObj.current.text")[0], "Usage limit is close")

    def test_the_bridge_is_a_toast_after_it_stays_down_not_the_old_card(self):
        src = (Path(__file__).resolve().parent.parent / "windows" / "bar.qml").read_text(encoding="utf-8")
        self.assertIn("conn: null", src[src.index("ConnectionNotice {"):][:700])
        self.js("root.bloomStageForTests().modesObj.bridgeDelayMs = 1500")
        self.bridge.feed("conn", {"state": "reconnecting", "detail": "Browser bridge", "fix": {"id": "reconnect_browser", "label": "Reconnect browser"}})
        W.spin(100)
        self.assertNotEqual(self.js("root.bloomStageForTests().modesObj.current ? root.bloomStageForTests().modesObj.current.text : ''")[0], "Browser disconnected")
        W.spin(1700)
        self.assertEqual(self.js("root.bloomStageForTests().modesObj.current.text")[0], "Browser disconnected")
        self.assertEqual(self.js("root.bloomStageForTests().modesObj.current.action")[0], "Reconnect")
        self.bridge.feed("conn", {"state": "ok"})
        self.settle()
        self.assertNotEqual(self.js("root.bloomStageForTests().modesObj.current ? root.bloomStageForTests().modesObj.current.text : ''")[0], "Browser disconnected")

    def test_take_over_ring_follows_the_steps(self):
        self.bridge.feed("step", {"id": "s1", "label": "Click Export", "icon": "ads_click"})
        self.root.setProperty("busy", True)
        self.settle(8)
        self.assertTrue(self.js("root.bloomStageForTests().modesObj.hot")[0])
        self.bridge.feed("step_wait", {"id": "s2", "label": "Click Export", "points": []})
        self.settle()
        self.assertEqual(self.beat(), "your-turn")


if __name__ == "__main__":
    unittest.main()
