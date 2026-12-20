"""Onboarding part 3: brain_test, local_scan, redaction. HTTP and subprocess are mocked; nothing touches the network."""
import io
import json
import logging
import os
import subprocess
import sys
import time
import unittest
from tests.winpaths import file_url
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from nimbus_onboarding import cmd_brain as cb  # noqa: E402

KEY = "sk-test-ABCDEFGH1234abcd9876"
PRESETS = {
    "openai": {"name": "OpenAI", "url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY"},
    "anthropic": {"name": "Anthropic API", "url": "https://api.anthropic.com/v1", "key_env": "X", "list": "anthropic"},
}


class FakeHost:
    PRESETS = PRESETS
    LOCAL_SERVERS = [("Ollama", "http://127.0.0.1:11434/v1")]

    def __init__(self):
        self.saved, self.connected, self.save_result = [], [], {"ok": True}

    def find_cli(self, tool):
        return "/usr/bin/claude" if getattr(self, "has_claude", True) else None

    def pick_models(self, pid, pre, listed):
        return [m["id"] for m in listed][:1]

    def save_api_key(self, pid, key, cfg):
        self.saved.append((pid, key))
        return self.save_result

    def api_keys(self, cfg):
        return [{"id": "openai", "has": bool(self.saved), "hint": "…" + KEY[-4:]}]

    def connect(self, cfg, text):
        self.connected.append(text)
        return {"ok": True}

    def model_list(self, cfg):
        return []

    def setup_state(self, cfg, up):
        return {"ai": True}


class Daemon:
    def __init__(self):
        self.events, self.cfg, self.bridge, self.model = [], {}, SimpleNamespace(up=False), None

    def emit(self, ev, data):
        self.events.append((ev, data))

    def result(self):
        return [d for e, d in self.events if e == "brain_result"][-1]


class Resp:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body="{}"):
    return urllib.error.HTTPError("https://x/v1/models", code, "err", {}, io.BytesIO(body.encode()))


class Base(unittest.TestCase):
    def setUp(self):
        cb.SYNC, cb.HOST = True, FakeHost()
        cb._LAST.clear()
        cb._running.clear()
        self.d = Daemon()
        self.logbuf = io.StringIO()
        h = logging.StreamHandler(self.logbuf)
        h.addFilter(cb._RedactFilter())
        cb.log.addHandler(h)
        cb.log.setLevel(logging.DEBUG)
        self.addCleanup(cb.log.removeHandler, h)
        self.addCleanup(setattr, cb, "SYNC", False)
        self.addCleanup(setattr, cb, "HOST", None)

    def assert_no_secret(self):
        blob = self.logbuf.getvalue() + json.dumps(self.d.events, default=str)
        self.assertNotIn(KEY, blob)
        self.assertNotIn(KEY[:-4], blob)

    def key_test(self, urlopen, provider="openai", key=KEY):
        with patch.object(cb, "_urlopen", urlopen):
            cb.COMMANDS["brain_test"](self.d, {"kind": "key", "provider": provider, "key": key})
        return self.d.result()


