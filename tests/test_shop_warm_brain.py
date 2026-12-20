"""The shopping brain stays warm: reused across questions, swapped for a ready spare after 12, never one process per question."""
import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402


class FakeBrain:
    made = 0

    def __init__(self, *a, **k):
        FakeBrain.made += 1
        self.model, self.closed = "m", False

    def alive(self):
        return not self.closed

    def ask(self, msgs):
        return {"ok": True}

    def close(self):
        self.closed = True


class WarmShopBrain(unittest.TestCase):
    def test_one_brain_for_many_questions(self):
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.cfg, d.model = {}, "m"
        d._shop_brain, d._shop_brain_uses, d._shop_brain_lock, d._shop_spare = None, 0, threading.Lock(), None
        FakeBrain.made = 0
        with mock.patch.object(nimbusd, "make_brain", side_effect=lambda *a, **k: FakeBrain()), \
             mock.patch.object(nimbusd.threading, "Thread", side_effect=lambda target, args=(), **k: mock.Mock(start=lambda: target(*args))):
            for _ in range(5):
                d.shop_decide("rules", {"x": 1})
        self.assertEqual(FakeBrain.made, 1)


if __name__ == "__main__":
    unittest.main()
