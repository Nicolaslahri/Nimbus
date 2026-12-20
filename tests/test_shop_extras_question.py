"""r65: the extras question on the orb's choice pill: numbered, spoken, answered by click or voice; no live Nimbus."""
import threading
import time
import unittest
from unittest import mock

import converse
import nimbusd
from shop import choice as ch
from shop.cart import ExtraLine

EXTRAS = (ExtraLine("Parle-G Biscuits 200 g", 2, 2, 1000), ExtraLine("Curd 400 g", 1, 1, 4500))


class Rig:
    def __init__(self, case):
        self.events = []
        p = mock.patch.object(nimbusd, "emit", self.emit)
        p.start()
        case.addCleanup(p.stop)
        self.d = mock.MagicMock()
        self.conv = converse.Converse({"converse": {"window_secs": 30}}, lambda ev, data: None)
        self.d.converse = self.conv
        self.link = nimbusd.ShopLink(self.d)
        self.ui = nimbusd._ShopUi(self.link, "t1", "local", "Blinkit")
        self.out = {}
        t = threading.Thread(target=lambda: self.out.setdefault("r", self.ui.ask_extras(EXTRAS)), daemon=True)
        t.start()
        self.t = t
        self.wait(lambda: any(e == "choice" for e, _ in self.events) and self.conv.expects is not None)

    def emit(self, ev, data):
        self.events.append((ev, data))
        if ev == "say":
            self.conv.on_say(str(data))

    def wait(self, cond, secs=5):
        t0 = time.time()
        while not cond():
            if time.time() - t0 > secs:
                raise AssertionError("timed out")
            time.sleep(0.01)

    def ev(self, name):
        return [d for e, d in self.events if e == name]

    def result(self):
        self.t.join(5)
        return self.out.get("r")


class ExtrasQuestion(unittest.TestCase):
    def test_numbered_question_on_the_pill_and_spoken(self):
        r = Rig(self)
        c = r.ev("choice")[0]
        self.assertEqual([o["text"] for o in c["options"]], ["1. Remove them", "2. Keep them and order everything", "3. Stop"])
        said = r.ev("say")[0]
        self.assertEqual(said, "Your cart also has: Parle-G Biscuits 200 g x2 (Rs 20), Curd 400 g x1 (Rs 45). "
                               "1, remove them. 2, keep them and order everything. 3, stop. Which one?")
        r.link.pick_click(c["id"], 2)
        self.assertEqual(r.result(), "stop")
        self.assertTrue(r.ev("choice_done"))

    def test_click_remove_and_keep(self):
        for idx, want in ((0, "remove"), (1, "keep")):
            r = Rig(self)
            r.link.pick_click(r.ev("choice")[0]["id"], idx)
            self.assertEqual(r.result(), want)

    def test_voice_answers(self):
        for said, want in (("one", "remove"), ("2", "keep"), ("remove them", "remove"), ("keep them", "keep"), ("stop", "stop"), ("three", "stop")):
            r = Rig(self)
            r.conv.route(said)
            self.assertEqual(r.result(), want, said)

    def test_cancel_command_stops(self):
        r = Rig(self)
        with r.link.cv:
            for cid in list(r.link.picks_open):
                r.link.pick_results[cid] = ch.Reading("cancel")
            r.link.cv.notify_all()
        self.assertEqual(r.result(), "stop")


class ReadAnswer(unittest.TestCase):
    def test_reading(self):
        k = ch.read_extras_answer
        self.assertEqual(k("keep everything").index, 1)
        self.assertEqual(k("remove them please").index, 0)
        self.assertEqual(k("stop").kind, "cancel")
        self.assertEqual(k("blah blah").kind, "unclear")
        self.assertEqual(k("").kind, "unclear")

    def test_ambiguous_or_negated_never_picks(self):
        k = ch.read_extras_answer
        for t in ("don't remove them", "keep them and remove", "yeah everything is fine", "do not keep them"):
            self.assertEqual(k(t).kind, "unclear", t)
        self.assertEqual(k("don't keep them, stop").kind, "cancel")


if __name__ == "__main__":
    unittest.main()