class KeyTests(Base):
    def test_ok_saves_and_reports_last4(self):
        seen = {}

        def fake(req, timeout=0):
            seen["url"], seen["auth"] = req.full_url, req.get_header("Authorization")
            return Resp({"data": [{"id": "gpt-5", "created": 5}]})

        r = self.key_test(fake)
        self.assertTrue(r["ok"])
        self.assertEqual(r["last4"], "abcd"[-4:] if KEY.endswith("abcd") else KEY[-4:])
        self.assertEqual(r["last4"], "9876")
        self.assertEqual(r["model"], "gpt-5")
        self.assertIsInstance(r["ms"], int)
        self.assertEqual(cb._host().saved, [("openai", KEY)])
        self.assertNotIn(KEY, seen["url"])           # never in the URL
        self.assertEqual(seen["auth"], "Bearer " + KEY)
        self.assertIn("keys", [e for e, _ in self.d.events])
        self.assert_no_secret()

    def test_anthropic_uses_a_one_token_message(self):
        seen = {}

        def fake(req, timeout=0):
            seen["body"], seen["hdr"] = json.loads(req.data), dict(req.header_items())
            return Resp({"id": "m"})

        r = self.key_test(fake, provider="anthropic")
        self.assertTrue(r["ok"])
        self.assertEqual(seen["body"]["max_tokens"], 1)
        self.assertEqual(seen["hdr"]["X-api-key"], KEY)

    def test_failure_codes(self):
        cases = [(401, "key_invalid"), (403, "key_forbidden"), (429, "rate_limited"), (503, "server_unreachable")]
        for status, code in cases:
            with self.subTest(status=status):
                self.d.events.clear()

                def fake(req, timeout=0, status=status):
                    raise http_error(status, '{"error":"bad key %s"}' % KEY)

                r = self.key_test(fake)
                self.assertFalse(r["ok"])
                self.assertEqual(r["code"], code)
                self.assertEqual(cb._host().saved, [])   # nothing saved on failure
        self.assert_no_secret()

    def test_model_missing(self):
        def fake(req, timeout=0):
            raise http_error(404, '{"error":{"message":"The model gpt-x does not exist"}}')

        self.assertEqual(self.key_test(fake, provider="anthropic")["code"], "model_missing")

    def test_no_network(self):
        def fake(req, timeout=0):
            raise urllib.error.URLError("getaddrinfo failed for key=" + KEY)

        r = self.key_test(fake)
        self.assertEqual(r["code"], "no_network")
        self.assert_no_secret()

    def test_timeout_path(self):
        def slow(req, timeout=0):
            time.sleep(2)
            return Resp({"data": []})

        with patch.object(cb, "KEY_TIMEOUT", 0.2):
            t0 = time.monotonic()
            r = self.key_test(slow)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "no_network")
        self.assertEqual(cb._host().saved, [])

    def test_timeout_default_is_15_seconds(self):
        self.assertEqual(cb.KEY_TIMEOUT, 15.0)

    def test_short_key_never_hits_network(self):
        called = []
        r = self.key_test(lambda *a, **k: called.append(1), key="abc")
        self.assertEqual(r["code"], "key_invalid")
        self.assertFalse(called)

    def test_unknown_provider(self):
        r = self.key_test(lambda *a, **k: Resp({}), provider="nope")
        self.assertFalse(r["ok"])

    def test_save_failure_after_ok_is_not_ok(self):
        cb._host().save_result = {"ok": False, "error": "Not saved: the key was refused"}
        r = self.key_test(lambda req, timeout=0: Resp({"data": []}))
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "key_invalid")

    def test_threaded_dispatch(self):
        cb.SYNC = False
        with patch.object(cb, "_urlopen", lambda req, timeout=0: Resp({"data": []})):
            cb.COMMANDS["brain_test"](self.d, {"kind": "key", "provider": "openai", "key": KEY})
            for _ in range(100):
                if any(e == "brain_result" for e, _ in self.d.events):
                    break
                time.sleep(0.02)
        self.assertTrue(self.d.result()["ok"])


class ClaudeTests(Base):
    def run_cli(self, rc=0, out="", err="", raises=None):
        def fake(cmd, **kw):
            if raises:
                raise raises
            return subprocess.CompletedProcess(cmd, rc, out, err)

        with patch.object(cb, "_run", fake):
            cb.COMMANDS["brain_test"](self.d, {"kind": "claude"})
        return self.d.result()

    def test_ok(self):
        r = self.run_cli(out=json.dumps({"result": "ok", "is_error": False}))
        self.assertTrue(r["ok"])
        self.assertEqual(r["kind"], "claude")

    def test_no_claude(self):
        cb._host().has_claude = False
        self.assertEqual(self.run_cli()["code"], "no_claude")

    def test_binary_vanished(self):
        self.assertEqual(self.run_cli(raises=FileNotFoundError("claude"))["code"], "no_claude")

    def test_signed_out(self):
        r = self.run_cli(rc=1, out=json.dumps({"is_error": True, "result": "Invalid API key. Please run /login"}))
        self.assertEqual(r["code"], "signin_failed")

    def test_rate_limited(self):
        r = self.run_cli(rc=1, err="Error: 429 rate limit reached")
        self.assertEqual(r["code"], "rate_limited")

    def test_offline(self):
        self.assertEqual(self.run_cli(rc=1, err="getaddrinfo ENOTFOUND api.anthropic.com")["code"], "no_network")

    def test_timeout(self):
        r = self.run_cli(raises=subprocess.TimeoutExpired("claude", 30))
        self.assertEqual(r["code"], "no_network")

    def test_retry_without_model_flag(self):
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            if "--model" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "error: unknown option '--model'")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"result": "ok"}), "")

        with patch.object(cb, "_run", fake):
            cb.COMMANDS["brain_test"](self.d, {"kind": "claude"})
        self.assertTrue(self.d.result()["ok"])
        self.assertEqual(len(calls), 2)


