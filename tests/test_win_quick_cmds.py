"""Windows paths of the quick commands, run on any OS with sys.platform patched / fakes."""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import quick  # noqa: E402


class WinQuick(unittest.TestCase):
    def test_proc_name_windows_path_with_spaces(self):
        with mock.patch.object(quick, "WIN", True):
            self.assertEqual(quick._proc_name(1, r"C:\Program Files\Some App\app.exe"), "app")
            self.assertEqual(quick._proc_name(1, "chrome.exe"), "chrome")

    def test_top_users_ram_and_cpu(self):
        def proc(name, rss, cpu):
            p = mock.Mock()
            p.info = {"name": name, "memory_info": types.SimpleNamespace(rss=rss)}
            p.cpu_percent.return_value = cpu
            return p
        procs = [proc("a.exe", 3 * 2**30, 40), proc("a.exe", 2**30, 0), proc("b.exe", 500 * 2**20, 80),
                 proc("System Idle Process", 0, 400)]
        fake = types.SimpleNamespace(process_iter=lambda attrs: procs, cpu_count=lambda: 4, Error=OSError)
        import win_sysinfo
        with mock.patch.object(quick, "WIN", True), mock.patch.dict(sys.modules, {"psutil": fake}), \
                mock.patch.object(win_sysinfo, "cpu_ram_users", return_value=[]), \
                mock.patch.object(quick.time, "sleep"):  # winfix-r3:tests force the psutil path: real ntdll answers on Windows
            self.assertEqual(quick.top_users("ram", 2), [("a", "4.0 GB"), ("b", "500 MB")])
            self.assertEqual(quick.top_users("cpu", 2), [("b", "20%"), ("a", "10%")])

    def test_sleep_api_typed_and_ok(self):
        fn = mock.Mock(return_value=1)
        dll = types.SimpleNamespace(SetSuspendState=fn)
        winsys = mock.Mock()
        with mock.patch.object(quick.ctypes, "WinDLL", create=True, return_value=dll), \
                mock.patch.dict(sys.modules, {"winsys": winsys}):
            quick._win_sleep()
        fn.assert_called_once_with(0, 1, 0)
        self.assertEqual(len(fn.argtypes), 3)
        winsys.ps.assert_not_called()

    def test_sleep_falls_back_to_suspend_not_hibernate(self):
        for dll_exc, ret in ((None, 0), (OSError, None)):
            fn = mock.Mock(return_value=ret)
            winsys = mock.Mock()
            patch = (mock.patch.object(quick.ctypes, "WinDLL", create=True, side_effect=dll_exc) if dll_exc else
                     mock.patch.object(quick.ctypes, "WinDLL", create=True,
                                       return_value=types.SimpleNamespace(SetSuspendState=fn)))
            with patch, mock.patch.dict(sys.modules, {"winsys": winsys}):
                quick._win_sleep()
            script = winsys.ps.call_args[0][0]
            self.assertIn("'Suspend'", script)
            self.assertNotIn("rundll32", script)


if __name__ == "__main__":
    unittest.main()
