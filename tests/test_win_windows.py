"""Windows window management, tested without Windows: geometry as plain functions, Win32 behind a fake _api()."""
import ctypes
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import win_windows as ww  # noqa: E402


_REAL_LIST = ww.list_windows


class Geometry(unittest.TestCase):
    WORK = (0, 0, 1920, 1040)

    def test_halves_and_corners(self):
        self.assertEqual(ww.snap_rect(self.WORK, "left"), (0, 0, 960, 1040))
        self.assertEqual(ww.snap_rect(self.WORK, "right"), (960, 0, 960, 1040))
        self.assertEqual(ww.snap_rect(self.WORK, "bottomright"), (960, 520, 960, 520))
        self.assertEqual(ww.snap_rect((1920, 0, 1000, 801), "right"), (2420, 0, 500, 801))  # odd size: no gap

    def test_thirds_cover_the_width(self):
        parts = [ww.snap_rect(self.WORK, r) for r in ("leftthird", "centerthird", "rightthird")]
        self.assertEqual(sum(p[2] for p in parts), 1920)
        self.assertEqual(parts[2][0] + parts[2][2], 1920)

    def test_unknown_region(self):
        with self.assertRaises(ValueError):
            ww.snap_rect(self.WORK, "diagonal")

    def test_snap_names(self):
        for text, want in [("top left", "topleft"), ("upper-left corner", "topleft"), ("the left half", "left"),
                           ("right", "right"), ("centre", "center"), ("left third", "leftthird"),
                           ("bottom right corner", "bottomright"), ("banana", "")]:
            self.assertEqual(ww.snap_name(text), want, text)

    def test_relocate_keeps_relative_place_and_shrinks(self):
        src, dst = (0, 0, 1920, 1080), (1920, 0, 1280, 720)
        self.assertEqual(ww.relocate((0, 0, 800, 600), src, dst), (1920, 0, 800, 600))
        x, y, w, h = ww.relocate((1120, 480, 800, 600), src, dst)  # bottom right corner stays there
        self.assertEqual((x + w, y + h), (3200, 720))
        self.assertEqual(ww.relocate((0, 0, 1920, 1080), src, dst), (1920, 0, 1280, 720))

    def test_next_monitor_wraps_left_to_right(self):
        works = [(1920, 0, 10, 10), (0, 0, 10, 10), (3840, 0, 10, 10)]
        self.assertEqual(ww.next_monitor(works, 1), 0)
        self.assertEqual(ww.next_monitor(works, 2), 1)
        self.assertEqual(ww.next_monitor(works, 1, -1), 2)

    def test_aliases(self):
        self.assertIn("windowsterminal", ww.aliases_for("terminal"))
        self.assertIn("wt", ww.aliases_for("terminal"))
        self.assertIn("explorer", ww.aliases_for("files"))
        self.assertEqual(ww.aliases_for("zzz"), ("zzz",))
        self.assertIn("notepad", ww.aliases_for("notepad"))
        self.assertTrue(all(a == ww._norm(a) for a in ww.aliases_for("editor")))

    def test_app_name(self):
        self.assertEqual(ww.app_name("Chrome.exe", "Chrome_WidgetWin_1", "x"), "chrome")
        self.assertEqual(ww.app_name("ApplicationFrameHost.exe", "ApplicationFrameWindow", "Calculator"), "Calculator")
        self.assertEqual(ww.app_name("", "SomeClass", "t"), "SomeClass")


