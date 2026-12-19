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
        with mock.patch.object(quick, "WIN", True), mock.patch.dict(sys.modules, {"psutil": fake}), \
                mock.patch.object(quick.time, "sleep"):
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

    def test_smi_hides_console_on_windows_only(self):
        with mock.patch.object(quick.subprocess, "run", return_value=types.SimpleNamespace(stdout="x")) as r:
            with mock.patch.object(quick, "WIN", True):
                quick._smi("nvidia-smi", ["-q"])
            self.assertEqual(r.call_args.kwargs["creationflags"], 0x08000000)
            with mock.patch.object(quick, "WIN", False):
                quick._smi("nvidia-smi", ["-q"])
            self.assertNotIn("creationflags", r.call_args.kwargs)

    def test_gpu_counters_parse(self):
        text = "pid_10_luid_0x0_0x1_phys_0|1073741824\npid_10_luid_0x0_0x1_phys_1|536870912\npid_20_luid_x|0\nnoise\npid_30_luid_x|2097152"
        got = quick._parse_gpu_counters(text, {10: "game.exe", 20: "idle.exe", 30: "dwm.exe"})
        self.assertEqual(got, {"game": 1536, "dwm": 2})

    def test_top_users_gpu_wddm_na_uses_counters(self):
        smi = "1234, C:\\Program Files\\X\\x.exe, [N/A]\n"
        with mock.patch.object(quick, "WIN", True), mock.patch.object(quick.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(quick, "_smi", return_value=smi), \
                mock.patch.object(quick, "_win_gpu_counters", return_value={"x": 2048, "y": 100}):
            self.assertEqual(quick.top_users("gpu", 2), [("x", "2.0 GB"), ("y", "100 MB")])

    def test_top_users_gpu_numeric_smi_skips_counters(self):
        smi = "1, C:\\a\\a.exe, 300\n2, C:\\b\\a.exe, 200\n"
        with mock.patch.object(quick, "WIN", True), mock.patch.object(quick.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(quick, "_smi", return_value=smi), \
                mock.patch.object(quick, "_win_gpu_counters", side_effect=AssertionError):
            self.assertEqual(quick.top_users("gpu"), [("a", "500 MB")])


if __name__ == "__main__":
    unittest.main()
