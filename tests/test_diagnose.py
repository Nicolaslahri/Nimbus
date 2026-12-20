import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import diagnose
import nimbusd


def ctx(**kw):
    base = dict(win=False, claude=None, claude_signed_in=False, servers=[], local_servers=[], keys=[], bridge_up=False,
                browser_exe=None, model="", models=[], config_path=None,
                probe=lambda url, key, to: ["m1", "m2"])
    base.update(kw)
    return base


def by_id(checks):
    return {c["id"]: c for c in checks}


class Phrases(unittest.TestCase):
    def test_matches(self):
        for t in ("test my setup", "Nimbus, check my setup", "run diagnostics", "is everything working?", "diagnose my setup",
                  "why isn't nimbus working", "self test", "health check", "can you test my setup please"):
            self.assertTrue(diagnose.wants_diagnose(t), t)

    def test_not_matches(self):
        for t in ("test the build", "check my email", "what's the weather", "set up a timer", "check the setup of the router in the doc"):
            self.assertFalse(diagnose.wants_diagnose(t), t)


class Errors(unittest.TestCase):
    def test_words(self):
        self.assertIn("API key", diagnose.friendly_error(urllib.error.HTTPError("u", 401, "x", {}, None)))
        self.assertIn("Nothing is listening", diagnose.friendly_error(ConnectionRefusedError(111, "Connection refused")))
        self.assertIn("did not answer", diagnose.friendly_error(TimeoutError("timed out")))
        self.assertIn("could not be found", diagnose.friendly_error(OSError("[Errno -2] Name or service not known")))
        self.assertNotIn("Errno", diagnose.friendly_error(ConnectionRefusedError(111, "Connection refused")))

    def test_connect_uses_it(self):
        with mock.patch.object(nimbusd, "_server_models", side_effect=ConnectionRefusedError(111, "Connection refused")):
            r = nimbusd.connect({}, "10.9.9.9:1")
        self.assertFalse(r["ok"])
        self.assertIn("Nothing is listening", r["error"])


class Checks(unittest.TestCase):
    def test_nothing_set_up(self):
        c = diagnose.run_checks(ctx(win=True))
        d = by_id(c)
        self.assertEqual(d["brain"]["status"], "fail")
        self.assertEqual(d["brain"]["fix"]["do"], "signin")
        self.assertEqual(c[0]["status"], "fail")  # worst first
        self.assertEqual(diagnose.summary(c)["fail"], 1)

    def test_claude_signed_in(self):
        d = by_id(diagnose.run_checks(ctx(win=True, claude="/x/claude", claude_signed_in=True)))
        self.assertEqual(d["brain"]["status"], "ok")
        self.assertEqual(d["claude"]["status"], "ok")

    def test_claude_not_signed_in_offers_signin(self):
        d = by_id(diagnose.run_checks(ctx(win=True, claude="/x/claude")))
        self.assertEqual(d["claude"]["status"], "warn")
        self.assertEqual(d["claude"]["fix"]["do"], "signin")
        self.assertEqual(d["brain"]["status"], "fail")

    def test_servers(self):
        def probe(url, key, to):
            if "bad" in url:
                raise ConnectionRefusedError(111, "Connection refused")
            return ["a"]
        d = by_id(diagnose.run_checks(ctx(win=True, probe=probe, local_servers=[("Ollama", "http://ollama/v1"), ("LM Studio", "http://bad-lms/v1")],
                                          servers=[{"url": "http://good/v1"}, {"url": "http://bad/v1", "name": "Home"}])))
        self.assertEqual(d["brain"]["status"], "ok")
        self.assertEqual(d["srv:http://ollama/v1"]["status"], "ok")
        self.assertNotIn("srv:http://bad-lms/v1", d)  # a local server that is not running is not a problem
        self.assertEqual(d["srv:http://bad/v1"]["status"], "fail")
        self.assertIn("Nothing is listening", d["srv:http://bad/v1"]["detail"])
        self.assertEqual(d["srv:http://bad/v1"]["fix"]["do"], "settings")

    def test_keys_never_leak(self):
        c = diagnose.run_checks(ctx(win=True, keys=[{"id": "openai", "name": "OpenAI", "has": True, "hint": "…abcd"}]))
        self.assertEqual(by_id(c)["brain"]["status"], "ok")
        self.assertNotIn("sk-", json.dumps(c))

    def test_browser(self):
        self.assertEqual(by_id(diagnose.run_checks(ctx(win=True, bridge_up=True)))["browser"]["status"], "ok")
        w = by_id(diagnose.run_checks(ctx(win=True, browser_exe="/usr/bin/google-chrome")))["browser"]
        self.assertEqual((w["status"], w["fix"]["do"]), ("warn", "extension"))
        self.assertEqual(by_id(diagnose.run_checks(ctx(win=True)))["browser"]["status"], "off")

    def test_model_gone(self):
        d = by_id(diagnose.run_checks(ctx(win=True, model="srv:x#y", models=[["claude-sonnet-5-5", "n", "Sonnet"]])))
        self.assertEqual(d["model"]["status"], "warn")

    def test_config(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "config.json")
            with open(p, "w") as f:
                f.write("{broken")
            self.assertEqual(by_id(diagnose.run_checks(ctx(win=True, config_path=p)))["config"]["status"], "fail")
            with open(p, "w") as f:
                f.write("{}")
            os.chmod(p, 0o644)
            self.assertEqual(by_id(diagnose.run_checks(ctx(config_path=p)))["config"]["status"], "warn")
            os.chmod(p, 0o600)
            self.assertEqual(by_id(diagnose.run_checks(ctx(config_path=p)))["config"]["status"], "ok")

    def test_slow_server_does_not_hang(self):
        import time
        t0 = time.time()
        diagnose.run_checks(ctx(win=True, servers=[{"url": "http://a/v1"}, {"url": "http://b/v1"}],
                                probe=lambda u, k, to: (time.sleep(0.3), ["m"])[1]))
        self.assertLess(time.time() - t0, 0.55)  # in parallel

    def test_ydotool(self):
        with mock.patch.object(diagnose.shutil, "which", return_value=None):
            d = by_id(diagnose.run_checks(ctx()))
        self.assertEqual(d["ydotool"]["status"], "fail")


class DaemonHook(unittest.TestCase):
    def test_ctx_complete(self):
        c = nimbusd.diagnose_ctx({}, False, "x")
        for k in ("win", "claude", "servers", "local_servers", "keys", "probe", "models", "config_path", "browser_exe"):
            self.assertIn(k, c)

    def test_setup_state_extras(self):
        s = nimbusd.setup_state({}, False)
        self.assertIn("browser_app", s)
        self.assertIsInstance(s["servers_found"], list)


if __name__ == "__main__":
    unittest.main()
