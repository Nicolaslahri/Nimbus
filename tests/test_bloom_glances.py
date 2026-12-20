"""Exercise the shared stage through the real Windows QML host with a mock bridge."""
import json
import time

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from tests import win_bloom_harness as W


class Glances(W.Host):
    def click(self, offset=0):
        point = self.stage().property("orbCenter").toPoint()
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, point + QPoint(0, offset))
        W.spin(420)

    def test_timer_details_toggle_and_hit_mask(self):
        self.bridge.feed("card", dict(type="timer", id="t", label="Tea", ends=time.time()+230, total=300))
        W.spin(420)
        stage = self.stage()
        self.assertTrue(stage.property("compact"))
        self.assertEqual(len(json.loads(stage.property("hitRects"))), 1)
        self.click()
        self.assertTrue(stage.property("details"))
        self.assertEqual(len(json.loads(stage.property("hitRects"))), 2)
        self.click()
        self.assertTrue(stage.property("compact"))
        self.assertEqual(len(json.loads(stage.property("hitRects"))), 1)

    def test_media_transport_and_updates(self):
        song = dict(type="media", title="Example", playing=True, len=245, pos=20)
        self.bridge.feed("card", song)
        W.spin(450)
        self.click(round(self.stage().property("orbD") * .184))
        self.assertIn(dict(cmd="card", what="media", arg="toggle"), self.bridge.sent)
        self.assertTrue(self.stage().property("compact"))
        self.click()
        self.bridge.feed("card", dict(song, playing=False, quiet=True))
        W.spin(80)
        self.assertTrue(self.stage().property("details"))
        self.bridge.feed("card", dict(type="calc", expr="2 + 2", result="4"))
        W.spin(80)
        self.assertTrue(self.stage().property("compact"))

    def test_full_precision_and_priority(self):
        value = "123456789012345678901234567890.123456789"
        self.bridge.feed("card", dict(type="calc", expr="large", result=value))
        W.spin(420)
        self.assertTrue(self.stage().property("compact"))
        self.assertEqual(self.js('root.bloomStageForTests().actByName("Copy").d.text')[0], value)
        self.bridge.feed("confirm", dict(id="c1", summary="Delete both clips?", countdown_s=60))
        W.spin(200)
        self.assertFalse(self.stage().property("compact"))
        self.assertTrue(self.js('root.bloomStageForTests().pillItem.shown')[0])

    def test_alarms_and_long_replies_stay_visible(self):
        for payload in [dict(type="ring", kind="timer", label="Tea"),
                        dict(type="answer", text="Here is an answer with more detail.")]:
            self.bridge.feed("card", payload)
            W.spin(200)
            self.assertFalse(self.stage().property("compact"))
            self.assertTrue(self.js('root.bloomStageForTests().pillItem.shown')[0])
