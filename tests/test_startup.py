"""Start-up speed work: lazyboot (lazy regexes and imports), discovery_cache, and that the daemon still says "ready"
with the same content through nimbusd_boot.py as through nimbusd.py."""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from tests import tmp_profile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import lazyboot  # noqa: E402
import discovery_cache  # noqa: E402


def py(code: str, env=None) -> str:
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **(env or {})})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class LazyPatternTests(unittest.TestCase):
    def setUp(self):
        lazyboot.install()

    def tearDown(self):
        lazyboot.uninstall()

    def test_project_code_gets_lazy_patterns_that_behave_like_real_ones(self):
        p = re.compile(r"(?P<n>\d+)\s*(min|sec)", re.I)
        self.assertIsInstance(p, lazyboot.LazyPattern)
        self.assertEqual(lazyboot.pending()["patterns"] >= 1, True)
        self.assertEqual(p.pattern, r"(?P<n>\d+)\s*(min|sec)")
        self.assertEqual(p.flags & re.I, re.I)
        m = p.search("in 5 MIN")
        self.assertEqual(m.group("n"), "5")
        self.assertEqual(p.groupindex, {"n": 1})
        self.assertEqual(p.sub("X", "1 min 2 sec"), "X X")
        self.assertEqual([m.group(0) for m in p.finditer("1 min 2 sec")], ["1 min", "2 sec"])
        self.assertEqual(p.findall("1 min"), [("1", "min")])
        self.assertTrue(p.fullmatch("3 sec"))
        self.assertIsNone(p.match("x 3 sec"))
        self.assertEqual(re.compile(r"[,;]").split("a,b;c"), ["a", "b", "c"])

    def test_standard_library_callers_get_real_patterns(self):
        import fnmatch
        self.assertIsInstance(fnmatch.translate("*.py"), str)
        # a call made on behalf of non-project code compiles for real
        code = compile("import re\nresult = re.compile('a+')", os.path.join(os.sep, "elsewhere", "x.py"), "exec")
        ns: dict = {}
        exec(code, ns)
        self.assertNotIsInstance(ns["result"], lazyboot.LazyPattern)

    def test_bad_pattern_raises_when_used_not_when_made(self):
        p = re.compile(r"(unclosed")
        with self.assertRaises(re.error):
            p.search("x")

    def test_warm_compiles_everything_and_uninstalls(self):
        p = re.compile(r"warm(me)")
        self.assertIsNone(p._p)
        lazyboot.warm()
        self.assertIsNotNone(p._p)
        self.assertIs(re.compile, lazyboot._real_compile)

    def test_warm_async_is_a_no_op_when_not_installed(self):
        lazyboot.uninstall()
        before = threading.active_count()
        lazyboot.warm_async()
        self.assertEqual(threading.active_count(), before)


class LazyModuleTests(unittest.TestCase):
    def test_heavy_modules_wait_until_used_and_a_second_import_does_not_load_them(self):
        out = py("""
import sys, json
import lazyboot; lazyboot.install()
import urllib.request
import urllib.request as again
import email.header, email.utils, imaplib
from PIL import Image
import glob
before = {n: n in sys.modules for n in ("http.client", "ssl")}
state = lazyboot.pending()["modules"]
ua = urllib.request.Request("http://x").full_url      # use it: loads for real
after = {n: n in sys.modules for n in ("http.client", "ssl")}
print(json.dumps([before, sorted(state), after, type(urllib.request).__name__, hasattr(Image, "open")]))
""")
        before, state, after, kind, has_open = json.loads(out)
        self.assertEqual(before, {"http.client": False, "ssl": False})
        self.assertIn("urllib.request", state)
        self.assertIn("PIL.Image", state)
        self.assertEqual(after["http.client"], True)
        self.assertEqual(kind, "module")
        self.assertTrue(has_open)

    def test_daemon_import_leaves_heavy_modules_unloaded_until_warm(self):
        out = py("""
import sys, json
import lazyboot; lazyboot.install()
import nimbusd
a = lazyboot.pending()
a_heavy = [n for n in ("http.client", "ssl", "imaplib") if n in sys.modules and type(sys.modules[n]).__name__ != "_LazyModule" and n != "ssl"]
lazyboot.warm()
b = lazyboot.pending()
print(json.dumps([a["patterns"], a["modules"], b["patterns"], b["modules"], "http.client" in sys.modules]))
""")
        a_pat, a_mods, b_pat, b_mods, http_loaded = json.loads(out)
        self.assertGreater(a_pat, 50)
        self.assertIn("urllib.request", a_mods)
        self.assertEqual(b_pat, 0)
        self.assertEqual(b_mods, [])
        self.assertTrue(http_loaded)

    def test_lazy_package_keeps_submodules_importable(self):
        out = py("""
import lazyboot; lazyboot.install()
import editing
import editing.core
has = hasattr(editing, "COMMANDS")
print(type(editing).__name__, has, type(editing).__name__)
""")
        self.assertEqual(out, "module True module")


class DiscoveryCacheTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "discovery.json")
        discovery_cache._released = False
        discovery_cache._deferred.clear()
        discovery_cache.configure(self.path)

    def tearDown(self):
        discovery_cache.configure("")
        discovery_cache._released = False

    def test_put_get_round_trip_and_survives_reload(self):
        discovery_cache.put("cli", "codex", {"path": None})
        discovery_cache.put("cli", "mcode", {"path": "/x/mcode"})
        discovery_cache.configure(self.path)
        self.assertEqual(discovery_cache.get("cli", "mcode"), {"path": "/x/mcode"})
        self.assertEqual(discovery_cache.get("cli", "codex"), {"path": None})
        self.assertIsNone(discovery_cache.get("cli", "nope"))

    def test_unconfigured_cache_does_nothing(self):
        discovery_cache.configure("")
        discovery_cache.put("a", "b", 1)
        self.assertIsNone(discovery_cache.get("a", "b"))

    def test_defer_runs_after_release_then_callback(self):
        order = []
        done = threading.Event()
        discovery_cache.defer(lambda: order.append("one"))
        discovery_cache.defer(lambda: (_ for _ in ()).throw(RuntimeError("boom")))  # must not stop the rest
        discovery_cache.defer(lambda: order.append("two"))
        time.sleep(0.05)
        self.assertEqual(order, [])
        discovery_cache.release(then=lambda: (order.append("then"), done.set()))
        self.assertTrue(done.wait(5))
        self.assertEqual(order, ["one", "two", "then"])
        discovery_cache.defer(lambda: order.append("late"))  # after release: straight away
        time.sleep(0.2)
        self.assertEqual(order[-1], "late")