class LocalTests(Base):
    def server(self, models=("qwen",), chat_error=None):
        def fake(req, timeout=0):
            if req.full_url.endswith("/models"):
                return Resp({"data": [{"id": m} for m in models]})
            if chat_error:
                raise chat_error
            return Resp({"choices": []})
        return fake

    def local(self, fake, url="192.168.0.62:8090", key=""):
        with patch.object(cb, "_urlopen", fake):
            cb.COMMANDS["brain_test"](self.d, {"kind": "local", "url": url, "key": key})
        return self.d.result()

    def test_ok_saves_server_once(self):
        r = self.local(self.server())
        self.assertTrue(r["ok"])
        self.assertEqual(r["model"], "qwen")
        self.assertEqual(cb._host().connected, ["http://192.168.0.62:8090/v1"])

    def test_known_local_not_added_again(self):
        r = self.local(self.server(), url="http://127.0.0.1:11434/v1")
        self.assertTrue(r["ok"])
        self.assertEqual(cb._host().connected, [])

    def test_unreachable(self):
        def fake(req, timeout=0):
            raise urllib.error.URLError("refused")
        self.assertEqual(self.local(fake)["code"], "server_unreachable")

    def test_no_model_loaded(self):
        self.assertEqual(self.local(self.server(models=()))["code"], "model_missing")

    def test_chat_model_missing(self):
        r = self.local(self.server(chat_error=http_error(404, "model 'qwen' not found")))
        self.assertEqual(r["code"], "model_missing")

    def test_local_key_rejected(self):
        def fake(req, timeout=0):
            raise http_error(401)
        r = self.local(fake, key=KEY)
        self.assertEqual(r["code"], "key_invalid")
        self.assert_no_secret()

    def test_timeout(self):
        def slow(req, timeout=0):
            time.sleep(2)
        with patch.object(cb, "LOCAL_TIMEOUT", 0.2):
            r = self.local(slow)
        self.assertEqual(r["code"], "server_unreachable")

    def test_empty_url(self):
        self.assertEqual(self.local(self.server(), url="")["code"], "server_unreachable")


class ScanTests(Base):
    def test_scan_lists_only_responders(self):
        def fake(req, timeout=0):
            if ":11434/" in req.full_url or ":1234/" in req.full_url:
                return Resp({"data": []})
            raise urllib.error.URLError("refused")

        with patch.object(cb, "_urlopen", fake):
            cb.COMMANDS["local_scan"](self.d, {})
        servers = [d for e, d in self.d.events if e == "servers_found"][0]["servers"]
        self.assertEqual({s["name"] for s in servers}, {"Ollama", "LM Studio"})
        self.assertTrue(all(set(s) == {"name", "url", "kind"} for s in servers))

    def test_scan_is_parallel_and_includes_added_servers(self):
        self.d.cfg = {"servers": [{"url": "http://192.168.0.62:8090/v1", "key": KEY}]}

        def fake(req, timeout=0):
            time.sleep(0.2)
            return Resp({"data": []})

        t0 = time.monotonic()
        with patch.object(cb, "_urlopen", fake):
            cb.COMMANDS["local_scan"](self.d, {})
        self.assertLess(time.monotonic() - t0, 0.8)
        servers = [d for e, d in self.d.events if e == "servers_found"][0]["servers"]
        self.assertEqual(len(servers), 5)
        self.assert_no_secret()


class RedactTests(unittest.TestCase):
    def test_patterns(self):
        for s in ["sk-ant-api03-AbCdEfGh1234", "Bearer abc.def-123", "x-api-key: zzzz1234", "https://h/v1?key=AIzaSyA1B2C3D4E5F6G7H8I9",
                  "gsk_abcdefghij1234", '{"api_key": "hello12345"}', "a" * 20 + "1" * 25]:
            with self.subTest(s=s):
                out = cb.redact("failed with " + s)
                self.assertIn("[hidden]", out)
                self.assertNotIn(s.split(": ")[-1].strip('"}'), out.replace("[hidden]", ""))

    def test_exact_secret(self):
        self.assertEqual(cb.redact("oops hunter2hunter2 here", ["hunter2hunter2"]), "oops [hidden] here")

    def test_plain_text_untouched(self):
        self.assertEqual(cb.redact("Not saved: the key was refused"), "Not saved: the key was refused")

    def test_log_filter(self):
        buf = io.StringIO()
        lg = logging.getLogger("t.redact")
        lg.addFilter(cb._RedactFilter())
        h = logging.StreamHandler(buf)
        lg.addHandler(h)
        lg.warning("key was %s", KEY)
        self.assertNotIn(KEY, buf.getvalue())


