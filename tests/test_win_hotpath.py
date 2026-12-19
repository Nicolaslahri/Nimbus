"""Windows hot-path caching in winsys, exercised on Linux with fakes (no Windows API is touched)."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import winsys  # noqa: E402


class HotPath(unittest.TestCase):
    def test_ps_exe_cached(self):
        winsys._PS_EXE = None
        with mock.patch("shutil.which", return_value="C:\\ps.exe") as w:
            self.assertEqual(winsys.ps_exe(), "C:\\ps.exe")
            winsys.ps_exe()
            self.assertEqual(w.call_count, 1)
        winsys._PS_EXE = None

    def test_pid_exe_cache(self):
        winsys._EXE_CACHE.clear()
        calls = []

        class K:
            def OpenProcess(self, *a):
                calls.append(a)
                return 0  # unknown process
        fake = mock.Mock(k=K(), w=mock.Mock())
        with mock.patch.object(winsys, "api", return_value=fake):
            self.assertEqual(winsys.pid_exe(42), "")
            self.assertEqual(winsys.pid_exe(42), "")
        self.assertEqual(len(calls), 1)  # the miss is cached too

    def test_no_wmi_panel_not_respawned(self):
        winsys._WMI_NONE_UNTIL = 0.0
        with mock.patch.object(winsys, "_wmi_brightness_ps", return_value=None) as p:
            self.assertIsNone(winsys._wmi_brightness())
            self.assertIsNone(winsys._wmi_brightness())
            self.assertEqual(p.call_count, 1)
        winsys._WMI_NONE_UNTIL = 0.0

    def test_bt_cache(self):
        winsys._BT_CACHE = (0.0, [])
        with mock.patch.object(winsys, "_bt_devices_ps", return_value=["Buds"]) as p:
            self.assertEqual(winsys.bt_devices(), ["Buds"])
            self.assertEqual(winsys.bt_devices(), ["Buds"])
            self.assertEqual(p.call_count, 1)
        winsys._BT_CACHE = (0.0, [])

    def test_toast_falls_back_to_powershell(self):
        with mock.patch.object(winsys, "_toast_inproc", return_value=False), \
                mock.patch.object(winsys.subprocess, "Popen") as pop, \
                mock.patch.object(winsys, "NO_WINDOW", 0):
            self.assertEqual(winsys.toast("a", "b"), 0)
            self.assertTrue(pop.called)
        with mock.patch.object(winsys, "_toast_inproc", return_value=True), \
                mock.patch.object(winsys.subprocess, "Popen") as pop:
            winsys.toast("a", "b")
            self.assertFalse(pop.called)

    def test_top_processes_ram(self):
        try:
            import psutil  # noqa: F401
        except ImportError:
            self.skipTest("no psutil")
        r = winsys.top_processes("ram", 2)
        self.assertLessEqual(len(r), 2)


if __name__ == "__main__":
    unittest.main()
