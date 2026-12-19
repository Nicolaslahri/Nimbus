"""Windows input (SendInput) paths in desktop.py, run on any OS with a fake user32."""
import ctypes
from ctypes import wintypes
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import desktop  # noqa: E402


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


class FakeUser32:
    def __init__(self):
        self.sent = []          # (type, vk, scan, flags) or ("m", flags, dx, dy, data)
        self.fail_after = None  # deliver only this many events, then refuse
        self.cursor = (0, 0)
        self.set_to = None

    def SendInput(self, n, arr, size):
        k = n if self.fail_after is None else min(n, self.fail_after)
        for i in range(k):
            e = arr[i]
            if e.type == 1:
                self.sent.append(("k", e.ki.wVk, e.ki.wScan, e.ki.dwFlags))
            else:
                self.sent.append(("m", e.mi.dwFlags, e.mi.dx, e.mi.dy, e.mi.mouseData))
        if self.fail_after is not None:
            self.fail_after = None
            return k
        return n

    def GetSystemMetrics(self, i):
        return {76: -1920, 77: 0, 78: 3840, 79: 1080}[i]

    def MapVirtualKeyW(self, vk, t):
        return vk

    def VkKeyScanW(self, ch):
        return {"|": 0x1DC, "@": 0x632, ";": 0xBA}.get(ch, 0xFFFF)  # '@' with ctrl+alt (AltGr layout)

    def GetCursorPos(self, ref):
        ref._obj.x, ref._obj.y = self.cursor
        return 1

    def SetCursorPos(self, x, y):
        self.set_to = (x, y)
        return 1


class WinInput(unittest.TestCase):
    def setUp(self):
        self.u = FakeUser32()
        w = types.SimpleNamespace(ctypes=ctypes, wintypes=wintypes, u=self.u, INPUT=INPUT)
        p = patch.object(desktop, "_win", lambda: w)
        p.start()
        self.addCleanup(p.stop)
        self.h = desktop._WinHands(False)

    def keys_sent(self):
        return [(e[1], bool(e[3] & desktop._KEYUP)) for e in self.u.sent if e[0] == "k"]

    def test_combo_presses_then_releases_in_reverse(self):
        self.h.keys("ctrl+shift+t")
        self.assertEqual(self.keys_sent(), [(0x11, False), (0x10, False), (0x54, False),
                                            (0x54, True), (0x10, True), (0x11, True)])

    def test_arrow_is_extended(self):
        self.h.keys("left")
        self.assertTrue(self.u.sent[0][3] & desktop._KEYEXT)

    def test_shift_symbol_adds_shift(self):
        self.h.keys("|")
        self.assertEqual(self.keys_sent()[0], (0x10, False))

    def test_altgr_layout_adds_ctrl_alt(self):
        self.h.keys("@")
        self.assertEqual([v for v, up in self.keys_sent() if not up], [0x11, 0x12, 0x32])

    def test_explicit_ctrl_not_doubled(self):
        self.h.keys("ctrl+@")
        self.assertEqual([v for v, up in self.keys_sent() if not up].count(0x11), 1)

    def test_extra_key_names(self):
        for name in ("f13", "f24", "pause", "numlock", "rwin", "leftctrl"):
            self.assertIn(desktop._win_vk(name)[0], range(1, 256))
        with self.assertRaises(ValueError):
            desktop._win_vk("nonsense")

    def test_failed_combo_releases_everything(self):
        self.u.fail_after = 2
        with self.assertRaises(RuntimeError):
            self.h.keys("ctrl+c")
        ups = [v for v, up in self.keys_sent() if up]
        self.assertEqual(sorted(ups), [0x11, 0x43])

    def test_type_unicode_and_surrogates(self):
        self.h.type("aह\U0001F600\n")
        units = [e[2] for e in self.u.sent if e[0] == "k" and e[3] & desktop._KEYUNICODE]
        self.assertEqual(units, [0x61, 0x61, 0x939, 0x939, 0xD83D, 0xD83D, 0xDE00, 0xDE00])
        self.assertIn((0x0D, False), self.keys_sent())

    def test_type_is_batched(self):
        calls = []
        orig = self.u.SendInput
        self.u.SendInput = lambda n, a, s: (calls.append(n), orig(n, a, s))[1]
        self.h.type("x" * 100)
        self.assertLess(len(calls), 10)
        self.assertEqual(sum(calls), 200)

    def test_move_maps_virtual_desktop_and_corrects(self):
        self.u.cursor = (10, 10)
        self.h.move(960, 540)
        m = [e for e in self.u.sent if e[0] == "m"][0]
        self.assertEqual(m[2], int((960 + 1920 + 0.5) * 65536 / 3840))
        self.assertEqual(self.u.set_to, (960, 540))  # the pointer missed, so it was nudged

    def test_move_no_correction_when_on_target(self):
        self.u.cursor = (960, 540)
        self.h.move(960, 540)
        self.assertIsNone(self.u.set_to)

    def test_click_and_scroll(self):
        self.h.click("right", 2)
        flags = [e[1] for e in self.u.sent]
        self.assertEqual(flags, [0x0008, 0x0010] * 2)
        self.u.sent.clear()
        self.h.scroll(3)
        self.assertEqual(self.u.sent[0][4], (-360) & 0xFFFFFFFF)
        self.u.sent.clear()
        self.h.hscroll(2)
        self.assertEqual((self.u.sent[0][1], self.u.sent[0][4]), (0x1000, 240))

    def test_refusal_message(self):
        self.u.fail_after = 0
        with self.assertRaises(RuntimeError) as c:
            self.h.click()
        self.assertIn("0/1", str(c.exception))

    def test_dry_sends_nothing(self):
        h = desktop._WinHands(True)
        h.keys("ctrl+c")
        h.type("hi")
        h.click()
        self.assertEqual(self.u.sent, [])


if __name__ == "__main__":
    unittest.main()