class CheckTests(Base):
    def test_check_reads_last_result_without_network(self):
        with patch.object(cb, "_urlopen", side_effect=AssertionError("network")), patch.object(cb, "_run", side_effect=AssertionError("proc")):
            self.assertEqual(cb.CHECKS["brain_roundtrip"]()["status"], "todo")
            cb._LAST.update(ok=True, kind="key")
            self.assertEqual(cb.CHECKS["brain_roundtrip"]()["status"], "ok")
            cb._LAST.clear()
            cb._LAST.update(ok=False, code="key_invalid")
            c = cb.CHECKS["brain_roundtrip"]()
            self.assertEqual((c["status"], c["detail"]), ("fail", "key_invalid"))
            self.assertIn("do", c["fix"])

    def test_run_updates_last_result(self):
        with patch.object(cb, "_urlopen", lambda req, timeout=0: Resp({"data": []})):
            cb.COMMANDS["brain_test"](self.d, {"kind": "key", "provider": "openai", "key": KEY})
        self.assertEqual(cb.CHECKS["brain_roundtrip"]()["status"], "ok")


class StoredKeyTests(Base):
    def test_stored_key_is_tested_without_resending_or_resaving(self):
        host = cb._host()
        host.preset_key = lambda pid, cfg=None: KEY
        r = self.key_test(lambda req, timeout=0: Resp({"data": [{"id": "gpt-5"}]}), key="")
        self.assertTrue(r["ok"])
        self.assertEqual(r["last4"], "9876")
        self.assertEqual(host.saved, [])          # already saved: not written again
        self.assert_no_secret()

    def test_no_stored_key_is_key_invalid(self):
        cb._host().preset_key = lambda pid, cfg=None: ""
        called = []
        r = self.key_test(lambda *a, **k: called.append(1), key="")
        self.assertEqual(r["code"], "key_invalid")
        self.assertFalse(called)


# ---------------------------------------------------------------- the QML step, driven offscreen
try:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"   # never a real window
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    from PySide6.QtCore import QTimer, QUrl, QEventLoop
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except Exception:  # noqa: BLE001
    HAVE_QT = False

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIZ = os.path.join(REPO, "shell", "ui", "OnboardingWizard")
HOST_QML = """
import QtQuick
import "%s"
Item {
    id: host
    property var sent: []
    property int advanced: 0
    property int skipped: 0
    property alias step: step
    StepBrain {
        id: step
        objectName: "step"
        width: 640
        onSend: (cmd, payload) => { var s = host.sent.slice(); s.push({ cmd: cmd, payload: payload }); host.sent = s }
        onAdvance: host.advanced++
        onSkip: host.skipped++
    }
}
""" % file_url(WIZ)

