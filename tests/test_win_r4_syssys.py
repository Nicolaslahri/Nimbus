"""winfix-r4:models-sys: a dead LAN server never blocks the first call, the down map is persisted, sysinfo cold path."""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402
import quick  # noqa: E402
import win_apps  # noqa: E402
import win_sysinfo  # noqa: E402


class ColdProbe(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.dict(os.environ, {"NIMBUS_DATA": self._tmp.name})
        p.start()
        self.addCleanup(p.stop)
        nimbusd._found.clear()
        nimbusd._found.update(t=0.0, list=[])

    def settle(self):
        for _ in range(200):
            if not nimbusd._found.get("busy"):
                return
            time.sleep(0.02)

    def test_cold_call_returns_local_at_once_remote_joins_later(self):
        gate = threading.Event()

        def fake(url, key="", timeout=0.6):
            if "192.168" in url:
                gate.wait(3)
                raise OSError("no route")
            return ["local-m"]
        cfg = {"servers": [{"url": "http://192.168.0.62:8090/v1"}]}
        for fresh in (False, True):
            nimbusd._found.clear()
            nimbusd._found.update(t=0.0, list=[])
            gate.clear()
            with mock.patch.object(nimbusd, "LOCAL_SERVERS", [("L", "http://127.0.0.1:1/v1")]), \
                    mock.patch.object(nimbusd, "_server_models", fake):
                t = time.time()
                out = nimbusd.found_providers(cfg, fresh=fresh)
                self.assertLess(time.time() - t, 0.5)
                self.assertEqual([m["model"] for m in out], ["local-m"])
                gate.set()
                self.settle()

    def test_down_map_persisted_with_ttl(self):
        def fake(url, key="", timeout=0.6):
            raise OSError("no route")
        cfg = {"servers": [{"url": "http://192.168.0.99:8090/v1"}]}
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", []), mock.patch.object(nimbusd, "_server_models", fake):
            nimbusd.found_providers(cfg)
            self.settle()
        self.assertTrue(os.path.exists(nimbusd._down_file()))
        # a "restart": memory gone, the file says the server is down -> never asked
        calls = []
        nimbusd._found.clear()
        nimbusd._found.update(t=0.0, list=[])
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", []), \
                mock.patch.object(nimbusd, "_server_models", lambda *a, **k: calls.append(a) or ["m"]):
            nimbusd.found_providers(cfg)
            self.settle()
        self.assertEqual(calls, [])
        # older than 5 minutes: asked again
        import json
        with open(nimbusd._down_file(), "w") as f:
            json.dump({"http://192.168.0.99:8090/v1": time.time() - 400}, f)
        nimbusd._found.clear()
        nimbusd._found.update(t=0.0, list=[])
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", []), \
                mock.patch.object(nimbusd, "_server_models", lambda *a, **k: calls.append(a) or ["m"]):
            nimbusd.found_providers(cfg)
            self.settle()
        self.assertEqual(len(calls), 1)


class SysInfoCold(unittest.TestCase):
    def setUp(self):
        win_sysinfo._cache.clear()

    def test_pdh_before_nvidia_smi(self):
        with mock.patch.object(win_sysinfo, "pdh_gpu_memory", return_value={42: 900}), \
                mock.patch.object(win_sysinfo, "proc_name", return_value="game"), \
                mock.patch.object(win_sysinfo.subprocess, "run", side_effect=AssertionError("smi ran")), \
                mock.patch.object(win_sysinfo.shutil, "which", return_value="nvidia-smi"):
            self.assertEqual(win_sysinfo.gpu_users(), [("game", "900 MB")])

    def test_smi_fallback_when_pdh_missing(self):
        class R:
            stdout = b"4000000, app.exe, 512\n"
        with mock.patch.object(win_sysinfo, "pdh_gpu_memory", return_value=None), \
                mock.patch.object(win_sysinfo.subprocess, "run", return_value=R()), \
                mock.patch.object(win_sysinfo.shutil, "which", return_value="nvidia-smi"):
            self.assertEqual(win_sysinfo.gpu_users(), [("app", "512 MB")])

    def test_cpu_sample_window_is_short(self):
        snaps = [{1: ("a.exe", 1.0, 100)}, {1: ("a.exe", 1.02, 100)}]
        fake = mock.Mock(snapshot=mock.Mock(side_effect=snaps))
        with mock.patch.dict(sys.modules, {"win_ntquery": fake}):
            t = time.monotonic()
            win_sysinfo._nt_cpu_ram("cpu")
            self.assertLess(time.monotonic() - t, 0.09)


class TopRule(unittest.TestCase):
    def test_most_memory_phrases(self):
        for text, focus in (("what uses the most memory", "memory"), ("what uses the most cpu", "cpu"),
                            ("which app is using the most memory", "memory"), ("what is eating my ram", "ram"),
                            ("what's using the most ram?", "ram"), ("which process uses the most cpu", "cpu"),
                            ("what is using the most memory on my pc", "memory")):
            r = quick.match(text)
            self.assertIsNotNone(r, text)
            self.assertEqual((r[1]["do"], r[1].get("focus"), r[1].get("top")), ("system", focus, True), text)


class AppsFindStale(unittest.TestCase):
    def setUp(self):
        win_apps._cache.update(at=0.0, entries=[])
        win_apps._cache.pop("busy", None)

    def test_empty_cache_find_uses_lnk_scan_not_slow_build(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, "Cool App.lnk"), "w").close()
            gate = threading.Event()

            def slow():
                gate.wait(3)
                return []
            with mock.patch.object(win_apps, "_roots", lambda: [d]), mock.patch.object(win_apps, "_start_apps", slow):
                t = time.time()
                e = win_apps.find("cool app")
                self.assertLess(time.time() - t, 0.5)
                self.assertIsNotNone(e)
                self.assertEqual(e.kind, "lnk")
                gate.set()
                for _ in range(100):
                    if not win_apps._cache.get("busy"):
                        break
                    time.sleep(0.02)

    def test_stale_cache_used_and_refreshed_in_background(self):
        old = [win_apps.Entry("old app", "lnk", "C:\\o.lnk")]
        win_apps._cache.update(at=time.time() - 9999, entries=old)
        gate = threading.Event()

        def slow():
            gate.wait(3)
            return [win_apps.Entry("new app", "aumid", "X!App")]
        with mock.patch.object(win_apps, "_roots", lambda: []), mock.patch.object(win_apps, "_start_apps", slow):
            t = time.time()
            self.assertEqual(win_apps.find("old app"), old[0])
            self.assertLess(time.time() - t, 0.5)
            gate.set()
            for _ in range(100):
                if not win_apps._cache.get("busy"):
                    break
                time.sleep(0.02)
            self.assertIsNotNone(win_apps.find("new app"))


if __name__ == "__main__":
    unittest.main()
