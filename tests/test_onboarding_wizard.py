"""Onboarding part 2: wizard shell, state machine, Look tokens, Router, StepWelcome, Linux host wiring.

QML runs offscreen (QT_QPA_PLATFORM is forced before PySide6 loads). Step screens are stubbed with the contract from the
plan (section 9) so these tests do not depend on the other parts' screens. Needs PySide6; skipped without it.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from tests.winpaths import file_url
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")

try:
    from PySide6.QtCore import QCoreApplication, QMetaObject, QTimer, QUrl, Qt, qInstallMessageHandler
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "shell" / "ui"
WIZ = UI / "OnboardingWizard"
OWN_FILES = ["Look", "Btn", "Glyph", "Txt", "StepFrame", "ProgressDots", "StepNode", "InfoRow", "StepWelcome", "Router"]

STUB = """import QtQuick
FocusScope {
    property var ob; property var setup; property var live: ({}); property string osName; property bool busy
    signal send(string cmd, var payload); signal advance(); signal skip(); signal back()
    implicitWidth: 640; implicitHeight: 200
    property int shownCount: 0
    function onShown() { shownCount++ }
}
"""
STEP_NAMES = ["StepWelcome", "StepBrain", "StepMic", "StepHotkey", "StepVoiceReply", "StepConnect", "StepTry"]

_app = None
_msgs = []


def app():
    global _app
    if _app is None:
        _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        qInstallMessageHandler(lambda mode, ctx, msg: _msgs.append(msg))
    return _app


def pump(ms=60):
    loop_end = QTimer()
    loop_end.setSingleShot(True)
    done = []
    loop_end.timeout.connect(lambda: done.append(1))
    loop_end.start(ms)
    while not done:
        QCoreApplication.processEvents()


def stub_dir():
    d = Path(tempfile.mkdtemp(prefix="nimbus-stubs-"))
    for n in STEP_NAMES:
        (d / f"{n}.qml").write_text(STUB, encoding="utf-8")
    return d


def steps(**status):
    base = {"welcome": "todo", "brain": "todo", "mic": "todo", "hotkey": "todo", "voicereply": "todo", "connect": "todo", "try": "todo"}
    base.update(status)
    return [{"id": k, "status": v} for k, v in base.items()]


def run_qml(body, script, extra_imports="", warnings_ok=False):
    """Build a host item from `body` (QML children), call run(), return (result, log, warnings)."""
    app()
    del _msgs[:]
    src = f"""import QtQuick
import "{WIZ.as_uri()}" as OB
import "{UI.as_uri()}" as UI
{extra_imports}
Item {{
    id: host
    property var log: []
    property var result: null
    function note(cmd, payload) {{ var l = log.slice(); l.push({{cmd: cmd, payload: payload}}); log = l }}
    {body}
    function run() {{
        {script}
    }}
}}"""
    with tempfile.NamedTemporaryFile("w", suffix=".qml", delete=False) as f:
        f.write(src)
    engine = QQmlEngine()
    comp = QQmlComponent(engine, QUrl.fromLocalFile(f.name))
    obj = comp.create()
    if obj is None:
        raise AssertionError("QML failed: " + "; ".join(e.toString() for e in comp.errors()))
    pump(80)
    QMetaObject.invokeMethod(obj, "run")
    pump(120)
    result = obj.property("result")
    log = obj.property("log")
    result = result.toVariant() if hasattr(result, "toVariant") else result
    log = log.toVariant() if hasattr(log, "toVariant") else log
    os.unlink(f.name)
    bad = [m for m in _msgs if (".qml" in m or "Binding loop" in m) and "QStandardPaths" not in m]
    obj.deleteLater()
    engine.deleteLater()
    if not warnings_ok:
        assert not bad, bad
    return result, log or [], bad


WIZARD = """
    UI.OnboardingWizard {
        id: wiz
        width: 640
        stepBase: "%s/"
        osName: "linux"
        onSend: function (cmd, payload) { host.note(cmd, payload) }
    }
