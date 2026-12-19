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
        self.assertEqual(win_models.parse_compute_apps(out), {"ollama": 0, "llama-server": 5220})

    def test_gpu_line(self):
        g = win_models.parse_gpu_line("NVIDIA GeForce RTX 4090, 12, 3000, 24564\n")
        self.assertEqual(g, {"name": "RTX 4090", "util": 12, "used": 3000, "total": 24564})
        self.assertIsNone(win_models.parse_gpu_line("NVIDIA GeForce RTX 4090, [N/A], 1, 2"))
        self.assertIsNone(win_models.parse_gpu_line(""))

    def test_ollama_host(self):
        f = lambda h: dict(win_models.local_servers({"OLLAMA_HOST": h} if h else {}))["Ollama"]
        self.assertEqual(f(""), "http://127.0.0.1:11434/v1")
        self.assertEqual(f("0.0.0.0:11500"), "http://127.0.0.1:11500/v1")
        self.assertEqual(f("192.168.0.9"), "http://192.168.0.9:11434/v1")
        self.assertEqual(f("http://box:9/"), "http://box:9/v1")
        self.assertIn("LM Studio", dict(win_models.local_servers({})))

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