class FakeWin:
    """Enough of user32 for list_windows / focus / snap. Windows: hwnd -> dict."""

    def __init__(self, windows, fg=0, steal_ok=True):
        self.win, self.fg, self.steal_ok = windows, fg, steal_ok
        self.calls = []
        self.attached = False
        u = types.SimpleNamespace()
        u.GetForegroundWindow = lambda: self.fg
        u.IsWindow = lambda h: h in self.win
        u.IsIconic = lambda h: self.win[h].get("icon", False)
        u.IsZoomed = lambda h: self.win[h].get("zoomed", False)
        u.IsWindowVisible = lambda h: self.win[h].get("visible", True)
        u.GetWindowTextLengthW = lambda h: len(self.win[h]["title"])
        u.ShowWindow = self._show
        u.SetForegroundWindow = self._setfg
        u.BringWindowToTop = lambda h: self.calls.append(("top", h))
        u.AttachThreadInput = self._attach
        u.GetWindowThreadProcessId = lambda h, p: 77
        u.keybd_event = lambda *a: self.calls.append(("key", a[2]))
        u.GetWindowLongW = lambda h, i: self.win[h].get("ex", 0)
        u.EnumWindows = lambda proc, lp: [proc(h, 0) for h in list(self.win)] and True
        u.SetWindowPos = lambda *a: self.calls.append(("pos", a[2:6])) or True
        u.GetWindowRect = lambda h, r: self._rect(h, r, False)
        u.GetClassNameW = lambda h, buf, n: setattr(buf, "value", self.win[h]["cls"])
        u.GetWindowTextW = lambda h, buf, n: setattr(buf, "value", self.win[h]["title"])
        k = types.SimpleNamespace(GetCurrentThreadId=lambda: 11)
        dwm = types.SimpleNamespace(DwmGetWindowAttribute=self._dwm)
        self.api = types.SimpleNamespace(
            ctypes=types.SimpleNamespace(
                c_int=ctypes.c_int, byref=lambda x: x, sizeof=lambda x: 4,
                create_unicode_buffer=lambda n: types.SimpleNamespace(value="")),
            w=types.SimpleNamespace(RECT=lambda: types.SimpleNamespace(left=0, top=0, right=0, bottom=0),
                                    HWND=lambda v: v),
            u=u, k=k, dwm=dwm, EnumProc=lambda f: f)

    def _rect(self, h, r, visible):
        box = self.win[h]["box"]
        pad = 0 if visible else 7
        r.left, r.top, r.right, r.bottom = box[0] - pad, box[1], box[2] + pad, box[3] + pad
        return True

    def _dwm(self, h, attr, ref, size):
        if attr == 14:
            ref.value = 1 if self.win[h].get("cloaked") else 0
            return 0
        self._rect(h, ref, True)
        return 0

    def _show(self, h, cmd):
        self.calls.append(("show", h, cmd))
        if cmd == 9:
            self.win[h]["icon"] = self.win[h]["zoomed"] = False

    def _setfg(self, h):
        if self.steal_ok or self.attached:
            self.fg = h
            return True
        return False

    def _attach(self, a, b, on):
        self.attached = on
        return True


BOXES = {1: (0, 0, 800, 600), 2: (100, 100, 900, 700)}


def fake(windows, **kw):
    f = FakeWin(windows, **kw)
    return f, mock.patch.object(ww, "_api", return_value=f.api)


