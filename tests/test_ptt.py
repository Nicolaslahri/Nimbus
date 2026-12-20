import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ptt
from tests.winpaths import assert_mode  # noqa: E402


class Parse(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(ptt.normalize("super+space"), "Super+Space")
        self.assertEqual(ptt.normalize("Win + ctrl + k"), "Ctrl+Super+K")
        self.assertEqual(ptt.normalize("f9"), "F9")

    def test_rejects(self):
        for bad in ("", "Ctrl", "Space", "a", "Ctrl+A+B", "Ctrl+Pause", "Ctrl+F99"):
            with self.assertRaises(ValueError, msg=bad):
                ptt.parse(bad)

    def test_clean_falls_back(self):
        c = ptt.clean({"key": "nonsense+", "mode": "x", "enabled": "yes"})
        self.assertEqual(c, ptt.DEFAULT)
        self.assertEqual(ptt.clean({"mode": "toggle"})["mode"], "toggle")


class Settings(unittest.TestCase):
    def test_save_load_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "nimbus", "ptt.json")
            self.assertEqual(ptt.load(p), ptt.DEFAULT)
            saved = ptt.save({"key": "ctrl+alt+t", "mode": "toggle", "enabled": True}, p)
            self.assertEqual(saved["key"], "Ctrl+Alt+T")
            self.assertEqual(ptt.load(p), saved)
            if os.name == "posix":
                assert_mode(self, p, 0o600)
            with self.assertRaises(ValueError):
                ptt.save({"key": "Ctrl"}, p)
            self.assertEqual(json.load(open(p))["key"], "Ctrl+Alt+T")  # a bad save leaves the file alone


class Platform(unittest.TestCase):
    def test_kind(self):
        self.assertEqual(ptt.platform_kind("win32", {}), "windows")
        self.assertEqual(ptt.platform_kind("linux", {"HYPRLAND_INSTANCE_SIGNATURE": "x"}), "hyprland")
        self.assertEqual(ptt.platform_kind("linux", {}), "none")
        self.assertEqual(ptt.platform_kind("darwin", {}), "none")

    def test_state_degrades(self):
        s = ptt.state(dict(ptt.DEFAULT), kind="none")
        self.assertFalse(s["supported"])
        self.assertIn("note", s)
        self.assertNotIn("hypr", s)
        self.assertTrue(ptt.state(dict(ptt.DEFAULT), kind="windows")["supported"])


class Hypr(unittest.TestCase):
    def test_hold_lines(self):
        lines = ptt.hypr_binds("Super+Space", "hold")
        self.assertEqual(lines[0], "bind = SUPER, space, exec, qs ipc call nimbus pttDown")
        self.assertEqual(lines[1], "bindr = SUPER, space, exec, qs ipc call nimbus pttUp")
        self.assertIn("bindr = SUPER, Super_L, exec, qs ipc call nimbus pttUp", lines)

    def test_toggle_has_no_release(self):
        self.assertEqual(len(ptt.hypr_binds("Ctrl+Alt+K", "toggle")), 1)
        self.assertTrue(ptt.hypr_binds("Ctrl+Alt+K", "toggle")[0].startswith("bind = CTRL ALT, k"))

    def test_apply_runs_hyprctl_only_through_the_runner(self):
        calls = []
        run = lambda argv, **kw: calls.append(argv) or mock.Mock(returncode=0)
        ok = ptt.hypr_apply("Super+Space", "hold", old="Ctrl+K", run=run, which=lambda n: "/bin/hyprctl")
        self.assertTrue(ok)
        self.assertEqual(calls[0], ["hyprctl", "keyword", "unbind", "CTRL,k"])
        self.assertIn(["hyprctl", "keyword", "bind", "SUPER, space, exec, qs ipc call nimbus pttDown"], calls)

    def test_apply_without_hyprctl(self):
        self.assertFalse(ptt.hypr_apply("Super+Space", "hold", which=lambda n: None, run=mock.Mock(side_effect=AssertionError)))

    def test_apply_settings_off_hyprland_does_nothing(self):
        run = mock.Mock(side_effect=AssertionError)
        ptt.apply_settings(dict(ptt.DEFAULT), kind="windows", run=run)
        ptt.apply_settings(dict(ptt.DEFAULT), kind="none", run=run)

    def test_disable_unbinds(self):
        calls = []
        run = lambda argv, **kw: calls.append(argv) or mock.Mock(returncode=0)
        ptt.apply_settings(dict(ptt.DEFAULT, enabled=False), kind="hyprland", run=run, which=lambda n: "x")
        self.assertTrue(calls and all(c[2] == "unbind" for c in calls))


