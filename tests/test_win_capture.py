"""win_capture: backend order, fallback and dropping, off-desktop rejection, dxcam primary-only, mss handle release,
PrintWindow wiring in winsys.capture (fake backends and fake Win32 numbers; runs on Linux and under Wine)."""
import os
import sys
import threading
import types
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
        p = mock.patch.object(wc, "virtual_screen", return_value=None)  # the real desktop size is not under test here
        p.start()
        self.addCleanup(p.stop)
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


class Regions(unittest.TestCase):
    def setUp(self):
        wc.reset()
        os.environ.pop("NIMBUS_CAPTURE", None)

    def test_region_off_the_desktop_raises_not_black(self):
        log = []
        with mock.patch.object(wc, "virtual_screen", return_value=(-1920, 0, 1920, 1080)), \
                mock.patch.dict(wc._BACKENDS, {"mss": fake((1, 1, 1), log, "mss")}):
            self.assertEqual(wc.grab((-1920, 0, 0, 1080)).size, (1920, 1080))  # left monitor: fine
            self.assertEqual(wc.grab((1900, 1000, 2100, 1200)).size, (200, 200))  # partly outside: still a grab
            for bad in ((2000, 0, 2100, 100), (-3000, 0, -1920, 100), (0, 1080, 100, 1200), (0, -50, 100, 0)):
                with self.assertRaises(ValueError):
                    wc.grab(bad)
        self.assertEqual(len(log), 2)  # the bad ones never reached a backend

    def test_virtual_screen_none_off_windows(self):
        with mock.patch.object(wc.sys, "platform", "linux"):
            self.assertIsNone(wc.virtual_screen())

    def test_dxcam_only_for_primary_monitor_rectangles(self):
        calls = []

        class Cam:
            def grab(self, region):
                calls.append(region)
                return __import__("numpy").zeros((region[3] - region[1], region[2] - region[0], 3), "uint8")
        fake_dx = types.SimpleNamespace(create=lambda **k: Cam())
        log = []
        os.environ["NIMBUS_CAPTURE"] = "dxcam"
        try:
            with mock.patch.dict(sys.modules, {"dxcam": fake_dx}), \
                    mock.patch.object(wc, "_primary_size", return_value=(1920, 1080)), \
                    mock.patch.object(wc, "virtual_screen", return_value=(-1920, 0, 3840, 1080)), \
                    mock.patch.dict(wc._BACKENDS, {"mss": fake((4, 4, 4), log, "mss"), "dxcam": wc._grab_dxcam}):
                wc.grab((10, 10, 110, 60))
                self.assertEqual(wc.last_backend, "dxcam")
                for bb in ((-1920, 0, 0, 100), (1900, 0, 2100, 100), (0, -5, 50, 50)):  # other monitor / spanning
                    wc.grab(bb)
                    self.assertEqual(wc.last_backend, "mss")
                for _ in range(5):  # being unable to answer is not a failure: dxcam is never dropped for it
                    wc.grab((2000, 0, 2100, 100))
                self.assertNotIn("dxcam", wc._dead)
                wc.grab((0, 0, 8, 8))
                self.assertEqual(wc.last_backend, "dxcam")
        finally:
            os.environ.pop("NIMBUS_CAPTURE", None)
        self.assertEqual(calls, [(10, 10, 110, 60), (0, 0, 8, 8)])

    def test_mss_handle_released_when_the_thread_ends(self):
        made = []

        class Sct:
            closed = False

            def close(self):
                self.closed = True

            def grab(self, mon):
                class S:
                    size = (mon["width"], mon["height"])
                    bgra = bytes(4 * mon["width"] * mon["height"])
                return S
        def mk():
            made.append(Sct())
            return made[-1]
        with mock.patch.dict(sys.modules, {"mss": types.SimpleNamespace(mss=mk)}):
            th = threading.Thread(target=lambda: wc._grab_mss((0, 0, 4, 4)))
            th.start()
            th.join()
            import gc
            gc.collect()
            self.assertEqual(len(made), 1)
            self.assertTrue(made[0].closed)
            # reset() on the calling thread closes its handle too
            wc._grab_mss((0, 0, 4, 4))
            wc.reset()
            self.assertTrue(made[1].closed)


class WindowCapture(unittest.TestCase):
    """winsys.capture('window'): screen rectangle when the window is on the desktop, PrintWindow when it is not."""

    def run_capture(self, rect, vs):
        import winsys
        grab = mock.Mock(return_value=Image.new("RGB", (3, 3), (1, 1, 1)))
        gw = mock.Mock(return_value=Image.new("RGB", (5, 5), (2, 2, 2)))
        with mock.patch.object(winsys, "_Dpi", return_value=mock.MagicMock()), \
                mock.patch.object(winsys, "top_window", return_value=77), \
                mock.patch.object(winsys, "window_rect", return_value=rect), \
                mock.patch.object(wc, "virtual_screen", return_value=vs), \
                mock.patch.object(wc, "grab", grab), mock.patch.object(wc, "grab_window", gw):
            winsys.capture("window")
        return grab, gw

    def test_on_screen_window_uses_screen_rectangle(self):
        grab, gw = self.run_capture((100, 100, 900, 700), (0, 0, 1920, 1080))
        grab.assert_called_once_with((100, 100, 900, 700))
        gw.assert_not_called()

    def test_off_screen_window_uses_printwindow_with_clipped_fallback(self):
        grab, gw = self.run_capture((1500, 100, 2300, 700), (0, 0, 1920, 1080))
        gw.assert_called_once_with(77, (1500, 100, 1920, 700))
        grab.assert_not_called()

    def test_window_fully_off_desktop_has_no_fallback_region(self):
        _, gw = self.run_capture((2500, 100, 3300, 700), (0, 0, 1920, 1080))
        gw.assert_called_once_with(77, None)


@unittest.skipUnless(sys.platform == "win32", "needs the Win32 API")
class RealWin32(unittest.TestCase):
    def test_virtual_screen_and_primary_are_read(self):
        vs = wc.virtual_screen()
        if vs is not None:  # a display driver is present (Wine's null driver reports nothing)
            self.assertGreater(vs[2], vs[0])
            self.assertGreater(vs[3], vs[1])
            p = wc._primary_size()
            self.assertTrue(p is None or p[0] > 0)

    def test_print_window_on_a_bad_handle_is_none_not_a_crash(self):
        self.assertIsNone(wc._print_window(0x7FFFFFF0))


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