class ListAndFind(unittest.TestCase):
    def setUp(self):
        ww._exe_cache.clear()
        self.exes = {10: "chrome.exe", 11: "WindowsTerminal.exe", 12: "ApplicationFrameHost.exe"}

    def run_list(self, f, **kw):
        real = _REAL_LIST
        with mock.patch.object(ww, "_api", return_value=f.api), mock.patch.object(ww, "current_desktop", return_value=2), \
                mock.patch.object(ww, "window_pid", side_effect=lambda h: h), \
                mock.patch.object(ww, "exe_of_pid", side_effect=lambda p: self.exes.get(p, "")):
            return real(**kw)

    def wins(self):
        return {10: dict(title="Docs", cls="Chrome_WidgetWin_1", box=(0, 0, 800, 600)),
                11: dict(title="PowerShell", cls="CASCADIA_HOSTING_WINDOW_CLASS", box=(0, 0, 400, 300)),
                12: dict(title="Calculator", cls="ApplicationFrameWindow", box=(5, 5, 300, 400)),
                13: dict(title="tooltip", cls="tt", box=(0, 0, 5, 5), ex=0x80),
                14: dict(title="elsewhere", cls="x", box=(0, 0, 5, 5), cloaked=True),
                15: dict(title="Program Manager", cls="Progman", box=(0, 0, 1920, 1080)),
                16: dict(title="mini", cls="Notepad", box=(0, 0, 0, 0), icon=True)}

    def test_list_filters_and_names(self):
        f = FakeWin(self.wins(), fg=11)
        out = self.run_list(f)
        self.assertEqual([w["address"] for w in out], ["10", "11", "12"])
        by = {w["address"]: w for w in out}
        self.assertEqual(by["10"]["app"], "chrome")
        self.assertEqual(by["12"]["app"], "Calculator")
        self.assertEqual(by["11"]["recent"], 0)
        self.assertEqual(by["10"]["recent"], 1)
        self.assertEqual(by["10"]["size"], [800, 600])  # the visible frame (DWM bounds), not GetWindowRect
        self.assertEqual(by["10"]["workspace"], "2")

    def test_include_minimized(self):
        out = self.run_list(FakeWin(self.wins()), include_minimized=True)
        mini = [w for w in out if w["minimized"]]
        self.assertEqual([w["title"] for w in mini], ["mini"])
        self.assertEqual(mini[0]["size"], [0, 0])

    def test_find_window_aliases_and_exact(self):
        f = FakeWin(self.wins())
        with mock.patch.object(ww, "list_windows", side_effect=lambda inc=True: self.run_list(f, include_minimized=inc)):
            self.assertEqual(ww.find_window("terminal")["title"], "PowerShell")
            self.assertEqual(ww.find_window("chrome")["address"], "10")
            self.assertEqual(ww.find_window("calculator")["address"], "12")
            self.assertEqual(ww.find_window("notepad")["title"], "mini")
            self.assertIsNone(ww.find_window("nothinghere"))
            self.assertIsNone(ww.find_window("chrome", skip_pids={10}))


class Focus(unittest.TestCase):
    def wins(self):
        return {1: dict(title="a", cls="c", box=(0, 0, 10, 10)), 2: dict(title="b", cls="c", box=(0, 0, 10, 10), icon=True)}

    def test_plain_focus_restores_minimized(self):
        f, p = fake(self.wins(), fg=1)
        with p:
            self.assertTrue(ww.focus(2))
        self.assertIn(("show", 2, 9), f.calls)
        self.assertEqual(f.fg, 2)

    def test_does_not_restore_visible(self):
        f, p = fake(self.wins(), fg=2)
        with p:
            self.assertTrue(ww.focus(1))
        self.assertFalse(any(c[0] == "show" for c in f.calls))

    def test_foreground_lock_uses_attach(self):
        f, p = fake(self.wins(), fg=2, steal_ok=False)
        with p:
            self.assertTrue(ww.focus(1))
        self.assertTrue(any(c[0] == "top" for c in f.calls))
        self.assertFalse(f.attached)  # detached again afterwards

    def test_alt_tap_last_resort_reports_failure(self):
        f, p = fake(self.wins(), fg=2, steal_ok=False)
        f.api.u.AttachThreadInput = lambda a, b, on: False
        with p:
            self.assertFalse(ww.focus(1))
        self.assertEqual([c[1] for c in f.calls if c[0] == "key"], [0, 2])

    def test_gone_window(self):
        f, p = fake(self.wins())
        with p:
            self.assertFalse(ww.focus(99))


