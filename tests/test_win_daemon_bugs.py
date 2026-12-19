"""Regression tests for bugs from a real Windows install's logs."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import desktop  # noqa: E402
import nimbusd  # noqa: E402


class KeyNames(unittest.TestCase):
    def test_split(self):
        self.assertEqual(desktop.split_combo("ctrl+shift+t"), ["ctrl", "shift", "t"])
        self.assertEqual(desktop.split_combo("shift down"), ["shift", "down"])
        self.assertEqual(desktop.split_combo("down shift"), ["shift", "down"])  # the real log input
        self.assertEqual(desktop.split_combo("ctrl, c"), ["ctrl", "c"])
        self.assertEqual(desktop.split_combo(["Ctrl", "C"]), ["ctrl", "c"])
        self.assertEqual(desktop.split_combo("ctrl++"), ["ctrl", "+"])
        self.assertEqual(desktop.split_combo("page down"), ["pagedown"])

    def test_win_keys_down_shift(self):
        h = desktop._WinHands.__new__(desktop._WinHands)
        h.dry, h.esc_at = False, 0
        sent = []
        with mock.patch.object(desktop, "_win_input", lambda *i: sent.extend(i)), \
                mock.patch.object(desktop, "_win_key_item", lambda v, down: (v, down)):
            h.keys("down shift")
        self.assertEqual(sent[0], (0x10, True))  # shift first, then down
        self.assertEqual(sent[1], (0x28, True))


class Points(unittest.TestCase):
    def _screen(self):
        s = desktop.Screen.__new__(desktop.Screen)
        s.iw, s.ih, s.hh, s.hw, s.k, s.x, s.y, s.split = 1000, 500, 500, 1000, 1.0, 0, 0, False
        return s

    def test_str_coords(self):
        self.assertEqual(self._screen().to_layout("10", 20.0), (10, 20))

    def test_garbage_coords(self):
        with self.assertRaises(ValueError):
            self._screen().to_layout("abc", 1)
        with self.assertRaises(ValueError):
            self._screen().to_layout(None, 1)


class NotSignedInTests(unittest.TestCase):
    def test_intent_one_card_no_retry(self):
        it = nimbusd.Intent({})
        calls, cards = [], []

        def boom(msg):
            calls.append(msg)
            raise nimbusd.NotSignedIn(nimbusd.NOT_SIGNED_IN_MSG)
        it.gate = None
        with mock.patch.object(it, "_ask_claude", boom), \
                mock.patch.object(nimbusd, "emit", lambda ev, d: cards.append((ev, d))):
            for _ in range(3):
                self.assertFalse(it.ask("hello"))
        self.assertEqual(len(cards), 1)
        self.assertIn("claude login", cards[0][1]["title"])

    def test_gate_stops_asking(self):
        it = nimbusd.Intent({})
        it.signed_out_until = nimbusd.time.time() + 100
        with mock.patch.object(nimbusd, "Brain") as b:
            with self.assertRaises(nimbusd.NotSignedIn):
                it._ask_claude("x")
            b.assert_not_called()

    def test_heard_survives(self):
        d = nimbusd.Daemon.__new__(nimbusd.Daemon)
        d.task, d.armed_until, d.pending, d.bridge, d.last_task_end = None, 0.0, None, None, 0
        d.jobs = mock.Mock(waiting=lambda: False)
        d.intent = mock.Mock(check=mock.Mock(side_effect=RuntimeError("Not logged in")))
        out = []
        with mock.patch.object(nimbusd, "emit", lambda ev, x: out.append((ev, x))), \
                mock.patch.object(nimbusd, "PRESENCE", mock.Mock(windows=[], playing=False)), \
                mock.patch.object(nimbusd, "log_error"):
            d.heard({"text": "what time is it"})
        self.assertEqual(out[-1][0], "heard")
        self.assertFalse(out[-1][1]["addressed"])


class DragDefaults(unittest.TestCase):
    def test_drawing_missing_x2(self):
        d = nimbusd.Task.__new__(nimbusd.Task)
        sc = desktop.Screen.__new__(desktop.Screen)
        sc.iw, sc.ih, sc.hh, sc.hw, sc.k, sc.x, sc.y, sc.w, sc.h, sc.split = 1000, 500, 500, 1000, 1.0, 0, 0, 1000, 500, False
        d.screen = sc
        r = d.drawing({"shape": "arrow", "x": 10, "y": 20})
        self.assertEqual(r["at"], r["to"])


class DrawingSecondMonitor(unittest.TestCase):
    def _task(self):
        d = nimbusd.Task.__new__(nimbusd.Task)
        sc = desktop.Screen.__new__(desktop.Screen)
        sc.iw, sc.ih, sc.hh, sc.hw, sc.k, sc.x, sc.y, sc.w, sc.h, sc.split = 1000, 500, 500, 1000, 1.0, 2560, -160, 1000, 500, False
        d.screen = sc
        return d

    def test_windows_points_are_absolute(self):
        d = self._task()
        with mock.patch.object(nimbusd, "WIN", True):
            c = d.drawing({"shape": "circle", "x": 100, "y": 50})
            t = d.drawing({"shape": "text", "text": "hi"})
        self.assertEqual(c["at"], [2660, -110])
        self.assertEqual(t["at"], [3060, 90])

    def test_hyprland_points_stay_relative(self):
        d = self._task()
        with mock.patch.object(nimbusd, "WIN", False):
            c = d.drawing({"shape": "circle", "x": 100, "y": 50})
            t = d.drawing({"shape": "text", "text": "hi"})
        self.assertEqual(c["at"], [100, 50])
        self.assertEqual(t["at"], [500, 250])


if __name__ == "__main__":
    unittest.main()