class DiscoveryUseTests(unittest.TestCase):
    def setUp(self):
        import nimbusd
        self.n = nimbusd
        self.dir = tempfile.mkdtemp()
        discovery_cache._released = False
        discovery_cache._deferred.clear()
        discovery_cache.configure(os.path.join(self.dir, "discovery.json"))

    def tearDown(self):
        discovery_cache.configure("")
        discovery_cache._released = False
        discovery_cache._deferred.clear()
        self.n._CLI_ASKED.discard("zz-tool")
        self.n._FIND_CACHE.pop("zz-tool", None)
        self.n._found.update(t=0.0, list=[])

    def test_find_cli_answers_from_last_run_then_verifies(self):
        exe = os.path.join(self.dir, "zz-tool")
        open(exe, "w").close()
        discovery_cache.put("cli", "zz-tool", {"path": exe})
        self.assertEqual(self.n.find_cli("zz-tool"), exe)  # no search needed
        self.assertEqual(len(discovery_cache._deferred), 1)  # the real search is queued for after "ready"
        os.remove(exe)
        self.assertIsNone(self.n.find_cli("zz-tool", verify=True))  # the check notices it is gone
        self.assertEqual(discovery_cache.get("cli", "zz-tool"), {"path": None})

    def test_find_cli_ignores_a_saved_path_that_no_longer_exists(self):
        discovery_cache.put("cli", "zz-tool", {"path": os.path.join(self.dir, "gone")})
        self.assertIsNone(self.n.find_cli("zz-tool"))
        self.assertEqual(discovery_cache._deferred, [])

    def test_found_providers_from_cache_never_stores_keys(self):
        cfg = {"servers": [{"url": "http://10.255.255.1:1/v1", "key": "SECRET-KEY"}]}
        sig = json.dumps([self.n.LOCAL_SERVERS, sorted(["http://10.255.255.1:1/v1"])])
        entry = {"id": "srv:x#m", "name": "m · s", "icon": "dns", "url": "http://10.255.255.1:1/v1", "model": "m", "vision": True}
        discovery_cache.put("servers", "found", {"sig": sig, "list": [entry]})
        t0 = time.time()
        got = self.n.found_providers(cfg)
        self.assertLess(time.time() - t0, 0.5)  # no probe of the unreachable server first
        self.assertEqual(got[0]["model"], "m")
        self.assertEqual(got[0]["key"], "SECRET-KEY")  # re-attached from the config
        self.assertEqual(len(discovery_cache._deferred), 1)
        with open(discovery_cache._path, encoding="utf-8") as f:
            self.assertNotIn("SECRET-KEY", f.read())

    def test_found_providers_cache_is_ignored_when_servers_changed(self):
        discovery_cache.put("servers", "found", {"sig": "other", "list": [{"id": "stale", "url": "u"}]})
        self.n._found.update(t=0.0, list=[])
        got = self.n.found_providers({"servers": []})  # only probes 127.0.0.1 (refused instantly)
        self.assertNotIn("stale", [g["id"] for g in got])


class ReadyEventTests(unittest.TestCase):
    """The daemon, started both ways, says ready with the same content."""

    def run_daemon(self, script: str, cfgdir: str, cachedir: str) -> dict:
        env = {**os.environ, **tmp_profile.profile_env(os.path.dirname(cfgdir)), "XDG_CONFIG_HOME": cfgdir, "APPDATA": cfgdir, "LOCALAPPDATA": cachedir, "XDG_CACHE_HOME": cachedir}
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env, cwd=ROOT, text=True)
        try:
            for line in p.stdout:
                o = json.loads(line)
                if o["ev"] == "ready":
                    return o["data"]
        finally:
            p.stdout.close()
            try:
                p.stdin.write('{"cmd":"quit"}\n')
                p.stdin.flush()
            except OSError:
                pass
            time.sleep(0.2)
            p.kill()
            p.wait()
            p.stdin.close()
        self.fail("no ready event")

    def test_ready_is_the_same_through_the_boot_script(self):
        cfg = tempfile.mkdtemp()
        os.makedirs(os.path.join(cfg, "nimbus"))
        s = socket_free_port()
        with open(os.path.join(cfg, "nimbus", "config.json"), "w") as f:
            json.dump({"model": "p1", "port": s, "providers": [
                {"id": "p1", "name": "P1", "url": "http://127.0.0.1:9/v1", "model": "m"}]}, f)
        cache = tempfile.mkdtemp()
        a = self.run_daemon("nimbusd.py", cfg, cache)
        b = self.run_daemon("nimbusd_boot.py", cfg, cache)  # (also the second start: discovery file now exists)
        c = self.run_daemon("nimbusd_boot.py", cfg, cache)
        for d in (b, c):
            self.assertEqual(a["model"], d["model"])
            self.assertEqual(a["models"], d["models"])
            self.assertEqual(a["setup"], d["setup"])
            self.assertEqual(a["keys"], d["keys"])
        self.assertTrue(os.path.isfile(os.path.join(cfg, "nimbus", "discovery.json")))


def socket_free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    unittest.main()
