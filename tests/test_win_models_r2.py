"""winfix-r2:models: fast model probes, sign-in lockout reset, CLI auth matching, .exe over .cmd."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nimbusd  # noqa: E402


class FoundProviders(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()  # winfix-r4:models-sys  the down map is persisted: keep it off the real state dir
        self.addCleanup(self._tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"NIMBUS_DATA": self._tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        nimbusd._found.clear()
        nimbusd._found.update(t=0.0, list=[])

    def settle(self):
        for _ in range(100):
            if not nimbusd._found.get("busy"):
                return
            time.sleep(0.02)

    def test_probes_parallel_and_short_local_timeout(self):
        seen = []

        def fake(url, key="", timeout=0.6):
            seen.append((url, timeout))
            time.sleep(0.3)
            raise OSError("refused")
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", [("a", "http://127.0.0.1:1/v1"), ("b", "http://localhost:2/v1"),
                                                           ("c", "http://127.0.0.1:3/v1")]), \
                mock.patch.object(nimbusd, "_server_models", fake):
            t = time.time()
            self.assertEqual(nimbusd.found_providers({}), [])
            self.assertLess(time.time() - t, 0.8)  # parallel: ~0.3, not 0.9
        self.assertTrue(all(to <= 0.2 for _, to in seen))

    def test_remote_keeps_longer_timeout(self):
        self.assertGreater(nimbusd._probe_timeout("http://192.168.0.62:8090/v1"), 1)

    def test_cache_keyed_by_cfg(self):
        calls = []

        def fake(url, key="", timeout=0.6):
            calls.append(url)
            return ["m"]
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", []), mock.patch.object(nimbusd, "_server_models", fake):
            nimbusd.found_providers({"servers": [{"url": "http://x/v1"}]})
            self.settle()
            a = nimbusd.found_providers({"servers": [{"url": "http://x/v1"}]})
            self.assertEqual(len(calls), 1)
            nimbusd.found_providers({"servers": [{"url": "http://y/v1"}]})
            self.settle()
            b = nimbusd.found_providers({"servers": [{"url": "http://y/v1"}]})
            self.assertEqual(len(calls), 2)
            self.assertNotEqual(a[0]["url"], b[0]["url"])


class SignedOut(unittest.TestCase):
    def test_success_resets_lockout(self):
        it = nimbusd.Intent({})
        it.signed_out_until = 0.0
        it.signed_out_until = time.time() + 300
        it.signed_in()
        self.assertEqual(it.signed_out_until, 0.0)

    def test_ask_claude_success_resets(self):
        it = nimbusd.Intent({})
        it.gate = mock.Mock(alive=lambda: True, ask=lambda m: {"to_nimbus": True})
        it.signed_out_until = 0.0
        it.signed_out_shown = True
        it._ask_claude("x")
        self.assertFalse(it.signed_out_shown)

    def test_stderr_matching(self):
        m = nimbusd.NOT_SIGNED_IN_ERR
        self.assertTrue(m.search("Error: Not logged in. Please run /login"))
        self.assertTrue(m.search("Invalid API key"))
        self.assertFalse(m.search("author of this file; unauthorized path /tmp/author"))
        self.assertFalse(m.search("authorize.js: ENOENT"))


class FindCli(unittest.TestCase):
    def test_exe_beats_cmd(self):
        with tempfile.TemporaryDirectory() as d:
            for n in ("claude.cmd", "claude.exe"):
                open(os.path.join(d, n), "w").close()
            nimbusd._FIND_CACHE.clear()
            with mock.patch.object(nimbusd, "WIN", True), \
                    mock.patch("shutil.which", return_value=os.path.join(d, "claude.cmd")):
                self.assertTrue(nimbusd.find_cli("claude").endswith("claude.exe"))
            nimbusd._FIND_CACHE.clear()
            with mock.patch.object(nimbusd, "WIN", True), mock.patch("shutil.which", return_value=None), \
                    mock.patch("os.path.expanduser", return_value=d), \
                    mock.patch.dict(os.environ, {"APPDATA": d}):
                os.makedirs(os.path.join(d, ".local", "bin"), exist_ok=True)
                for n in ("claude.cmd", "claude.exe", "claude.bat"):
                    open(os.path.join(d, ".local", "bin", n), "w").close()
                self.assertTrue(nimbusd.find_cli("claude").endswith("claude.exe"))
            nimbusd._FIND_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