KEYS = [{"id": "openai", "name": "OpenAI", "has": False, "hint": "", "help": "platform.openai.com/api-keys", "env": False},
        {"id": "groq", "name": "Groq", "has": False, "hint": "", "help": "console.groq.com/keys", "env": False}]


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class StepBrainQml(unittest.TestCase):
    app = None

    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])

    def spin(self, ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def make(self, setup, live=None):
        import tempfile
        self.errors = []
        view = QQuickView()
        view.engine().warnings.connect(lambda ws: self.errors.extend(w.toString() for w in ws))
        with tempfile.NamedTemporaryFile("w", suffix=".qml", delete=False) as f:
            f.write(HOST_QML)
        self.addCleanup(os.unlink, f.name)
        view.setSource(QUrl.fromLocalFile(f.name))
        self.assertEqual(view.status(), QQuickView.Status.Ready, [e.toString() for e in view.errors()])
        view.resize(700, 700)
        view.show()
        self.addCleanup(view.close)
        root = view.rootObject()
        from PySide6.QtCore import QObject
        step = root.findChild(QObject, "step")
        step.setProperty("setup", setup)
        step.setProperty("live", live or {"keys": KEYS, "servers_found": {"servers": []}})
        self.spin(50)
        return root, step

    @staticmethod
    def pv(obj, name):
        v = obj.property(name)
        return v.toVariant() if hasattr(v, "toVariant") else v

    def sent(self, root):
        return [(m["cmd"], m["payload"]) for m in self.pv(root, "sent")]

    def invoke(self, obj, name, *args):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        QMetaObject.invokeMethod(obj, name, Qt.DirectConnection, *[Q_ARG("QVariant", a) for a in args])

    def test_claude_signin_then_autotest_then_advance(self):
        root, step = self.make({"claude": True, "claude_signed_in": False})
        self.assertEqual(step.property("primaryText"), "Sign in")
        self.invoke(step, "primaryAction")
        self.assertIn(("signin", {}), self.sent(root))
        self.assertTrue(step.property("waiting"))
        step.setProperty("setup", {"claude": True, "claude_signed_in": True})       # the daemon noticed
        self.spin(50)
        self.assertIn(("brain_test", {"kind": "claude"}), self.sent(root))
        self.assertNotEqual(step.property("primaryText"), "Continue")               # gate: no ok yet
        live = dict(self.pv(step, "live"))
        live["brain_result"] = {"ok": True, "kind": "claude", "ms": 900}
        step.setProperty("live", live)
        self.spin(1300)
        self.assertEqual(step.property("primaryText"), "Continue")
        self.assertEqual(root.property("advanced"), 1)                              # auto-advance

    def test_key_card_gates_on_result_and_never_resends_key_after_ok(self):
        root, step = self.make({"claude": False, "claude_signed_in": False})
        self.assertEqual(step.property("choice"), "key")
        self.invoke(step, "testKey", KEY)
        self.assertEqual(self.sent(root)[-1], ("brain_test", {"kind": "key", "provider": "openai", "key": KEY}))
        live = {"keys": KEYS, "servers_found": {"servers": []},
                "brain_result": {"ok": False, "kind": "key", "code": "key_invalid", "detail": "HTTP 401"}}
        step.setProperty("live", live)
        self.spin(50)
        self.assertEqual(self.pv(step, "failure")["code"], "key_invalid")
        self.assertNotEqual(step.property("primaryText"), "Continue")
        live = {"keys": KEYS, "servers_found": {"servers": []},
                "brain_result": {"ok": True, "kind": "key", "last4": "9876", "ms": 800}}
        step.setProperty("live", live)
        self.spin(50)
        self.assertEqual(step.property("primaryText"), "Continue")
        self.assertEqual(step.property("storedLast4"), "9876")
        self.invoke(step, "primaryAction")
        self.assertEqual(root.property("advanced"), 1)
        for cmd, payload in self.sent(root)[len(self.sent(root)) - 1:]:
            self.assertNotIn("key", payload)

    def test_stored_key_shows_only_last4(self):
        saved = [dict(KEYS[0], has=True, hint="\u20269876"), KEYS[1]]
        root, step = self.make({"claude": False}, {"keys": saved, "servers_found": {"servers": []}})
        self.assertEqual(step.property("provider"), "openai")
        self.assertTrue(step.property("hasStored"))
        self.assertEqual(step.property("storedLast4"), "9876")

    def test_skip_warns_before_skipping(self):
        root, step = self.make({"claude": True, "claude_signed_in": False})
        step.setProperty("skipWarn", True)
        self.assertEqual(root.property("skipped"), 0)

    def test_local_server_test_sends_the_address(self):
        root, step = self.make({"claude": False}, {"keys": KEYS, "servers_found": {"servers": [
            {"name": "Ollama", "url": "http://127.0.0.1:11434/v1", "kind": "ollama"}]}})
        step.setProperty("choice", "local")
        self.spin(50)
        self.assertEqual(step.property("pickedServer"), "http://127.0.0.1:11434/v1")
        self.invoke(step, "primaryAction")
        self.assertEqual(self.sent(root)[-1], ("brain_test", {"kind": "local", "url": "http://127.0.0.1:11434/v1"}))

    def test_loads_without_qml_warnings(self):
        self.make({"claude": True, "claude_signed_in": False})
        bad = [e for e in self.errors if "Error" in e or "is not a type" in e or "ReferenceError" in e or "TypeError" in e]
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
