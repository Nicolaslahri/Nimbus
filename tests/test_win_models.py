import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win_models  # noqa: E402


class WinModels(unittest.TestCase):
    def test_basename_windows_path_with_spaces(self):
        self.assertEqual(win_models.proc_basename(r"C:\Program Files\Ollama\ollama.exe"), "ollama")
        self.assertEqual(win_models.proc_basename(r"C:\Users\a b\AppData\Local\LM Studio\LM Studio.exe"), "LM Studio")
        self.assertEqual(win_models.proc_basename("/usr/bin/python3"), "python3")

    def test_compute_apps_na_memory(self):
        out = "1234, C:\\Program Files\\Ollama\\ollama.exe, [N/A]\n77, /usr/bin/llama-server, 5120\n88, llama-server, 100\nbad line\n"
        self.assertEqual(win_models.parse_compute_apps(out, keep_na=True), {"ollama": 0, "llama-server": 5220})
        # Linux behaviour unchanged: [N/A] rows are skipped
        self.assertEqual(win_models.parse_compute_apps(out), {"llama-server": 5220})

    def test_gpu_line(self):
        g = win_models.parse_gpu_line("NVIDIA GeForce RTX 4090, 12, 3000, 24564\n")
        self.assertEqual(g, {"name": "RTX 4090", "util": 12, "used": 3000, "total": 24564})
        self.assertIsNone(win_models.parse_gpu_line("NVIDIA GeForce RTX 4090, [N/A], 1, 2"))
        self.assertIsNone(win_models.parse_gpu_line(""))

    def test_ollama_host(self):
        f = lambda h: dict(win_models.local_servers({"OLLAMA_HOST": h} if h else {}, win=True))["Ollama"]
        self.assertEqual(f(""), "http://127.0.0.1:11434/v1")
        self.assertEqual(f("0.0.0.0:11500"), "http://127.0.0.1:11500/v1")
        self.assertEqual(f("192.168.0.9"), "http://192.168.0.9:11434/v1")
        self.assertEqual(f("http://box:9/"), "http://box:9/v1")
        self.assertIn("LM Studio", dict(win_models.local_servers({}, win=True)))

    def test_ollama_host_ipv6(self):
        f = win_models.ollama_url
        self.assertEqual(f("[::]:11434"), "http://127.0.0.1:11434/v1")
        self.assertEqual(f("[::1]:11434"), "http://[::1]:11434/v1")
        self.assertEqual(f("[::1]"), "http://[::1]:11434/v1")
        self.assertEqual(f("::"), "http://127.0.0.1:11434/v1")
        self.assertEqual(f("::1"), "http://[::1]:11434/v1")
        self.assertEqual(f("http://[fe80::1]:9/"), "http://[fe80::1]:9/v1")
        self.assertEqual(f("https://box"), "https://box:11434/v1")
        self.assertEqual(f(":11500"), "http://127.0.0.1:11500/v1")
        self.assertEqual(f("host:abc"), "http://127.0.0.1:11434/v1")

    def test_linux_servers_unchanged(self):
        want = [("Ollama", "http://127.0.0.1:11434/v1"), ("LM Studio", "http://127.0.0.1:1234/v1")]
        self.assertEqual(win_models.local_servers({"OLLAMA_HOST": "box:9"}, win=False), want)
        w = win_models.local_servers({"OLLAMA_HOST": "box:9"}, win=True)
        self.assertEqual(w[0], ("Ollama", "http://box:9/v1"))
        self.assertIn(("llama.cpp", "http://127.0.0.1:8080/v1"), w)

    def test_format_gpu_users(self):
        seen = {"ollama": 0, "chrome": 300, "blender": 4096, "dwm": 0}
        self.assertEqual(win_models.format_gpu_users(seen, 3), [("blender", "4.0 GB"), ("chrome", "300 MB"), ("dwm", "in use")])
        self.assertEqual(win_models.format_gpu_users({"ollama": 0}), [("ollama", "in use")])

    def test_top_users_gpu(self):
        import quick
        wddm = "1, C:\\Windows\\System32\\dwm.exe, [N/A]\n2, C:\\Program Files\\Ollama\\ollama.exe, [N/A]\n"
        with mock.patch.object(quick, "WIN", True), mock.patch.object(win_models, "nvidia_smi", return_value="smi"), \
                mock.patch.object(win_models, "run_smi", return_value=wddm):
            self.assertEqual(quick.top_users("gpu"), [("dwm", "in use"), ("ollama", "in use")])
        with mock.patch.object(quick, "WIN", False), mock.patch.object(win_models, "nvidia_smi", return_value="smi"), \
                mock.patch.object(win_models, "run_smi", return_value="1, /usr/bin/x, [N/A]\n2, /usr/bin/y, 2048\n"), \
                mock.patch.object(quick, "_proc_name", side_effect=lambda pid, n: os.path.basename(n)):
            self.assertEqual(quick.top_users("gpu"), [("y", "2.0 GB")])

    def test_nvidia_smi_system32_fallback(self):
        target = r"C:\Windows\System32\nvidia-smi.exe"
        with mock.patch.object(win_models, "_win", return_value=True), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch("os.path.isfile", side_effect=lambda p: p == target):
            self.assertEqual(win_models.nvidia_smi({"SystemRoot": r"C:\Windows"}), target)
        with mock.patch.object(win_models, "_win", return_value=False), mock.patch("shutil.which", return_value=None):
            self.assertIsNone(win_models.nvidia_smi({}))

    def test_run_smi_no_window_flag(self):
        with mock.patch.object(win_models, "_win", return_value=True), mock.patch("subprocess.run") as r:
            r.return_value.stdout = "x"
            win_models.run_smi("smi", ["-L"])
            self.assertEqual(r.call_args.kwargs["creationflags"], 0x08000000)
        with mock.patch("subprocess.run", side_effect=OSError):
            self.assertEqual(win_models.run_smi("smi", []), "")


if __name__ == "__main__":
    unittest.main()
