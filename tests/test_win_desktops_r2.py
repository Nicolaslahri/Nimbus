"""Virtual desktops on Windows (winfix-r2:windows-desktops): find windows on other desktops, verified move/switch."""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import quick  # noqa: E402
import win_windows as ww  # noqa: E402


class Phrases(unittest.TestCase):
    def match(self, text, win=True):
        with mock.patch.object(quick, "WIN", win):
            return quick.match(text)

    def test_move_app_to_desktop(self):
        self.assertEqual(self.match("move calculator to desktop 1")[1],
                         {"do": "window", "what": "move", "target": "calculator", "ws": "1"})

    def test_move_and_follow(self):
        self.assertEqual(self.match("send calculator to desktop two and go there")[1],
                         {"do": "window", "what": "movefollow", "target": "calculator", "ws": "2"})

    def test_go_to_desktop(self):
        self.assertEqual(self.match("go to desktop 2")[1], {"do": "window", "what": "gotodesktop", "target": "", "ws": "2"})
        self.assertEqual(self.match("switch to desktop three")[1]["ws"], "3")
        self.assertIsNone(self.match("go to desktop 2", win=False))


class Moves(unittest.TestCase):
    def fake_pyvda(self, state):
        class AppView:
            def __init__(self, h):
                self.h = h

            @property
            def desktop(self):
                return types.SimpleNamespace(number=state["win"])

            def move(self, d):
                state["win"] = d.number if state.get("moves", True) else state["win"]
                if state.get("follows"):
                    state["cur"] = d.number

        class VD:
            def __init__(self, n):
                self.number = n

            @staticmethod
            def create():
                state["count"] += 1
        return types.SimpleNamespace(AppView=AppView, VirtualDesktop=VD, get_virtual_desktops=lambda: [0] * state["count"])

    def run_move(self, state, follow=False):
        fake = self.fake_pyvda(state)
        switched = []

        def sw(n):
            state["cur"] = n
            switched.append(n)
            return "ok"
        with mock.patch.dict(sys.modules, {"pyvda": fake}), \
                mock.patch.object(ww, "current_desktop", lambda max_age=1.0: state["cur"]), \
                mock.patch.object(ww, "_com_init"), \
                mock.patch.object(ww, "switch_desktop", sw):
            return ww.move_to_desktop(77, 1, follow), switched

    def test_move_stays_on_current_desktop(self):
        state = {"win": 2, "cur": 2, "count": 2}
        r, switched = self.run_move(state)
        self.assertEqual(state["win"], 1)
        self.assertEqual((state["cur"], switched), (2, []))
        self.assertIn("desktop 1", r)

    def test_move_puts_user_back_when_windows_follows(self):
        state = {"win": 2, "cur": 2, "count": 2, "follows": True}
        _, switched = self.run_move(state)
        self.assertEqual((state["cur"], switched), (2, [2]))

    def test_follow_switches(self):
        state = {"win": 2, "cur": 2, "count": 2}
        _, switched = self.run_move(state, follow=True)
        self.assertEqual(switched, [1])

    def test_unverified_move_is_an_error_not_done(self):
        with self.assertRaises(RuntimeError):
            self.run_move({"win": 2, "cur": 2, "count": 2, "moves": False})

    def test_creates_missing_desktop(self):
        state = {"win": 1, "cur": 1, "count": 1}
        fake = self.fake_pyvda(state)
        with mock.patch.dict(sys.modules, {"pyvda": fake}), mock.patch.object(ww, "_com_init"), \
                mock.patch.object(ww, "current_desktop", lambda max_age=1.0: 1):
            ww.move_to_desktop(5, 2)
        self.assertEqual((state["count"], state["win"]), (2, 2))

    def test_switch_verifies(self):
        import desktop
        with mock.patch.object(desktop, "_win_switch_desktop", return_value="ok"), \
                mock.patch.object(ww, "current_desktop", lambda max_age=1.0: 1):
            with self.assertRaises(RuntimeError):
                ww.switch_desktop(2)
            self.assertEqual(ww.switch_desktop(1), "Desktop 1")


class Listing(unittest.TestCase):
    def run_list(self, all_desktops):
        a = mock.Mock()
        a.EnumProc = lambda f: f
        a.u.EnumWindows = lambda cb, _: [cb(h, 0) for h in (1, 2, 3)]
        a.u.GetForegroundWindow.return_value = 1
        a.u.IsWindowVisible.return_value = 1
        a.u.GetWindowTextLengthW.return_value = 5
        a.u.IsIconic.return_value = 0
        a.u.IsZoomed.return_value = 0
        a.u.GetWindowLongW.return_value = 0
        cloak = {1: 0, 2: 2, 3: 2}  # 2 is on desktop 1; 3 is a suspended window on the current desktop

        def dwm(hwnd, attr, ref, size):
            if attr == ww._DWMWA_CLOAKED:
                ref._obj.value = cloak[hwnd]
            return 0
        a.dwm.DwmGetWindowAttribute = dwm
        a.ctypes.byref = lambda o: types.SimpleNamespace(_obj=o)
        a.ctypes.c_int = lambda v: types.SimpleNamespace(value=v)
        desks = {2: 1, 3: 2}
        with mock.patch.object(ww, "_api", return_value=a), mock.patch.object(ww, "current_desktop", return_value=2), \
                mock.patch.object(ww, "window_desktop", lambda h: desks.get(h)), \
                mock.patch.object(ww, "_text", return_value="Calculator"), \
                mock.patch.object(ww, "_rect", return_value=(0, 0, 10, 10)), \
                mock.patch.object(ww, "window_pid", return_value=9), mock.patch.object(ww, "exe_of_pid", return_value="calc.exe"):
            return ww.list_windows(all_desktops=all_desktops)

    def test_other_desktop_windows_listed_on_request(self):
        self.assertEqual([w["address"] for w in self.run_list(False)], ["1"])
        got = self.run_list(True)
        self.assertEqual([(w["address"], w["workspace"]) for w in got], [("1", "2"), ("2", "1")])


if __name__ == "__main__":
    unittest.main()
