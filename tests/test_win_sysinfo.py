import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win_sysinfo as w


class T(unittest.TestCase):
    def setUp(self):  # winfix-r2:sys-com: results are cached and nvidia-smi [N/A] is remembered
        w._cache.clear()
        w._SMI_NA_UNTIL = 0.0

    def test_proc_name_path_with_spaces(self):
        with mock.patch.dict(sys.modules, {"psutil": None}):
            self.assertEqual(w.proc_name(1, r"C:\Program Files\Google\Chrome\chrome.exe"), "chrome")
            self.assertEqual(w.proc_name(1, ""), "")

    def test_parse_nvidia(self):
        txt = ("100, C:\\Program Files\\Blender Foundation\\blender.exe, 2048\n"
               "101, C:\\Windows\\explorer.exe, [N/A]\n"
               "102, C:\\Program Files\\Blender Foundation\\blender.exe, 1024\n")
        with mock.patch.dict(sys.modules, {"psutil": None}):
            self.assertEqual(w.parse_nvidia_apps(txt), {"blender": 3072})

    def test_parse_counters(self):
        self.assertEqual(w.parse_gpu_counters("5,2097152\n5,1048576\nbad\n7,0\n"), {5: 3, 7: 0})

    def test_gpu_users_nvidia_then_counter_fallback(self):
        smi = mock.Mock(stdout="9, C:\\g\\game.exe, [N/A]\n")
        fake_winsys = mock.Mock(ps=mock.Mock(return_value=mock.Mock(stdout="9,1073741824\n")))
        with mock.patch.dict(sys.modules, {"psutil": None, "winsys": fake_winsys}), \
                mock.patch.object(w.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(w, "pdh_gpu_memory", return_value=None), \
                mock.patch.object(w.subprocess, "run", return_value=smi) as run:  # winfix-r3:tests no real PDH on Windows
            got = w.gpu_users()
        self.assertEqual(run.call_args.kwargs["creationflags"], w.NO_WINDOW)
        self.assertEqual(got, [("process 9", "1.0 GB")])

    def test_fmt(self):
        self.assertEqual(w._fmt_mb(2048), "2.0 GB")
        self.assertEqual(w._fmt_mb(300), "300 MB")

    def test_quick_routes_on_win(self):
        import quick
        with mock.patch.object(quick, "WIN", True), mock.patch.object(w, "gpu_users", return_value=[("a", "1 MB")]), \
                mock.patch.object(w, "cpu_ram_users", return_value=[("c", "3%")]), \
                mock.patch.object(quick, "_win_top_users", return_value=[("b", "2%")]):  # winfix-r3:sysinfo
            self.assertEqual(quick.top_users("gpu"), [("a", "1 MB")])
            self.assertEqual(quick.top_users("cpu"), [("c", "3%")])
        with mock.patch.object(quick, "WIN", True), mock.patch.object(w, "cpu_ram_users", return_value=[]), \
                mock.patch.object(quick, "_win_top_users", return_value=[("b", "2%")]):
            self.assertEqual(quick.top_users("cpu"), [("b", "2%")])  # empty fast path falls back to psutil

    def test_gpu_row_ascii_on_win(self):  # winfix-r3:sysinfo
        import quick
        g = {"util": 5, "used": 1000, "total": 8000}
        with mock.patch.object(quick, "WIN", True), mock.patch.object(quick, "gpu_info", return_value=g), \
                mock.patch.object(quick, "batteries", return_value=[]), mock.patch.object(quick, "cpu_percent", return_value=1), \
                mock.patch("winsys.memory", return_value=(1 << 30, 8 << 30), create=True):
            rows = quick.system_card("gpu")["card"]["rows"]
        gpu = next(r for r in rows if r["label"] == "GPU")
        self.assertTrue(gpu["text"].isascii(), gpu["text"])

    def test_cpu_ram_real(self):
        try:
            import psutil  # noqa
        except ImportError:
            self.skipTest("no psutil")
        self.assertIsInstance(w.cpu_ram_users("ram"), list)


if __name__ == "__main__":
    unittest.main()