class Snap(unittest.TestCase):
    def test_snap_compensates_invisible_border(self):
        f, p = fake({1: dict(title="a", cls="c", box=(0, 0, 100, 100))})
        with p, mock.patch.object(ww, "monitors", return_value=[{"work": (0, 0, 1920, 1040), "full": (0, 0, 1920, 1080), "primary": True}]), \
                mock.patch.object(ww, "_monitor_index", return_value=0):
            self.assertEqual(ww.snap(1, "left"), "Snapped left")
        pos = [c for c in f.calls if c[0] == "pos"][0][1]
        # the fake window's GetWindowRect is 7 px wider (left and right) and 7 px taller than its visible frame
        self.assertEqual(pos, (0 - 7, 0 - 0, 960 + 14, 1040 + 7))

    def test_snap_full_maximizes(self):
        f, p = fake({1: dict(title="a", cls="c", box=(0, 0, 100, 100))})
        with p, mock.patch.object(ww, "monitors", return_value=[{"work": (0, 0, 10, 10), "full": (0, 0, 10, 10), "primary": True}]), \
                mock.patch.object(ww, "_monitor_index", return_value=0):
            self.assertEqual(ww.snap(1, "full"), "Maximized")
        self.assertIn(("show", 1, 3), f.calls)

    def test_to_monitor_needs_two(self):
        f, p = fake({1: dict(title="a", cls="c", box=(0, 0, 100, 100))})
        with p, mock.patch.object(ww, "monitors", return_value=[{"work": (0, 0, 10, 10), "full": (0, 0, 10, 10), "primary": True}]):
            with self.assertRaises(RuntimeError):
                ww.to_monitor(1)


class Rules(unittest.TestCase):
    def match(self, text, win=True):
        import quick
        with mock.patch.object(quick, "WIN", win):
            return quick.match(text)

    def test_snap_phrases_on_windows(self):
        for text, region in [("snap this window to the left", "left"), ("snap left", "left"),
                             ("tile this to the top right corner", "top right"),
                             ("move this window to the right half", "right"),
                             ("snap the window to the left third", "left third")]:
            r = self.match(text)
            self.assertIsNotNone(r, text)
            self.assertEqual(r[1]["what"], "snap", text)
            self.assertEqual(r[1]["ws"].lower(), region, text)

    def test_snap_phrases_ignored_elsewhere(self):
        self.assertIsNone(self.match("snap this window to the left", win=False))

    def test_monitor_restore_pin(self):
        self.assertEqual(self.match("move this window to the next monitor")[1]["what"], "monitor")
        self.assertEqual(self.match("move this window to the previous screen")[1]["ws"], "prev")
        self.assertEqual(self.match("restore this window")[1]["what"], "restore")
        self.assertEqual(self.match("pin this window")[1]["what"], "pin")
        self.assertEqual(self.match("unpin this window")[1]["what"], "unpin")

    def test_workspace_move_still_wins(self):
        r = self.match("move this window to workspace 3")
        self.assertEqual(r[1]["what"], "move")


class Shim(unittest.TestCase):
    def test_client_uses_program_name_as_class(self):
        import desktop
        c = desktop._win_client({"address": "5", "class": "Chrome_WidgetWin_1", "app": "chrome", "title": "t", "at": [0, 0],
                                 "size": [1, 1], "workspace": "2", "recent": 0, "pid": 9})
        self.assertEqual((c["class"], c["initialClass"], c["workspace"], c["focusHistoryID"]), ("chrome", "chrome", {"name": "2"}, 0))
        c = desktop._win_client({"address": "5", "class": "Foo", "title": "t", "at": [0, 0], "size": [1, 1],
                                 "workspace": "", "recent": 3})
        self.assertEqual(c["class"], "Foo")

    def test_active_window_address_on_windows(self):
        import nimbusd
        with mock.patch.object(nimbusd, "WIN", True), mock.patch.object(nimbusd.desktop, "active_window",
                                                                         return_value={"address": "42", "recent": 0}):
            self.assertEqual(nimbusd.active_window_address(), "42")
        with mock.patch.object(nimbusd, "WIN", True), mock.patch.object(nimbusd.desktop, "active_window",
                                                                         return_value={"address": "42", "recent": 4}):
            self.assertEqual(nimbusd.active_window_address(), "")


if __name__ == "__main__":
    unittest.main()