"""


def wizard_body(stubs, ob):
    return WIZARD % file_url(stubs) + f"\n    Component.onCompleted: wiz.ob = {json.dumps(ob)}\n"


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class LookTokens(unittest.TestCase):
    def test_design_language_values(self):
        res, _, _ = run_qml("", """
            var L = OB.Look
            result = {ink: String(L.ink), dim: String(L.dim), cyan: String(L.cyan), violet: String(L.violet), danger: String(L.danger),
                      amber: String(L.amber), hairline: String(L.hairline), onAccent: String(L.onAccent), top: String(L.cardTop),
                      bottom: String(L.cardBottom), input: String(L.input), rCard: L.rCard, rResult: L.rResult, rTile: L.rTile,
                      rTileSmall: L.rTileSmall, rInput: L.rInput, rButton: L.rButton, width: L.cardWidth, stack: L.stack,
                      title: L.sizeTitle, body: L.sizeBody, detail: L.sizeDetail, fine: L.sizeFine, button: L.sizeButton,
                      press: L.press, arrive: L.arrive, stepMs: L.stepMs, pop: L.pop, tick: L.tick, pressScale: L.pressScale}
        """)
        self.assertEqual(res["ink"], "#f5f5ff")
        self.assertEqual(res["dim"], "#b0b4ce")
        self.assertEqual(res["cyan"], "#83e4fa")
        self.assertEqual(res["violet"], "#bdaaff")
        self.assertEqual(res["danger"], "#ff899c")
        self.assertEqual(res["amber"], "#ffca89")
        self.assertEqual(res["hairline"], "#24ffffff")
        self.assertEqual(res["onAccent"], "#121929")
        self.assertEqual((res["top"], res["bottom"], res["input"]), ("#22243a", "#171927", "#101220"))
        self.assertEqual((res["rCard"], res["rResult"], res["rInput"], res["rButton"]), (24, 22, 11, 10))
        self.assertTrue(12 <= res["rTileSmall"] <= res["rTile"] <= 15)
        self.assertEqual((res["width"], res["stack"]), (640, 10))
        self.assertEqual((res["title"], res["body"], res["detail"], res["fine"], res["button"]), (19, 15, 13, 12, 13))
        self.assertEqual((res["tick"], res["press"], res["arrive"], res["stepMs"], res["pop"]), (60, 90, 160, 180, 300))
        self.assertAlmostEqual(res["pressScale"], 0.96)

    def test_reduced_motion_and_text_scale(self):
        res, _, _ = run_qml("", """
            var L = OB.Look
            var a = {arrive: L.arrive, title: L.sizeTitle}
            L.reducedMotion = true; L.textScale = 1.5
            result = {a: a, arrive: L.arrive, press: L.press, stepMs: L.stepMs, pop: L.pop, title: L.sizeTitle}
            L.reducedMotion = false; L.textScale = 1.0
        """)
        self.assertEqual(res["a"], {"arrive": 160, "title": 19})
        self.assertEqual((res["arrive"], res["press"], res["stepMs"], res["pop"]), (0, 0, 0, 0))
        self.assertEqual(res["title"], 29)       # 19 * 1.5 = 28.5, rounded

    def test_no_hex_outside_look(self):
        files = [UI / "OnboardingWizard.qml"] + sorted(p for p in WIZ.glob("*.qml") if p.name != "Look.qml")
        pat = re.compile(r'"#[0-9a-fA-F]{3,8}"|\b#[0-9a-fA-F]{6,8}\b')
        hits = []
        for f in files:
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("//")[0]
                if pat.search(code):
                    hits.append(f"{f.name}:{n}: {line.strip()}")
        self.assertEqual(hits, [])

    def test_no_theme_or_blur_in_own_files(self):
        for name in OWN_FILES + ["../OnboardingWizard"]:
            text = "\n".join(l.split("//")[0] for l in (WIZ / f"{name}.qml").read_text(encoding="utf-8").splitlines())
            self.assertNotRegex(text, r"\bTheme\.", name)
            self.assertNotIn("MultiEffect", text, name)
            self.assertNotIn("blurEnabled", text, name)
            self.assertNotRegex(text, "[" + chr(0x1F300) + "-" + chr(0x1FAFF) + "]", name)       # no emoji in source (plain-glyph icon fallbacks are fine)
            self.assertNotRegex(text, r'qsTr\("[^"]*!"\)', name)                             # no exclamation marks in copy


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class RouterTests(unittest.TestCase):
    BODY = """
        OB.Router { id: router; ui: QtObject { function toClient(m) { host.note(m.cmd, m) } } }
    """

    def test_events_fill_live(self):
        res, _, _ = run_qml(self.BODY, """
            var names = ["onboarding", "setup", "diagnose", "brain_result", "servers_found", "mic_devices", "mic_level", "voice_status",
                         "hotkey_result", "hypr_binds", "tts_voices", "pair", "perm", "perm_needed", "tryit", "first_win", "tip", "tips"]
            for (var i = 0; i < names.length; ++i) router.event(names[i], {n: i})
            var ok = true
            for (var j = 0; j < names.length; ++j) if (!router.live[names[j]] || router.live[names[j]].n !== j) ok = false
            result = {ok: ok, ignored: router.event("not_an_event", {}), has: ("not_an_event" in router.live)}
        """)
        self.assertTrue(res["ok"])
        self.assertFalse(res["ignored"])
        self.assertFalse(res["has"])

    def test_live_is_replaced_not_mutated(self):
        res, _, _ = run_qml(self.BODY, """
            var before = router.live
            router.event("pair", {code: "x"})
            result = {same: before === router.live, serial: router.serial}
        """)
        self.assertFalse(res["same"])
        self.assertEqual(res["serial"], 1)

    def test_voice_lines_map_to_live(self):
        res, _, _ = run_qml(self.BODY, """
            var a = router.voiceLine('{"ev":"level","level":0.42,"peak":0.7}')
            var lvl = router.live.mic_level
            var b = router.voiceLine('{"ev":"voice_status","phase":"downloading","pct":42,"device":"cuda","detail":"1.6 GB"}')
            var st = router.live.voice_status
            var c = router.voiceLine('{"level": 0.1}')
            var legacy = router.live.mic_level
            var d = router.voiceLine('{"heard": "hello"}')
            var e = router.voiceLine('not json')
            result = {a: a, lvl: lvl, b: b, st: st, c: c, legacy: legacy, d: d, e: e, micLevel: router.micLevel}
        """)
        self.assertTrue(res["a"] and res["b"] and res["c"])
        self.assertAlmostEqual(res["lvl"]["level"], 0.42)
        self.assertAlmostEqual(res["lvl"]["peak"], 0.7)
        self.assertEqual((res["st"]["phase"], res["st"]["pct"], res["st"]["device"]), ("downloading", 42, "cuda"))
        self.assertAlmostEqual(res["legacy"]["level"], 0.1)
        self.assertFalse(res["d"])
        self.assertFalse(res["e"])

    def test_ready_carries_setup_and_onboarding(self):
        res, _, _ = run_qml(self.BODY, """
            router.event("ready", {setup: {ai: true}, onboarding: {phase: "first_run"}, keys: []})
            result = {setup: router.live.setup, ob: router.live.onboarding}
        """)
        self.assertEqual(res["setup"], {"ai": True})
        self.assertEqual(res["ob"], {"phase": "first_run"})

    def test_line_parses_daemon_json(self):
        res, _, _ = run_qml(self.BODY, """
            var ok = router.line('{"ev":"brain_result","data":{"ok":true,"kind":"key","last4":"ab12"}}')
            result = {ok: ok, r: router.live.brain_result, bad: router.line("nope")}
        """)
        self.assertTrue(res["ok"])
        self.assertEqual(res["r"]["last4"], "ab12")
        self.assertFalse(res["bad"])

    def test_send_goes_to_toclient_with_cmd(self):
        _, log, _ = run_qml(self.BODY, """router.send("brain_test", {kind: "claude"})""")
        self.assertEqual(log[0]["cmd"], "brain_test")
        self.assertEqual(log[0]["payload"], {"kind": "claude", "cmd": "brain_test"})


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WizardStateMachine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stubs = stub_dir()

    def ob(self, phase="first_run", current="welcome", **status):
        return {"phase": phase, "current": current, "welcomeShownAt": 0, "steps": steps(**status)}

    def run_wiz(self, ob, script, **kw):
        return run_qml(wizard_body(self.stubs, ob), script, **kw)

    def test_first_open_starts_at_welcome_and_persists_shown(self):
        res, log, _ = self.run_wiz(self.ob(), """
            wiz.barExpanded = true
            wiz.openWizard({mode: "full"})
            result = {id: wiz.currentId, open: wiz.open, visible: wiz.visible}
        """)
        self.assertEqual(res, {"id": "welcome", "open": True, "visible": True})
        self.assertEqual([l for l in log if l["cmd"] == "onboarding_set"], [{"cmd": "onboarding_set", "payload": {"op": "shown", "id": "welcome"}}])

    def test_satisfied_steps_are_skipped_silently(self):
        ob = self.ob(welcome="ok", brain="ok", mic="ok", hotkey="na", voicereply="skip")
        res, log, _ = self.run_wiz(ob, """
            wiz.openWizard({mode: "full"})
            result = {first: wiz.currentId}
            wiz.advance()
            result.second = wiz.currentId
        """)
        self.assertEqual(res["first"], "connect")
        self.assertEqual(res["second"], "try")
        shown = [l["payload"]["id"] for l in log if l["payload"].get("op") == "shown"]
        self.assertEqual(shown, ["connect", "try"])

    def test_resume_at_saved_step_unless_satisfied(self):
        res, _, _ = self.run_wiz(self.ob(phase="incomplete", current="hotkey", welcome="ok", brain="ok", mic="ok"), """
            wiz.openWizard({mode: "full"}); result = {a: wiz.currentId}
        """)
        self.assertEqual(res["a"], "hotkey")
        res, _, _ = self.run_wiz(self.ob(phase="incomplete", current="mic", welcome="ok", brain="ok", mic="ok"), """
            wiz.openWizard({mode: "full"}); result = {a: wiz.currentId}
        """)
        self.assertEqual(res["a"], "hotkey")            # mic is now ok: first step still to do

    def test_skip_marks_step_and_moves_on(self):
        res, log, _ = self.run_wiz(self.ob(welcome="ok", brain="ok"), """
            wiz.openWizard({mode: "full"}); wiz.skip()
            result = {id: wiz.currentId}
        """)
        self.assertEqual(res["id"], "hotkey")
        self.assertIn({"cmd": "onboarding_set", "payload": {"op": "skip", "id": "mic"}}, log)

    def test_back_returns_to_earlier_step_without_undoing(self):
        res, log, _ = self.run_wiz(self.ob(welcome="ok"), """
            wiz.openWizard({mode: "full"})
            wiz.advance(); wiz.advance()
            var at = wiz.currentId
            wiz.back()
            var b1 = wiz.currentId
            wiz.back()
            var b2 = wiz.currentId
            wiz.back()
            result = {at: at, b1: b1, b2: b2, b3: wiz.currentId}
        """)
        self.assertEqual((res["at"], res["b1"], res["b2"]), ("hotkey", "mic", "brain"))
        self.assertEqual(res["b3"], "welcome")      # Back reaches any earlier step, welcome included
        # going back sends only `shown`, never skip, unskip or reset
        self.assertFalse([l for l in log if l["payload"].get("op") in ("skip", "unskip", "reset", "complete")])

    def test_back_after_resume_uses_flow_order(self):
        res, _, _ = self.run_wiz(self.ob(phase="incomplete", current="mic", welcome="ok", brain="ok"), """
            wiz.openWizard({mode: "full"}); wiz.back(); result = {id: wiz.currentId}
        """)
        self.assertEqual(res["id"], "brain")

    def test_escape_asks_finish_later_and_enter_confirms(self):
        res, log, _ = self.run_wiz(self.ob(welcome="ok"), """
            wiz.openWizard({mode: "full"})
            wiz.handleEsc()
            var asked = wiz.confirming
            wiz.handleEsc()                       // inside 250 ms: ignored
            var still = wiz.confirming
            wiz._lastEsc = 0
            wiz.handleEsc()                       // Esc again = Keep going
            var kept = {confirming: wiz.confirming, open: wiz.open}
            wiz._lastEsc = 0
            wiz.handleEsc()
            wiz.finishLater()
            result = {asked: asked, still: still, kept: kept, open: wiz.open}
        """)
        self.assertTrue(res["asked"] and res["still"])
        self.assertEqual(res["kept"], {"confirming": False, "open": True})
        self.assertFalse(res["open"])

    def test_finish_later_shows_nudge_once(self):
        res, log, _ = self.run_wiz(self.ob(welcome="ok", brain="todo"), """
            wiz.barExpanded = true
            var closedWith = []
            wiz.closed.connect(function (r) { closedWith.push(r) })
            wiz.openWizard({mode: "full"})
            result = {nudgeWhileOpen: wiz.nudgeVisible}
            wiz.closeWizard("later")
            result.closed = closedWith
            result.nudge = wiz.nudgeVisible
            result.left = wiz.stepsLeft
            wiz.nudgeLater()
            result.afterLater = wiz.nudgeVisible
        """)
        self.assertFalse(res["nudgeWhileOpen"])
        self.assertEqual(res["closed"], ["later"])
        self.assertTrue(res["nudge"])
        self.assertEqual(res["left"], 6)
        self.assertFalse(res["afterLater"])
        self.assertIn({"cmd": "onboarding_set", "payload": {"op": "nudge_later"}}, log)

    def test_nudge_rules(self):
        base = dict(welcome="ok", mic="skip", hotkey="skip", voicereply="skip", connect="skip")
        # brain missing after 3 dismissals: text only (no Later), still shown
        ob = self.ob(phase="done", **base)
        ob["nudgeDismissals"] = 3
        res, _, _ = self.run_wiz(ob, """wiz.barExpanded = true; result = {v: wiz.nudgeVisible, text: wiz.textOnlyNudge, left: wiz.stepsLeft}""")
        self.assertEqual(res, {"v": True, "text": True, "left": 2})
        # brain present after 3 dismissals: never again
        ob = self.ob(phase="incomplete", **dict(base, brain="ok"))
        ob["nudgeDismissals"] = 3
        res, _, _ = self.run_wiz(ob, """wiz.barExpanded = true; result = {v: wiz.nudgeVisible}""")
        self.assertFalse(res["v"])
        # first run, nothing opened yet: no nudge; bar collapsed or prompt open: no nudge
        res, _, _ = self.run_wiz(self.ob(), """wiz.barExpanded = true; result = {v: wiz.nudgeVisible}""")
        self.assertFalse(res["v"])
        res, _, _ = self.run_wiz(self.ob(phase="incomplete", welcome="ok"), """
            wiz.barExpanded = false; var a = wiz.nudgeVisible
            wiz.barExpanded = true; wiz.suppress = true; var b = wiz.nudgeVisible
            wiz.suppress = false; result = {a: a, b: b, c: wiz.nudgeVisible}
        """)
        self.assertEqual(res, {"a": False, "b": False, "c": True})
        # everything done: no nudge
        res, _, _ = self.run_wiz(self.ob(phase="done", **{k: "ok" for k in ("welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try")}), """
            wiz.barExpanded = true; result = {v: wiz.nudgeVisible}
        """)
        self.assertFalse(res["v"])

    def test_nudge_continue_opens_wizard(self):
        res, _, _ = self.run_wiz(self.ob(phase="incomplete", welcome="ok", brain="ok", mic="ok"), """
            wiz.barExpanded = true
            var opened = 0
            wiz.opened.connect(function () { opened++ })
            wiz.nudgeContinue()
            result = {open: wiz.open, id: wiz.currentId, opened: opened, nudge: wiz.nudgeVisible}
        """)
        self.assertEqual(res, {"open": True, "id": "hotkey", "opened": 1, "nudge": False})

    def test_finishing_the_last_step_completes_onboarding(self):
        res, log, _ = self.run_wiz(self.ob(welcome="ok", brain="ok", mic="ok", hotkey="ok", voicereply="ok", connect="ok"), """
            var fin = 0, closed = []
            wiz.tourAfterSetup = false          // the tour after setup is tested in test_onboarding_tour
            wiz.finished.connect(function () { fin++ })
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "full"})
            var at = wiz.currentId
            wiz.advance()
            result = {at: at, fin: fin, closed: closed, open: wiz.open}
        """)
        self.assertEqual(res, {"at": "try", "fin": 1, "closed": ["finished"], "open": False})
        self.assertIn({"cmd": "onboarding_set", "payload": {"op": "complete"}}, log)

    def test_single_mode_shows_one_screen_then_closes(self):
        res, log, _ = self.run_wiz(self.ob(phase="done", **{k: "ok" for k in ("welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try")}), """
            var closed = []
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "single", step: "mic"})
            var at = wiz.currentId
            wiz.advance()
            wiz.openWizard({mode: "single", step: "hotkey"})
            wiz.handleEsc()
            result = {at: at, closed: closed, open: wiz.open}
        """)
        self.assertEqual(res, {"at": "mic", "closed": ["single", "single"], "open": False})
        self.assertEqual(log, [])                       # single mode never rewrites the resume point

    def test_show_all_replays_every_step(self):
        res, _, _ = self.run_wiz(self.ob(phase="done", **{k: "ok" for k in ("welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try")}), """
            wiz.openWizard({mode: "full", showAll: true})
            var seq = [wiz.currentId]
            for (var i = 0; i < 6; ++i) { wiz.advance(); seq.push(wiz.currentId) }
            result = {seq: seq}
        """)
        self.assertEqual(res["seq"], ["welcome", "brain", "mic", "hotkey", "voicereply", "connect", "try"])

    def test_skip_setup_from_welcome_closes_and_nudges(self):
        res, log, _ = self.run_wiz(self.ob(), """
            wiz.barExpanded = true
            var closed = []
            wiz.closed.connect(function (r) { closed.push(r) })
            wiz.openWizard({mode: "full"})
            wiz.skip()
            result = {closed: closed, nudge: wiz.nudgeVisible, left: wiz.stepsLeft}
        """)
        self.assertEqual(res["closed"], ["skipped"])
        self.assertTrue(res["nudge"])
        # the wizard itself sends no per-step skips here: StepWelcome does that before it asks to skip
        self.assertEqual([l for l in log if l["payload"].get("op") == "skip"], [])

    def test_step_gets_contract_props_and_signals(self):
        res, log, _ = self.run_wiz(self.ob(welcome="ok", brain="ok"), """
            wiz.openWizard({mode: "full"})
            wiz.live = {mic_level: {level: 0.5}}
            wiz.osName = "windows"
            wiz.busy = true
            var it = wiz.stepItem
            result = {id: wiz.currentId, osName: it.osName, busy: it.busy, level: it.live.mic_level.level,
                      phase: it.ob.phase, hasSetup: it.setup !== undefined}
            it.send("mic_list", {x: 1})
            it.advance()
            result.after = wiz.currentId
            wiz.stepItem.skip()
            wiz.stepItem.back()
            result.back = wiz.currentId
            Qt.callLater(function () { var r = host.result; r.shown = wiz.stepItem.shownCount; host.result = r })
        """)
        self.assertEqual((res["id"], res["osName"], res["busy"], res["level"]), ("mic", "windows", True, 0.5))
        self.assertEqual(res["phase"], "first_run")
        self.assertTrue(res["hasSetup"])
        self.assertEqual(res["shown"], 1)                # onShown() called once for the screen that stayed
        self.assertEqual(res["after"], "hotkey")
        self.assertIn({"cmd": "mic_list", "payload": {"x": 1}}, log)
        self.assertIn({"cmd": "onboarding_set", "payload": {"op": "skip", "id": "hotkey"}}, log)

    def test_default_step_base_loads_the_real_welcome_screen(self):
        body = """
            UI.OnboardingWizard { id: wiz; width: 640; onSend: function (c, p) { host.note(c, p) } }
            Component.onCompleted: wiz.ob = %s
        """ % json.dumps(self.ob())
        res, log, _ = run_qml(body, """
            wiz.openWizard({mode: "full"})
            result = {id: wiz.currentId, real: wiz.stepItem !== null && typeof wiz.stepItem.skipSetup === "function"}
        """)
        self.assertEqual(res, {"id": "welcome", "real": True})

    def test_missing_step_never_traps(self):
        empty = tempfile.mkdtemp(prefix="nimbus-nosteps-")
        body = WIZARD % file_url(empty) + f"\n    Component.onCompleted: wiz.ob = {json.dumps(self.ob(welcome='ok'))}\n"
        res, log, bad = run_qml(body, """
            wiz.openWizard({mode: "full"})
            result = {id: wiz.currentId}
        """, warnings_ok=True)
        self.assertEqual(res["id"], "brain")
        self.assertTrue(any("StepBrain.qml" in m for m in bad), bad)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class StepPieces(unittest.TestCase):
    def test_welcome_found_line_and_trust_copy(self):
        res, _, _ = run_qml(f"""
            OB.StepWelcome {{ id: w; width: 640
                ob: ({{persona: {{os: "windows", osLabel: "Windows 11", hasClaude: true, hasPremiere: false, localServers: []}}, steps: []}}) }}
            OB.StepWelcome {{ id: w2; width: 640; ob: ({{persona: {{}}, steps: []}}) }}
            OB.StepWelcome {{ id: w3; width: 640
                ob: ({{persona: {{os: "linux", desktop: "hyprland", hasClaude: false, localServers: [{{name: "llama"}}]}}, steps: []}}) }}
        """, """
            result = {found: w.foundText, who: w.recipient, none: w2.foundText, who2: w2.recipient, third: w3.foundText, who3: w3.recipient, local: w3.localOnly}
        """)
        self.assertEqual(res["found"], "Found: Windows 11, Claude Code.")
        self.assertEqual(res["who"], "Claude")
        self.assertEqual(res["none"], "")
        self.assertEqual(res["who2"], "the model you pick")
        self.assertEqual(res["third"], "Found: Linux (Hyprland), a local model server.")
        self.assertTrue(res["local"])

    def test_welcome_skip_setup_marks_optional_steps_only(self):
        res, log, _ = run_qml("""
            OB.StepWelcome { id: w; width: 640; ob: ({persona: {}, steps: []})
                onSend: function (cmd, p) { host.note(cmd, p) }
                onSkip: host.note("skipped", {})
                onAdvance: host.note("advanced", {}) }
        """, "w.skipSetup(); w.advance()")
        ids = [l["payload"]["id"] for l in log if l["cmd"] == "onboarding_set"]
        self.assertEqual(ids, ["mic", "hotkey", "voicereply", "connect", "try"])
        self.assertNotIn("brain", ids)
        self.assertNotIn("welcome", ids)
        self.assertEqual([l["cmd"] for l in log if l["cmd"] in ("skipped", "advanced")], ["skipped", "advanced"])

    def test_progress_dots_follow_the_flow(self):
        res, _, _ = run_qml("""
            OB.ProgressDots { id: d; ob: ({steps: [{id: "welcome", status: "ok"}, {id: "brain", status: "ok"}, {id: "mic", status: "todo"},
                                               {id: "hotkey", status: "na"}, {id: "try", status: "todo"}]}); current: "mic" }
        """, """result = {n: d.items.length, pos: d.position, name: d.Accessible.name}""")
        self.assertEqual((res["n"], res["pos"]), (4, 2))                   # na steps are left out
        self.assertEqual(res["name"], "Step 3 of 4: Microphone")

    def test_enter_runs_primary_and_buttons_take_keys(self):
        app()
        src = f"""import QtQuick