class Tracker(unittest.TestCase):
    SUPER, SPACE, CTRL, A = 0x5B, 0x20, 0xA2, 0x41

    def test_hold_cycle(self):
        t = ptt.ComboTracker("Super+Space")
        self.assertEqual(t.feed(self.SPACE, True), (None, False))  # no modifier: typing a space
        self.assertEqual(t.feed(self.SUPER, True), (None, False))
        self.assertEqual(t.feed(self.SPACE, True), ("down", True))
        self.assertEqual(t.feed(self.SPACE, True), (None, True))   # key repeat swallowed, no second event
        self.assertEqual(t.feed(self.SPACE, False), ("up", True))
        self.assertEqual(t.feed(self.SUPER, False), (None, False))

    def test_modifier_released_first_ends_hold(self):
        t = ptt.ComboTracker("Super+Space")
        t.feed(self.SUPER, True)
        t.feed(self.SPACE, True)
        self.assertEqual(t.feed(self.SUPER, False), ("up", False))
        self.assertEqual(t.feed(self.SPACE, False), (None, False))

    def test_wrong_modifier_ignored(self):
        t = ptt.ComboTracker("Super+Space")
        t.feed(self.CTRL, True)
        self.assertEqual(t.feed(self.SPACE, True), (None, False))

    def test_other_keys_pass(self):
        t = ptt.ComboTracker("Ctrl+Alt+K")
        self.assertEqual(t.feed(self.A, True), (None, False))
        self.assertEqual(ptt.win_vk("f9"), 0x78)
        self.assertEqual(ptt.win_vk("k"), ord("K"))


class FakeUser32:
    def __init__(self):
        self.hooked, self.unhooked, self.taps = None, None, []

    def SetWindowsHookExW(self, kind, cb, mod, tid):
        self.hooked = (kind, cb)
        return 77

    def UnhookWindowsHookEx(self, h):
        self.unhooked = h
        return 1

    def CallNextHookEx(self, *a):
        return 0

    def keybd_event(self, *a):
        self.taps.append(a)


@unittest.skipUnless(sys.platform == "win32", "ctypes callback types need Windows")
class WinHookReal(unittest.TestCase):
    def test_install_and_remove(self):
        api = FakeUser32()
        events = []
        h = ptt.WinHook("Super+Space", events.append, api=api)
        self.assertTrue(h.start())
        self.assertEqual(api.hooked[0], 13)
        h.stop()
        self.assertEqual(api.unhooked, 77)


class Gate(unittest.TestCase):
    def test_gate(self):
        now = [100.0]
        g = ptt.Gate(hold_after_s=0.5, clock=lambda: now[0], max_hold_s=10)
        self.assertFalse(g.blocked())
        g.press()
        self.assertTrue(g.blocked())
        g.release()
        self.assertTrue(g.blocked())   # grace after release
        now[0] += 0.6
        self.assertFalse(g.blocked())

    def test_lost_release_expires(self):
        now = [0.0]
        g = ptt.Gate(clock=lambda: now[0], max_hold_s=10)
        g.press()
        now[0] = 11
        self.assertFalse(g.blocked())


if __name__ == "__main__":
    unittest.main()


class WindowsDefault(unittest.TestCase):
    def test_default_differs_from_tap_to_talk_and_os_keys(self):
        import hotkeys
        d = ptt.default("windows")
        self.assertNotEqual(d["key"], "Super+Space")
        self.assertNotIn(d["key"], hotkeys.defaults("windows").values())
        self.assertEqual(ptt.default("linux"), ptt.DEFAULT)

    def test_old_windows_super_space_moves_to_the_new_default(self):
        real = sys.platform
        sys.platform = "win32"
        try:
            self.assertEqual(ptt.clean({"key": "Super+Space"})["key"], ptt.WINDOWS_KEY)
            self.assertEqual(ptt.clean({"key": "Ctrl+Alt+J"})["key"], "Ctrl+Alt+J")
        finally:
            sys.platform = real

    def test_conflict_with_a_hotkey(self):
        self.assertIn("Tap to talk", ptt.conflict("alt+ctrl+space", {"talk": "Ctrl+Alt+Space"}, {"talk": "Tap to talk"}))
        self.assertEqual(ptt.conflict("Ctrl+Alt+H", {"talk": "Ctrl+Alt+Space", "stop": ""}), "")
