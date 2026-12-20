"""Onboarding part 7: browser pairing and the Premiere panel (nimbus_onboarding/cmd_pairing.py, StepConnect.qml).

No real browser, registry, Premiere or socket. Windows and Linux detection run on any OS through injected lookups.
The QML tests run StepConnect offscreen (QT_QPA_PLATFORM is forced in code) and are skipped when PySide6 is missing.
nimbus_bridge.py comes from the repo; before agents/extension is merged it is read from that branch (see load_bridge).
"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "onboarding" / "pairing.json").read_text(encoding="utf-8"))
WIZ = ROOT / "shell" / "ui" / "OnboardingWizard"


def load_bridge():
    """The real nimbus_bridge module: the repo's, else the agents/extension branch's (merged later by the orchestrator)."""
    try:
        return importlib.import_module("nimbus_bridge")
    except ImportError:
        pass
    try:
        src = subprocess.run(["git", "-C", str(ROOT), "show", "agents/extension:nimbus_bridge.py"], check=True,
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    d = tempfile.mkdtemp(prefix="nimbus-bridge-")
    Path(d, "nimbus_bridge.py").write_text(src, encoding="utf-8")
    sys.path.insert(0, d)
    return importlib.import_module("nimbus_bridge")


NB = load_bridge()
from nimbus_onboarding import cmd_pairing as cp  # noqa: E402

STATE_CODE = FIXTURE["states"]["waiting"]["live"]["pair"]["code"]


class FakeBridge:
    def __init__(self, token, up=False):
        self.token, self.port, self.bind_error, self.rejected = token, 8777, None, 0
        self._up = up
        self.clients = {object(): {"authed": True}} if up else {}
        self.dropped = []

    @property
    def up(self):
        return self._up and bool(self.clients)

    def _drop(self, c, why="", code="disconnected"):
        self.clients.pop(c, None)
        self.dropped.append(code)


class FakeDaemon:
    """Stands in for nimbusd: emit() writes the event AND a log line, like nimbusd.emit does."""

    def __init__(self, bridge=None):
        self.bridge = bridge
        self.events, self.log, self.secret = [], [], []
        self.last_app = ""

    def emit(self, ev, data):
        self.events.append((ev, data))
        self.log.append(json.dumps({"ev": ev, "data": data}))

    def emit_unlogged(self, ev, data):
        self.secret.append((ev, data))

    def last(self, ev, store=None):
        for e, d in reversed(store if store is not None else self.events):
            if e == ev:
                return d
        return None


@unittest.skipIf(NB is None, "nimbus_bridge.py not available")
class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tokfile = os.path.join(self.tmp.name, "bridge_token")
        env = {"NIMBUS_BRIDGE_TOKEN_FILE": self.tokfile}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for k in ("NIMBUS_BRIDGE_TOKEN", "NIMBUS_BRIDGE_OPEN"):
            os.environ.pop(k, None)
        cp._state.update({"daemon": None, "shown_at": 0.0, "rejected_at_show": 0})
        b = mock.patch.object(cp, "detect_browsers", return_value=[
            {"id": "chrome", "name": "Chrome", "path": "/usr/bin/google-chrome", "ext_url": "chrome://extensions"}])
        b.start()
        self.addCleanup(b.stop)
        r = mock.patch.object(cp, "_running_ids", return_value={"chrome"})
        r.start()
        self.addCleanup(r.stop)

    def code(self):
        return NB.load_token()


class TokenNeverLogged(Base):
    def test_pair_code_goes_only_to_the_unlogged_channel(self):
        d = FakeDaemon(FakeBridge(None))
        cp.pair_code(d, {})
        code = self.code()
        ev = d.last("pair", d.secret)
        self.assertEqual(NB.normalise_token(ev["code"]), NB.normalise_token(code))
        self.assertRegex(ev["code"], r"^[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}$")  # grouped 4-4-4
        self.assertEqual(d.log, [])
        self.assertIsNone(d.last("pair"))

    def test_without_emit_unlogged_the_event_is_written_straight_to_stdout_not_to_the_log(self):
        class Plain(FakeDaemon):
            emit_unlogged = None
        d = Plain(FakeBridge(None))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cp.pair_code(d, {})
        line = json.loads(buf.getvalue().strip().splitlines()[-1])
        self.assertEqual(line["ev"], "pair")
        self.assertEqual(NB.normalise_token(line["data"]["code"]), NB.normalise_token(self.code()))
        self.assertEqual(d.log, [])

    def test_no_event_log_stderr_or_error_detail_carries_the_code(self):
        d = FakeDaemon(FakeBridge(None))
        err = io.StringIO()
        before = set(threading.enumerate())   # threads leaked by earlier tests in a shared process must not be joined here
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            cp.pair_code(d, {})
            code = self.code()
            d.bridge.bind_error = f"port 8777 busy while pairing {code}"        # a hostile detail
            d.bridge.rejected = 3
            cp.pair_code(d, {})
            cp.pair_rotate(d, {})
            with mock.patch.object(cp, "_premiere") as pm:
                pm.return_value.state.return_value = {"premiere": True, "premiere_panel": False, "premiere_connected": False}
                pm.return_value.install.side_effect = RuntimeError(f"failed, code {code}")
                cp.premiere_install(d, {})
                for t in threading.enumerate():
                    if t is not threading.current_thread() and t.daemon and t not in before:
                        t.join(2)
        old = NB.normalise_token(code)
        blob = "\n".join(d.log) + err.getvalue()
        blob += json.dumps([x for x in d.events])
        self.assertNotIn(old, NB.normalise_token(blob))
        self.assertNotIn(code, blob)
        errs = [x[1].get("error") for x in d.secret if x[1].get("error")] + \
               [x[1].get("error") for x in d.events if isinstance(x[1], dict) and x[1].get("error")]
        self.assertTrue(errs)
        for e in errs:
            self.assertNotIn(old, NB.normalise_token(e["detail"]))

    def test_the_code_is_not_in_the_module_source_logging_or_urls(self):
        src = (ROOT / "nimbus_onboarding" / "cmd_pairing.py").read_text(encoding="utf-8")
        self.assertNotIn("log_line(", src)
        self.assertNotIn("print(", src)
        qml = "".join((WIZ / n).read_text(encoding="utf-8") for n in ("StepConnect.qml", "ExtensionCard.qml", "PairCode.qml"))
        self.assertNotIn("console.log", qml)
        self.assertNotIn("Qt.openUrlExternally", qml)

    def test_the_fixture_code_is_a_placeholder(self):
        self.assertEqual(STATE_CODE, "TEST-CODE-2345")


class Rotate(Base):
    def test_rotate_invalidates_the_old_code_and_drops_the_connection(self):
        d = FakeDaemon(FakeBridge(None, up=True))
        cp.pair_code(d, {})
        old = d.last("pair", d.secret)["code"]
        d.bridge.token = NB.load_token()
        self.assertTrue(NB.tokens_match(old, d.bridge.token))
        cp.pair_rotate(d, {})
        new = d.last("pair", d.secret)
        self.assertTrue(new["rotated"])
        self.assertNotEqual(NB.normalise_token(new["code"]), NB.normalise_token(old))
        self.assertFalse(NB.tokens_match(old, d.bridge.token))        # the bridge now refuses the old code
        self.assertTrue(NB.tokens_match(new["code"], d.bridge.token))
        self.assertEqual(NB.normalise_token(NB.load_token()), NB.normalise_token(new["code"]))  # and so does the next start
        self.assertEqual(d.bridge.dropped, ["replaced"])
        self.assertFalse(new["connected"])
        self.assertEqual(d.log, [])

    def test_a_fixed_env_token_cannot_be_rotated_and_says_so(self):
        with mock.patch.dict(os.environ, {"NIMBUS_BRIDGE_TOKEN": "AAAA-BBBB-CCCC"}):
            d = FakeDaemon(FakeBridge("AAAA-BBBB-CCCC"))
            cp.pair_rotate(d, {})
        ev = d.last("pair")
        self.assertIsNone(ev["code"])
        self.assertEqual(ev["error"]["code"], "unknown")
        self.assertNotIn("AAAA", json.dumps(d.events))

    def test_a_bad_code_since_the_screen_opened_reads_as_pair_expired(self):
        d = FakeDaemon(FakeBridge(None))
        cp.pair_code(d, {})
        self.assertIsNone(d.last("pair", d.secret)["error"])
        d.bridge.rejected += 1
        cp.pair_code(d, {})
        self.assertEqual(d.last("pair", d.secret)["error"]["code"], "pair_expired")
        cp.pair_rotate(d, {})                                           # a new code clears it
        self.assertIsNone(d.last("pair", d.secret)["error"])

    def test_port_busy_and_ext_not_connected(self):
        d = FakeDaemon(FakeBridge(None))
        d.bridge.bind_error = "address already in use"
        cp.pair_code(d, {})
        self.assertEqual(d.last("pair", d.secret)["error"]["code"], "bridge_port_busy")
        d.bridge.bind_error = None
        cp._state["shown_at"] = cp.time.monotonic() - cp.SHOW_AFTER_S - 5
        cp.pair_code(d, {})
        self.assertEqual(d.last("pair", d.secret)["error"]["code"], "ext_not_connected")


class Connected(Base):
    def test_auto_advance_event_connected_names_the_browser(self):
        d = FakeDaemon(FakeBridge(None, up=True))
        d.last_app = "Google-chrome"
        cp.pair_code(d, {})
        ev = d.last("pair", d.secret)
        self.assertTrue(ev["connected"])
        self.assertEqual(ev["connected_app"], "Chrome")
        self.assertIsNone(ev["error"])
        self.assertEqual(ev["port"], 8777)

    def test_connected_app_is_unknown_when_no_detected_browser_runs(self):
        d = FakeDaemon(FakeBridge(None, up=True))
        with mock.patch.object(cp, "_running_ids", return_value=set()):
            cp.pair_code(d, {})
        self.assertIsNone(d.last("pair", d.secret)["connected_app"])

    def test_check_browser_states(self):
        bridge = FakeBridge(None, up=False)
        cp.bind(FakeDaemon(bridge))
        r = cp.check_browser()
        self.assertEqual(r["status"], "todo")
        self.assertEqual(r["fix"]["do"], "browser")
        self.assertIn("browser", cp.FIXES)
        bridge._up, bridge.clients = True, {object(): {}}
        self.assertEqual(cp.check_browser()["status"], "ok")
        with mock.patch.object(cp, "detect_browsers", return_value=[]):
            bridge._up = False
            r = cp.check_browser()
        self.assertEqual((r["status"], r["fix"]), ("todo", None))

    def test_the_package_picks_up_the_commands_and_checks(self):
        self.assertTrue({"pair_code", "pair_rotate", "premiere_status"} <= set(cp.COMMANDS))
        self.assertEqual(set(cp.CHECKS), {"browser", "premiere"})
        import nimbus_onboarding as ob
        ob.load_modules()
        self.assertIn("pair_code", ob.COMMANDS)
        self.assertIn("premiere", ob.CHECKS)


class BrowserDetection(unittest.TestCase):
    def test_windows_registry_app_paths(self):
        reg = {"chrome.exe": r'"C:\Program Files\Google\Chrome\Application\chrome.exe"', "msedge.exe": "", "brave.exe": ""}
        have = {r"C:\Program Files\Google\Chrome\Application\chrome.exe"}
        got = cp.detect_browsers("win32", registry=lambda e: reg.get(e, ""), exists=lambda p: p in have,
                                 env={}, which=lambda n: None)
        self.assertEqual([b["id"] for b in got], ["chrome"])
        self.assertEqual(got[0]["ext_url"], "chrome://extensions")

    def test_windows_known_install_dirs_when_the_registry_is_empty(self):
        env = {"PROGRAMFILES": r"C:\Program Files", "PROGRAMFILES(X86)": r"C:\Program Files (x86)", "LOCALAPPDATA": r"C:\Users\a\AppData\Local"}
        have = {os.path.join(env["PROGRAMFILES(X86)"], r"Microsoft\Edge\Application\msedge.exe"),
                os.path.join(env["LOCALAPPDATA"], r"BraveSoftware\Brave-Browser\Application\brave.exe")}
        got = cp.detect_browsers("win32", registry=lambda e: "", exists=lambda p: p in have, env=env, which=lambda n: None)
        self.assertEqual([b["id"] for b in got], ["edge", "brave"])
        self.assertEqual(got[0]["ext_url"], "edge://extensions")

    def test_windows_registry_entry_pointing_at_a_missing_file_is_ignored(self):
        got = cp.detect_browsers("win32", registry=lambda e: r"C:\gone\chrome.exe", exists=lambda p: False, env={}, which=lambda n: None)
        self.assertEqual(got, [])

    def test_linux_which(self):
        bins = {"google-chrome-stable": "/usr/bin/google-chrome-stable", "brave-browser": "/usr/bin/brave-browser"}
        got = cp.detect_browsers("linux", which=lambda n: bins.get(n), exists=lambda p: False, env={}, desktop_dirs=[])
        self.assertEqual([(b["id"], b["path"]) for b in got],
                         [("chrome", "/usr/bin/google-chrome-stable"), ("brave", "/usr/bin/brave-browser")])

    def test_linux_desktop_file_when_the_binary_is_not_on_path(self):
        files = {"/usr/share/applications/microsoft-edge.desktop"}
        got = cp.detect_browsers("linux", which=lambda n: None, exists=lambda p: p in files, env={},
                                 desktop_dirs=["/home/a/.local/share/applications", "/usr/share/applications"],
                                 read_exec=lambda p: "/opt/microsoft/msedge/microsoft-edge")
        self.assertEqual([b["id"] for b in got], ["edge"])
        self.assertEqual(got[0]["path"], "/opt/microsoft/msedge/microsoft-edge")

    def test_linux_none_found(self):
        self.assertEqual(cp.detect_browsers("linux", which=lambda n: None, exists=lambda p: False, env={}, desktop_dirs=[]), [])

    def test_linux_chromium_is_offered_too(self):
        got = cp.detect_browsers("linux", which=lambda n: "/usr/bin/chromium" if n == "chromium" else None,
                                 exists=lambda p: False, env={}, desktop_dirs=[])
        self.assertEqual([b["id"] for b in got], ["chromium"])


class PremiereDetection(unittest.TestCase):
    def fake(self, state):
        m = types.SimpleNamespace(state=lambda: state, install=mock.Mock(return_value="installed"))
        return mock.patch.object(cp, "_premiere", return_value=m), m

    def test_absent_premiere_is_na_and_the_card_data_says_not_detected(self):
        absent = FIXTURE["states"]["premiere_absent"]["live"]["premiere_status"]
        p, _ = self.fake({"premiere": False})
        with p:
            r = cp.check_premiere()
            info = cp.premiere_info()
        self.assertEqual(r["status"], "na")
        self.assertIsNone(r["fix"])
        self.assertFalse(info["detected"])
        self.assertEqual(info, {k: absent[k] for k in ("detected", "panel", "connected", "running")})

    def test_detected_without_panel_offers_the_install(self):
        p, _ = self.fake({"premiere": True, "premiere_panel": False, "premiere_connected": False, "premiere_running": False})
        with p:
            r = cp.check_premiere()
        self.assertEqual((r["status"], r["fix"]["do"]), ("todo", "premiere"))
        self.assertIn("premiere", cp.FIXES)

    def test_panel_installed_and_connected(self):
        p, _ = self.fake({"premiere": True, "premiere_panel": True, "premiere_connected": False, "premiere_running": True})
        with p:
            r = cp.check_premiere()
        self.assertEqual(r["status"], "todo")
        self.assertIn("Restart", r["detail"])
        p, _ = self.fake({"premiere": True, "premiere_panel": True, "premiere_connected": True, "premiere_running": True})
        with p:
            self.assertEqual(cp.check_premiere()["status"], "ok")

    def run_install(self, state, result):
        d = FakeDaemon()
        p, m = self.fake(state)
        m.install.return_value = result
        before = set(threading.enumerate())   # only join what this call started, not threads other tests leaked
        with p:
            cp.premiere_install(d, {})
            for t in threading.enumerate():
                if t.name != "MainThread" and t.daemon and t is not threading.current_thread() and t not in before:
                    t.join(2)
        return d.last("premiere_status"), m

    def test_install_says_restart_when_premiere_is_open(self):
        ev, m = self.run_install({"premiere": True, "premiere_panel": True, "premiere_running": True}, "installed")
        self.assertTrue(ev["installed_now"] and ev["restart"])
        self.assertNotIn("error", ev)
        m.install.assert_called_once()

    def test_install_failure_is_classified(self):
        ev, _ = self.run_install({"premiere": True, "premiere_panel": False, "premiere_running": True},
                                 "could not update the panel while Premiere is open (PermissionError)")
        self.assertEqual(ev["error"]["code"], "premiere_install_failed")

    def test_install_without_premiere_is_premiere_missing(self):
        ev, m = self.run_install({"premiere": False}, "installed")
        self.assertEqual(ev["error"]["code"], "premiere_missing")
        m.install.assert_not_called()


# ---------------------------------------------------------------- QML (offscreen)

try:
    from PySide6.QtCore import QEventLoop, QObject, QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

HOST = """
import QtQuick
import "%(wiz)s"
Item {
    id: host
    width: 680; height: 700
    property int advances: 0
    property int skips: 0
    property var sent: []
    StepConnect {
        id: step
        objectName: "step"
        width: 640
        onAdvance: host.advances++
        onSkip: host.skips++
        onSend: (c, p) => host.sent = host.sent.concat([c])
    }
}
"""


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


@unittest.skipUnless(HAVE_QT, "PySide6 is not installed")
class StepConnectQml(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def load(self, state, os_name="windows"):
        view = QQuickView()
        path = Path(tempfile.mkdtemp(prefix="nimbus-connect-")) / "Host.qml"
        path.write_text(HOST % {"wiz": WIZ.as_uri()}, encoding="utf-8")
        view.setSource(QUrl.fromLocalFile(str(path)))
        self.assertEqual(view.status(), QQuickView.Status.Ready, [e.toString() for e in view.errors()])
        view.show()
        self.addCleanup(view.close)
        root = view.rootObject()
        step = root.findChild(QObject, "step")
        fx = FIXTURE["states"][state]
        step.setProperty("live", fx["live"])
        step.setProperty("setup", fx["setup"])
        step.setProperty("osName", os_name)
        if fx.get("started"):
            step.setProperty("started", True)
        spin(120)
        return view, root, step

    def card(self, view, name):
        return view.rootObject().findChild(QObject, name)

    def test_premiere_absent_hides_the_card_entirely(self):
        for state in ("idle", "premiere_absent", "waiting"):
            view, root, step = self.load(state)
            card = self.card(view, "premiereCard")
            self.assertFalse(step.property("premiereDetected"), state)
            self.assertFalse(card.property("visible"), state)
            self.assertEqual(card.property("implicitHeight"), 0, state)
            self.assertFalse(card.property("enabled"), state)

    def test_premiere_detected_shows_the_card_with_install_and_restart_states(self):
        view, root, step = self.load("premiere_install")
        card = self.card(view, "premiereCard")
        self.assertTrue(card.property("visible"))
        self.assertEqual(step.property("premPhase"), "install")
        view, root, step = self.load("premiere_restart")
        self.assertEqual(step.property("premPhase"), "restart")
        view, root, step = self.load("premiere_error")
        self.assertEqual(step.property("premPhase"), "error")

    def test_the_card_follows_the_setup_event_before_premiere_status_arrives(self):
        view, root, step = self.load("premiere_absent")
        step.setProperty("live", {"pair": FIXTURE["states"]["idle"]["live"]["pair"]})
        step.setProperty("setup", {"premiere": True, "premiere_panel": False})
        spin(80)
        self.assertTrue(step.property("premiereDetected"))
        self.assertTrue(self.card(view, "premiereCard").property("visible"))

    def test_phases_idle_waiting_connected_and_errors(self):
        want = {"idle": "idle", "nobrowser": "nobrowser", "waiting": "waiting", "pair_expired": "error",
                "port_busy": "error", "ext_not_connected": "error", "connected": "connected"}
        for state, phase in want.items():
            view, root, step = self.load(state)
            self.assertEqual(step.property("extPhase"), phase, state)

    def test_idle_does_not_draw_the_code_and_waiting_does(self):
        view, root, step = self.load("idle")
        from PySide6.QtQuick import QQuickItem
        code_items = [i for i in root.findChildren(QQuickItem) if i.property("text") == "TEST-CODE-2345" and i.isVisible()]
        self.assertEqual(code_items, [])
        view, root, step = self.load("waiting")
        code_items = [i for i in root.findChildren(QQuickItem) if i.property("text") == "TEST-CODE-2345" and i.isVisible()]
        self.assertEqual(len(code_items), 1)

    def test_auto_advance_when_the_bridge_reports_connected_no_button(self):
        view, root, step = self.load("waiting")
        spin(1700)
        self.assertEqual(root.property("advances"), 0)                  # a code on screen alone never advances
        step.setProperty("live", {"pair": FIXTURE["states"]["waiting"]["live"]["pair"], "bridge": {"connected": True}})
        spin(300)
        self.assertEqual(step.property("extPhase"), "connected")
        self.assertEqual(root.property("advances"), 0)                  # the tick is visible first
        spin(1600)
        self.assertEqual(root.property("advances"), 1)

    def test_auto_advance_from_the_ready_event_shape_and_the_pair_event(self):
        view, root, step = self.load("waiting")
        step.setProperty("live", {"bridge": {"bridge": True}})          # Router: ready.bridge without `connected`
        spin(1900)
        self.assertEqual(root.property("advances"), 1)
        view, root, step = self.load("connected")
        spin(1900)
        self.assertEqual(root.property("advances"), 1)                  # pair.connected alone is enough

    def test_it_waits_while_a_detected_premiere_is_not_connected_yet(self):
        view, root, step = self.load("browser_done_premiere_pending")
        spin(1900)
        self.assertEqual(root.property("advances"), 0)
        self.assertEqual(step.property("primaryOwner"), "prem")        # one primary: Install panel
        self.assertFalse(step.property("continueShown"))
        live = FIXTURE["states"]["both_connected"]["live"]
        step.setProperty("live", live)
        spin(1900)
        self.assertEqual(root.property("advances"), 1)

    def test_one_primary_owner_at_a_time(self):
        owners = {s: self.load(s)[2].property("primaryOwner") for s in ("idle", "waiting", "connected", "pair_expired", "premiere_install")}
        self.assertEqual(owners["idle"], "ext")
        self.assertEqual(owners["waiting"], "none")
        self.assertEqual(owners["connected"], "frame")
        self.assertEqual(owners["pair_expired"], "ext")
        self.assertEqual(owners["premiere_install"], "ext")

    def test_hiding_the_step_cancels_the_pending_advance(self):
        view, root, step = self.load("connected")
        QTimer.singleShot(0, lambda: None)
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        QMetaObject.invokeMethod(step, "onHidden")
        spin(1900)
        self.assertEqual(root.property("advances"), 0)

    def test_commands_sent_when_the_step_is_shown(self):
        view, root, step = self.load("idle")
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(step, "onShown")
        spin(60)
        self.assertEqual(root.property("sent").toVariant(), ["premiere_status", "pair_code"])


if __name__ == "__main__":
    unittest.main()