import "{WIZ.as_uri()}"
Item {{
    width: 640; height: 400
    property int primary: 0
    property int skipped: 0
    property int backed: 0
    StepFrame {{
        id: f; width: 640; focus: true; stepId: "mic"; title: "T"; lead: "L"; skipText: "Skip"
        ob: ({{steps: [{{id: "welcome", status: "ok"}}, {{id: "mic", status: "todo"}}]}})
        onPrimary: parent.primary++
        onSkip: parent.skipped++
        onBack: parent.backed++
    }}
}}"""
        with tempfile.NamedTemporaryFile("w", suffix=".qml", delete=False) as fh:
            fh.write(src)
        view = QQuickView()
        view.setSource(QUrl.fromLocalFile(fh.name))
        self.assertEqual(view.status(), QQuickView.Status.Ready, [e.toString() for e in view.errors()])
        view.resize(640, 400)
        view.show()
        view.requestActivate()
        pump(150)
        root = view.rootObject()
        QTest.keyClick(view, Qt.Key_Return)
        pump(40)
        self.assertEqual(root.property("primary"), 1)
        QTest.keyClick(view, Qt.Key_Left, Qt.AltModifier)
        pump(40)
        self.assertEqual(root.property("backed"), 1)
        view.close()
        os.unlink(fh.name)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class HostWiring(unittest.TestCase):
    def test_shell_style_host_loads_with_qualified_imports(self):
        """The same moves shell/shell.qml makes: qualified imports, Binding onto Look, Router fed by raw lines, wizard in a layout."""
        stubs = stub_dir()
        body = f"""
        OB.Router {{ id: onboard; ui: QtObject {{ function toClient(m) {{ host.note(m.cmd, m) }} }} }}
        Binding {{ target: OB.Look; property: "sans"; value: "Rubik" }}
        Binding {{ target: OB.Look; property: "reducedMotion"; value: true }}
        property bool autoOpened: false
        Connections {{ target: onboard
            function onOnboardingArrived(ob) {{ if (ob && ob.phase === "first_run" && !host.autoOpened) {{ host.autoOpened = true; wizard.openWizard({{mode: "full"}}) }} }} }}
        UI.OnboardingWizard {{
            id: wizard
            width: 640
            stepBase: "{file_url(stubs)}/"
            ob: onboard.live.onboarding || ({{}})
            setup: onboard.live.setup || ({{}})
            live: onboard.live
            barExpanded: true
            onSend: function (cmd, payload) {{ onboard.send(cmd, payload) }}
        }}
        """
        res, log, _ = run_qml(body, """
            onboard.event("ready", {setup: {ai: false}, onboarding: {phase: "first_run", current: "welcome", welcomeShownAt: 0,
                steps: [{id: "welcome", status: "todo"}, {id: "brain", status: "todo"}, {id: "try", status: "todo"}]}})
            var first = {open: wizard.open, id: wizard.currentId, sans: OB.Look.sans, reduced: OB.Look.reducedMotion}
            onboard.event("ready", {onboarding: {phase: "first_run", current: "welcome", welcomeShownAt: 0, steps: []}})
            result = first
        """)
        self.assertEqual(res, {"open": True, "id": "welcome", "sans": "Rubik", "reduced": True})
        self.assertEqual(log[0]["cmd"], "onboarding_set")
        self.assertEqual(log[0]["payload"]["op"], "shown")
        self.assertEqual(len([l for l in log if l["payload"].get("op") == "shown"]), 1)

    def test_shell_wiring_is_in_place(self):
        shell = (ROOT / "shell" / "shell.qml").read_text(encoding="utf-8")
        for needle in ('import "ui" as UI', 'import "ui/OnboardingWizard" as OB', "OB.Router { id: onboard", "UI.OnboardingWizard",
                       "onboard.event(o.ev, d)", "onboard.voiceLine(line)", "wizard.open", "wizard.handleEsc()", 'phase === "first_run"'):
            self.assertIn(needle, shell)
        self.assertNotIn("SetupCard {", shell)
        sw = (UI / "SettingsWindow.qml").read_text(encoding="utf-8")
        self.assertIn('id: "setup"', sw)
        self.assertIn("SetupPage.qml", sw)
        self.assertIn('id: "discover"', sw)
        self.assertIn("DiscoverPage.qml", sw)

    def test_qmldirs_register_every_component(self):
        wiz = (WIZ / "qmldir").read_text(encoding="utf-8")
        for name in ["Look", "Btn", "StepFrame", "ProgressDots", "StepNode", "InfoRow", "Router", "StepWelcome", "StepBrain", "StepMic",
                     "StepHotkey", "StepVoiceReply", "StepConnect", "StepTry", "MicMeter", "PermissionPrimer", "TipCard", "RepairCard",
                     "ErrorPanel", "EmptyHint", "Copy"]:
            self.assertRegex(wiz, rf"(?m)^(singleton )?{name} 1\.0 {name}\.qml$")
        ui = (UI / "qmldir").read_text(encoding="utf-8")
        for name in ["OnboardingWizard", "SetupPage", "DiscoverPage"]:
            self.assertRegex(ui, rf"(?m)^{name} 1\.0 {name}\.qml$")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class RenderTool(unittest.TestCase):
    def test_render_tool_renders_welcome_and_scenes_clean(self):
        with tempfile.TemporaryDirectory() as out:
            r = subprocess.run([sys.executable, str(ROOT / "tools" / "render_onboarding.py"), "--steps", "welcome", "--states", "todo,error",
                                "--os", "windows,linux", "--scenes", "kit-buttons,kit-frame,wizard-confirm,wizard-nudge", "-o", out],
                               capture_output=True, text=True, timeout=180, env=dict(os.environ, QT_QPA_PLATFORM="xcb"))
            self.assertEqual(r.returncode, 0, r.stderr[-2000:])
            names = sorted(p.name for p in Path(out).glob("*.png"))
            for n in ("welcome-todo-windows.png", "welcome-error-linux.png", "kit-buttons.png", "wizard-confirm.png", "wizard-nudge.png"):
                self.assertIn(n, names)

    def test_render_tool_forces_offscreen_in_code(self):
        text = (ROOT / "tools" / "render_onboarding.py").read_text(encoding="utf-8")
        self.assertRegex(text, r'os\.environ\["QT_QPA_PLATFORM"\]\s*=\s*"offscreen"')


if __name__ == "__main__":
    unittest.main()
