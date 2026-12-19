import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

import win_dpi


class FakeFn:
    def __init__(self, ret=1, exc=None):
        self.ret, self.exc, self.calls = ret, exc, []

    def __call__(self, *a):
        self.calls.append(a)
        if self.exc:
            raise self.exc
        return self.ret


class FakeUser32:
    def __init__(self, ctx=None, legacy=None):
        self.SetProcessDpiAwarenessContext = ctx if ctx is not None else FakeFn(exc=AttributeError())
        self.SetProcessDPIAware = legacy or FakeFn()


class FakeShcore:
    def __init__(self, hr=0):
        self.SetProcessDpiAwareness = FakeFn(hr)


class Awareness(unittest.TestCase):
    def test_v2(self):
        u = FakeUser32(ctx=FakeFn(1))
        self.assertEqual(win_dpi.ensure_process_dpi_aware(u, FakeShcore(), force=True), "v2")
        self.assertEqual(u.SetProcessDpiAwarenessContext.calls[0][0].value, __import__("ctypes").c_void_p(-4).value)

    def test_only_once(self):
        u = FakeUser32(ctx=FakeFn(1))
        win_dpi.ensure_process_dpi_aware(u, None, force=True)
        u2 = FakeUser32(ctx=FakeFn(1))
        win_dpi.ensure_process_dpi_aware(u2, None)
        self.assertEqual(u2.SetProcessDpiAwarenessContext.calls, [])

    def test_already_set_by_qt(self):
        self.assertEqual(win_dpi.ensure_process_dpi_aware(FakeUser32(ctx=FakeFn(0)), None, force=True,
                                                          last_error=lambda: 5), "already")  # ERROR_ACCESS_DENIED

    def test_falls_back_to_shcore_then_legacy(self):
        self.assertEqual(win_dpi.ensure_process_dpi_aware(FakeUser32(), FakeShcore(0), force=True), "v1")
        self.assertEqual(win_dpi.ensure_process_dpi_aware(FakeUser32(), FakeShcore(0x80070005), force=True), "already")
        legacy = FakeFn()
        u = FakeUser32(legacy=legacy)
        sh = FakeShcore()
        sh.SetProcessDpiAwareness = FakeFn(exc=OSError())
        self.assertEqual(win_dpi.ensure_process_dpi_aware(u, sh, force=True), "system")
        self.assertEqual(len(legacy.calls), 1)

    def tearDown(self):
        win_dpi._state = None


class Geometry(unittest.TestCase):
    # a 4K laptop at 200% right of a 1080p monitor at 100% that sits one step to the left of the origin
    MONS = [("\\\\.\\DISPLAY2", -1920, 200, 1920, 1080, False), ("\\\\.\\DISPLAY1", 0, 0, 3840, 2160, True)]

    def test_to_abs_negative_origin(self):
        # virtual desktop: x -1920..3839 (5760 wide), y 0..2159
        self.assertEqual(win_dpi.to_abs(-1920, 0, -1920, 0, 5760, 2160), (5, 15))
        nx, _ = win_dpi.to_abs(3839, 0, -1920, 0, 5760, 2160)
        self.assertEqual(nx, 65530)
        self.assertEqual(win_dpi.to_abs(-5000, -5, -1920, 0, 5760, 2160), (0, 0))
        # pixel centre round trips to the same pixel
        nx, _ = win_dpi.to_abs(100, 50, -1920, 0, 5760, 2160)
        self.assertEqual(int(nx * 5760 / 65536) - 1920, 100)

    def test_monitor_at(self):
        self.assertEqual(win_dpi.monitor_at(self.MONS, -10, 300)[0], "\\\\.\\DISPLAY2")
        self.assertEqual(win_dpi.monitor_at(self.MONS, 10, 10)[0], "\\\\.\\DISPLAY1")
        # above the short left monitor, in the gap: nearest is still DISPLAY2 (x<0)
        self.assertEqual(win_dpi.monitor_at(self.MONS, -100, 150)[0], "\\\\.\\DISPLAY2")
        self.assertIsNone(win_dpi.monitor_at([], 0, 0))

    def test_match_by_name(self):
        rects = {"\\\\.\\DISPLAY1": (0, 0, 3840, 2160), "\\\\.\\DISPLAY2": (-1920, 200, 0, 1280)}
        self.assertEqual(win_dpi.match_screen_rect("\\\\.\\DISPLAY2", (-1920, 100, 1920, 1080), 1.0, rects),
                         (-1920, 200, 0, 1280))

    def test_match_by_size_when_names_differ(self):
        rects = {"A": (0, 0, 3840, 2160), "B": (3840, 0, 5760, 1080)}
        # Qt DIP geometry: first at 200% -> 1920x1080 DIPs; second 1920x1080 at 100% starting at DIP x 1920
        self.assertEqual(win_dpi.match_screen_rect("x", (0, 0, 1920, 1080), 2.0, rects), (0, 0, 3840, 2160))
        self.assertEqual(win_dpi.match_screen_rect("y", (1920, 0, 1920, 1080), 1.0, rects), (3840, 0, 5760, 1080))

    def test_match_last_resort_guess(self):
        self.assertEqual(win_dpi.match_screen_rect("z", (10, 20, 100, 50), 1.5, {}), (15, 30, 165, 105))

    def test_screen_dpr_and_local(self):
        self.assertAlmostEqual(win_dpi.screen_dpr((0, 0, 2880, 1800), (0, 0, 1920, 1200), 2.0), 1.5)
        self.assertEqual(win_dpi.screen_dpr((0, 0, 0, 0), (0, 0, 0, 0), 0), 1.0)
        p = win_dpi.to_local(3840 + 300, 150, (3840, 0, 5760, 1080), 1.25)
        self.assertEqual((p["x"], p["y"], p["on"]), (240.0, 120.0, True))
        self.assertFalse(win_dpi.to_local(10, 10, (3840, 0, 5760, 1080), 1.0)["on"])


class DesktopShim(unittest.TestCase):
    def test_focused_monitor_picks_nearest_in_gap(self):
        import desktop
        mons = [("L", -1920, 200, 1920, 1080, False), ("P", 0, 0, 3840, 2160, True)]
        from unittest import mock
        with mock.patch.object(desktop, "_win_monitors", return_value=mons), \
                mock.patch.object(desktop, "_win_cursor", return_value=(-50, 180)), \
                mock.patch.object(desktop, "_win", side_effect=RuntimeError):  # no foreground window info
            self.assertEqual(desktop._win_focused_monitor()[0], "L")


if __name__ == "__main__":
    unittest.main()
