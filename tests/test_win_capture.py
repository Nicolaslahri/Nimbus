"""win_capture on Linux: backend order, fallback and dropping, reduce, cursor drawing, desktop wiring (fake backends)."""
import os
import sys
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win_capture as wc  # noqa: E402


def fake(color, log, name):
    def f(bbox):
        log.append(name)
        return Image.new("RGB", (bbox[2] - bbox[0], bbox[3] - bbox[1]), color)
    return f


class Capture(unittest.TestCase):
    def setUp(self):
        wc.reset()
        os.environ.pop("NIMBUS_CAPTURE", None)

    def test_default_order_mss_first(self):
        log = []
        with mock.patch.dict(wc._BACKENDS, {"mss": fake((1, 2, 3), log, "mss"), "pillow": fake((9, 9, 9), log, "pillow")}):
            img = wc.grab((10, 20, 110, 70))
        self.assertEqual(img.size, (100, 50))
        self.assertEqual(log, ["mss"])
        self.assertEqual(wc.last_backend, "mss")

    def test_negative_origin_and_bad_region(self):
        log = []
        with mock.patch.dict(wc._BACKENDS, {"mss": fake((0, 0, 0), log, "mss")}):
            self.assertEqual(wc.grab((-1920, -10, 0, 1070)).size, (1920, 1080))
            with self.assertRaises(ValueError):
                wc.grab((5, 5, 5, 50))

    def test_missing_mss_falls_back_and_is_dropped(self):
        log = []

        def nomss(bbox):
            log.append("mss")
            raise ImportError("no mss")
        with mock.patch.dict(wc._BACKENDS, {"mss": nomss, "pillow": fake((5, 5, 5), log, "pillow")}):
            wc.grab((0, 0, 8, 8))
            wc.grab((0, 0, 8, 8))
        self.assertEqual(log, ["mss", "pillow", "pillow"])  # mss tried once only
        self.assertEqual(wc.last_backend, "pillow")

    def test_transient_error_not_dropped_until_three(self):
        log = []

        def flaky(bbox):
            log.append("mss")
            raise OSError("secure desktop")
        with mock.patch.dict(wc._BACKENDS, {"mss": flaky, "pillow": fake((5, 5, 5), log, "pillow")}):
            for _ in range(5):
                wc.grab((0, 0, 8, 8))
        self.assertEqual(log.count("mss"), 3)

    def test_all_fail_raises(self):
        def bad(bbox):
            raise OSError("boom")
        with mock.patch.dict(wc._BACKENDS, {"mss": bad, "pillow": bad}):
            with self.assertRaises(RuntimeError):
                wc.grab((0, 0, 8, 8))

    def test_env_forces_backend_first(self):
        log = []
        os.environ["NIMBUS_CAPTURE"] = "pillow"
        try:
            with mock.patch.dict(wc._BACKENDS, {"mss": fake((0, 0, 0), log, "mss"), "pillow": fake((0, 0, 0), log, "pillow")}):
                wc.grab((0, 0, 8, 8))
        finally:
            os.environ.pop("NIMBUS_CAPTURE")
        self.assertEqual(log, ["pillow"])

    def test_scaled_and_size(self):
        with mock.patch.dict(wc._BACKENDS, {"mss": fake((7, 7, 7), [], "mss")}):
            self.assertEqual(wc.grab_scaled((0, 0, 400, 200), 4).size, (100, 50))
            self.assertEqual(wc.grab_size((0, 0, 400, 200), (160, 80)).size, (160, 80))

    def test_cursor_drawn_and_clipped(self):
        im = Image.new("RGB", (50, 50), (0, 0, 0))
        wc.draw_cursor(im, 100, 100, pos=(110, 110))
        self.assertEqual(im.getpixel((11, 15)), (255, 255, 255))
        im2 = Image.new("RGB", (50, 50), (0, 0, 0))
        wc.draw_cursor(im2, 100, 100, pos=(500, 500))
        self.assertIsNone(im2.getbbox())

<<<<<<< HEAD
    def test_cursor_pos_none_when_user32_is_missing(self):
        with mock.patch.object(wc.ctypes, "WinDLL", side_effect=OSError, create=True):  # what Linux does
            self.assertIsNone(wc.cursor_pos())

    def test_cursor_pos_reads_cursorinfo_and_hides_when_flag_clear(self):
        def user32(flags, x, y):
            def get(ref):
                ci = ref._obj
                ci.flags, ci.pt.x, ci.pt.y = flags, x, y
                return 1
            return mock.Mock(GetCursorInfo=get)
        with mock.patch.object(wc.ctypes, "WinDLL", create=True, return_value=user32(1, 30, 40)):
            self.assertEqual(wc.cursor_pos(), (30, 40))
        with mock.patch.object(wc.ctypes, "WinDLL", create=True, return_value=user32(0, 30, 40)):  # CURSOR_SHOWING clear
=======
    def _fake_user32(self, flags, x=0, y=0, ok=True):
        """A user32 stand-in whose GetCursorInfo fills the CURSORINFO struct the way Windows does."""
        import ctypes

        class User32:
            def GetCursorInfo(self, ref):
                ci = ref._obj
                ci.flags, ci.pt.x, ci.pt.y = flags, x, y
                return ok
        return mock.patch.object(ctypes, "WinDLL", lambda *a, **k: User32(), create=True)

    def test_cursor_pos_reads_the_visible_pointer(self):
        with self._fake_user32(flags=1, x=120, y=45):
            self.assertEqual(wc.cursor_pos(), (120, 45))

    def test_cursor_pos_none_when_hidden_or_call_fails(self):
        with self._fake_user32(flags=0, x=5, y=5):  # CURSOR_SHOWING bit clear: a game or video hid it
            self.assertIsNone(wc.cursor_pos())
        with self._fake_user32(flags=1, x=5, y=5, ok=False):
            self.assertIsNone(wc.cursor_pos())

    def test_cursor_pos_none_without_user32(self):
        import ctypes

        def boom(*a, **k):
            raise OSError("no user32")
        with mock.patch.object(ctypes, "WinDLL", boom, create=True):
>>>>>>> agents/win-ci-tests
            self.assertIsNone(wc.cursor_pos())

    def test_grab_window_falls_back_when_printwindow_black(self):
        black = Image.new("RGB", (20, 20), (0, 0, 0))
        with mock.patch.object(wc, "_print_window", return_value=black), \
                mock.patch.dict(wc._BACKENDS, {"mss": fake((8, 8, 8), [], "mss")}):
            self.assertEqual(wc.grab_window(1, (0, 0, 30, 30)).getpixel((0, 0)), (8, 8, 8))
        good = Image.new("RGB", (20, 20), (3, 3, 3))
        with mock.patch.object(wc, "_print_window", return_value=good):
            self.assertEqual(wc.grab_window(1).size, (20, 20))
        with mock.patch.object(wc, "_print_window", side_effect=OSError):
            with self.assertRaises(RuntimeError):
                wc.grab_window(1)


class Wiring(unittest.TestCase):
    def test_grab_region_windows_uses_win_capture(self):
        import desktop
        seen = []
        with mock.patch.object(desktop, "WIN", True), \
                mock.patch.object(wc, "grab", side_effect=lambda bb: seen.append(bb) or Image.new("RGB", (4, 4))):
            desktop.grab_region("100,200 640x480")
        self.assertEqual(seen, [(100, 200, 740, 680)])


if __name__ == "__main__":
    unittest.main()
