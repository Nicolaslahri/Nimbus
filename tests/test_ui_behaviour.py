"""Settings > Behaviour: the page (shell/ui/BehaviourPage.qml), its wiring (shell/settings_wiring2/behaviour.js) and the
daemon side (behaviour_settings.py). Offscreen Qt only; nothing touches the real config, the wallet or game mode.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_ui_behaviour
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import behaviour_settings as bs  # noqa: E402
from tests.test_settings_entry import HAVE_QT, Scene, pump  # noqa: E402

SCENE = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring2/behaviour.js" as WBehaviour
Item {
    id: top
    width: 900; height: 2400
    property string sentJson: "[]"
    property string stateJson: "{}"
    property string reviewJson: '{"enabled":true,"seconds":5,"categories":{"email":false},"hover":true,"learn":true}'
    property string readout: JSON.stringify({ loading: page.loading, reviewEnabled: page.reviewEnabled, seconds: page.reviewSeconds,
        incognito: page.incognito, step: page.stepMode, runConfirm: page.runConfirm, autoUpdate: page.autoUpdate, gameOn: page.gameOn,
        gameAuto: page.gameAuto, breaks: page.breaks, offline: page.offlineMode, spend: page.spend, error: page.error,
        feedback: page.feedbackLevel, quiet: page.quiet, local: page.localError })
    QtObject {
        id: ui
        property var behaviourState: JSON.parse(top.stateJson)
        property var reviewSettings: JSON.parse(top.reviewJson)
        property string feedbackLevel: "normal"
        property bool quiet: false
        property bool stepMode: false
        function toClient(m) { top.sentJson = JSON.stringify(JSON.parse(top.sentJson).concat([m])) }
        function setReviewSettings(p) { toClient({ via: "setReviewSettings", p: p }) }
        function forgetReviewLearning() { toClient({ via: "forget" }) }
        function setFeedback(l) { feedbackLevel = l; toClient({ via: "feedback", l: l }) }
        function saveSettings() { toClient({ via: "save", quiet: quiet }) }
        function setStepMode(on) { stepMode = on; toClient({ via: "stepMode", on: on }) }
    }
    BehaviourPage { id: page; anchors.fill: parent }
    Component.onCompleted: { try { WBehaviour.attach(ui, page, Qt) } catch (e) { top.sentJson = JSON.stringify(["ERR " + e]) } }
}
"""

STATE = {"incognito": False, "step_mode": False, "run_confirm": "risky", "auto_update": True, "game": {"on": False, "auto": True},
         "breaks": {"enabled": True, "eye": True, "stretch": False, "water": True, "notify": True, "eye_min": 20, "stretch_min": 45, "water_min": 60},
         "offline_mode": "auto", "offline_now": False, "spend": {"per_order": 1000, "per_day": 3000}, "error": ""}


def click(item):
    from PySide6.QtCore import QMetaObject
    QMetaObject.invokeMethod(item, "toggle")
    QMetaObject.invokeMethod(item, "toggled")


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class BehaviourPage(unittest.TestCase):
    def setUp(self):
        self.s = Scene(SCENE)
        self.top = self.s.root

    def sent(self):
        return json.loads(self.top.property("sentJson"))

    def clear(self):
        self.top.setProperty("sentJson", "[]")

    def r(self):
        return json.loads(self.top.property("readout"))

    def state(self, **kw):
        self.top.setProperty("stateJson", json.dumps(dict(STATE, **kw)))
        pump(0.1)

    def test_attach_asks_for_the_state_and_waits(self):
        self.assertIn({"cmd": "behaviour", "op": "state"}, self.sent())
        self.assertTrue(self.r()["loading"])
        self.state()
        r = self.r()
        self.assertFalse(r["loading"])
        self.assertEqual(r["runConfirm"], "risky")
        self.assertTrue(r["autoUpdate"])
        self.assertEqual(r["spend"], {"per_order": 1000, "per_day": 3000})
        self.assertEqual(r["breaks"]["eye_min"], 20)

    def test_review_controls_use_the_host_functions(self):
        self.state()
        self.clear()
        click(self.s.find("reviewMaster"))
        click(self.s.find("reviewHover"))
        click(self.s.find("reviewLearn"))
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(self.s.find("reviewForget"), "click")
        pump(0.05)
        sent = self.sent()
        self.assertIn({"via": "setReviewSettings", "p": {"enabled": False}}, sent)
        self.assertIn({"via": "setReviewSettings", "p": {"hover": False}}, sent)
        self.assertIn({"via": "setReviewSettings", "p": {"learn": False}}, sent)
        self.assertIn({"via": "forget"}, sent)

    def test_review_categories_report_the_whole_map(self):
        self.state()
        chips = self.s.find("reviewCategories")
        picked = list(chips.property("selected").toVariant())
        self.assertNotIn("email", picked)      # email is off in the host's settings
        self.assertIn("message", picked)
        self.clear()
        chips.setProperty("selected", [c for c in picked if c != "post"])
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(chips, "changed")
        pump(0.05)
        patch = next(m["p"] for m in self.sent() if m.get("via") == "setReviewSettings")
        self.assertIs(patch["categories"]["post"], False)
        self.assertIs(patch["categories"]["message"], True)
        self.assertIs(patch["categories"]["email"], False)

    def test_toggles_send_behaviour_commands(self):
        self.state()
        self.clear()
        for name in ("incognito", "stepMode", "runConfirm", "autoUpdate", "gameMode", "gameAuto"):
            click(self.s.find(name))
        pump(0.05)
        sent = self.sent()
        for key, value in (("incognito", True), ("step_mode", True), ("run_confirm", "always"), ("auto_update", False),
                           ("game_mode", True), ("game_auto", False)):
            self.assertIn({"cmd": "behaviour", "op": "set", "key": key, "value": value}, sent, key)
        self.assertIn({"via": "stepMode", "on": True}, sent)

    def test_feedback_and_quiet_go_through_the_host(self):
        self.state()
        self.clear()
        chips = self.s.find("feedbackLevel")
        chips.setProperty("current", "detailed")
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(chips, "changed")
        click(self.s.find("quietMode"))
        pump(0.05)
        sent = self.sent()
        self.assertIn({"via": "feedback", "l": "detailed"}, sent)
        self.assertIn({"via": "save", "quiet": True}, sent)
        self.assertFalse([m for m in sent if m.get("cmd") == "behaviour"])      # none of these are daemon config

    def test_breaks_and_offline(self):
        self.state()
        self.clear()
        click(self.s.find("breaks_stretch"))
        click(self.s.find("breaksAll"))
        click(self.s.find("breaksNotify"))
        chips = self.s.find("offlineMode")
        chips.setProperty("current", "on")
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(chips, "changed")
        pump(0.05)
        sent = self.sent()
        for key, value in (("breaks_stretch", True), ("breaks_all", False), ("breaks_notify", False), ("offline_mode", "on")):
            self.assertIn({"cmd": "behaviour", "op": "set", "key": key, "value": value}, sent, key)

    def test_quiet_hours_and_water_goal_controls(self):
        self.state(breaks={"enabled": True, "quiet_start": "", "quiet_end": "", "goal_ml": 2000, "glass_ml": 250})
        self.clear()
        click(self.s.find("quietHours"))
        from PySide6.QtCore import Q_ARG, QMetaObject, Qt as QtC
        QMetaObject.invokeMethod(self.s.find("waterGoal"), "activated", QtC.DirectConnection, Q_ARG(int, 3))   # the fourth choice: 2.5 L
        pump(0.05)
        sent = self.sent()
        self.assertIn({"cmd": "behaviour", "op": "set", "key": "quiet_hours", "value": {"start": "22:00", "end": "08:00"}}, sent)
        self.assertIn({"cmd": "behaviour", "op": "set", "key": "water_goal", "value": 2500}, sent)

    def test_spend_limits_are_prefilled_validated_and_saved(self):
        self.state()
        order, day = self.s.find("spendPerOrder"), self.s.find("spendPerDay")
        self.assertEqual(order.property("text"), "1000")
        self.assertEqual(day.property("text"), "3000")
        from PySide6.QtCore import QMetaObject
        self.clear()
        order.setProperty("text", "5000")                        # more than the daily limit: refused on the page
        QMetaObject.invokeMethod(self.s.find("spendSave"), "click")
        pump(0.05)
        self.assertEqual(self.sent(), [])
        self.assertNotEqual(self.r()["local"], "")
        order.setProperty("text", "500")
        day.setProperty("text", "2500")
        QMetaObject.invokeMethod(self.s.find("spendSave"), "click")
        pump(0.05)
        self.assertEqual(self.sent(), [{"cmd": "behaviour", "op": "set", "key": "spend", "value": {"per_order": 500, "per_day": 2500}}])

    def test_spend_row_hidden_without_a_wallet(self):
        self.state(spend=None)
        self.assertFalse(self.s.find("spendSave").isVisible())

    def test_daemon_error_shows(self):
        self.state(error="That can only be changed on this computer.")
        self.assertIn("only be changed", self.r()["error"])


class FakeD:
    def __init__(self):
        self.cfg = {}
        self.net = None
        self.wallet = mock.Mock()


class DaemonSide(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="behaviour_")
        self.saved, self.events = {}, []
        import breaks
        self.breaks = breaks.Breaks(cfg_path=os.path.join(self.tmp, "b.json"), state_path=os.path.join(self.tmp, "s.json"))
        p = mock.patch.object(breaks, "ENGINE", self.breaks)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(bs, "_wallet_limits", return_value={"per_order": 1000.0, "per_day": 3000.0})
        q.start()
        self.addCleanup(q.stop)
        self.d = FakeD()

    def run_cmd(self, o, task=None):
        return bs.handle(self.d, o, lambda ev, data: self.events.append((ev, data)), lambda k, v: self.saved.__setitem__(k, v), task)

    def test_state_event_carries_every_part(self):
        st = self.run_cmd({"op": "state"})
        self.assertEqual(self.events[-1][0], "behaviour_state")
        for k in ("incognito", "step_mode", "run_confirm", "auto_update", "game", "breaks", "offline_mode", "spend"):
            self.assertIn(k, st)
        self.assertEqual(st["run_confirm"], "risky")
        self.assertEqual(st["spend"], {"per_order": 1000.0, "per_day": 3000.0})
        self.assertEqual(st["error"], "")

    def test_step_mode_saves_and_reaches_the_running_task(self):
        gate = mock.Mock()
        self.run_cmd({"op": "set", "key": "step_mode", "value": True}, task=types.SimpleNamespace(gate=gate))
        self.assertIs(self.saved["step_mode"], True)
        gate.step_mode.assert_called_once_with(True)

    def test_run_confirm_only_accepts_risky_or_always(self):
        self.run_cmd({"op": "set", "key": "run_confirm", "value": "always"})
        self.assertEqual(self.saved["run_confirm"], "always")
        st = self.run_cmd({"op": "set", "key": "run_confirm", "value": "off"})
        self.assertNotEqual(st["error"], "")
        self.assertEqual(self.saved["run_confirm"], "always")

    def test_auto_update_and_offline_mode(self):
        self.run_cmd({"op": "set", "key": "auto_update", "value": False})
        self.assertIs(self.saved["auto_update"], False)
        st = self.run_cmd({"op": "set", "key": "offline_mode", "value": "sometimes"})
        self.assertNotEqual(st["error"], "")
        self.run_cmd({"op": "set", "key": "offline_mode", "value": "on"})
        self.assertEqual(self.saved["offline_mode"], "on")

    def test_incognito_goes_to_the_learner(self):
        import learning_hooks as lh
        fake = mock.Mock()
        fake.incognito.return_value = True
        with mock.patch.object(lh, "_L", fake):
            st = self.run_cmd({"op": "set", "key": "incognito", "value": True})
        fake.command.assert_called_once_with("incognito", on=True)
        self.assertTrue(st["incognito"])

    def test_game_mode_uses_the_existing_command(self):
        import gamemode
        gm = mock.Mock(on=False)
        gm.cfg = {"auto": True}
        with mock.patch.object(gamemode, "get", return_value=gm), mock.patch.object(gamemode, "command") as cmd:
            self.run_cmd({"op": "set", "key": "game_mode", "value": True})
            self.run_cmd({"op": "set", "key": "game_auto", "value": False})
        cmd.assert_called_once_with(True, gm)
        self.assertEqual(self.saved["game_mode"]["auto"], False)
        self.assertIs(gm.cfg["auto"], False)

    def test_breaks_use_the_engine_and_clamp(self):
        self.run_cmd({"op": "set", "key": "breaks_stretch", "value": False})
        self.assertIs(self.breaks.cfg["stretch"], False)
        self.run_cmd({"op": "set", "key": "eye_min", "value": 30})
        self.assertEqual(self.breaks.cfg["eye_min"], 30)
        st = self.run_cmd({"op": "set", "key": "eye_min", "value": 1})
        self.assertNotEqual(st["error"], "")
        self.assertEqual(self.breaks.cfg["eye_min"], 30)
        self.run_cmd({"op": "set", "key": "breaks_notify", "value": False})
        self.assertIs(self.breaks.cfg["notify"], False)
        with open(os.path.join(self.tmp, "b.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["eye_min"], 30)

    def test_quiet_hours_and_water_goal(self):
        st = self.run_cmd({"op": "set", "key": "quiet_hours", "value": {"start": "22:00", "end": "07:30"}})
        self.assertEqual(st["error"], "")
        self.assertEqual((self.breaks.cfg["quiet_start"], self.breaks.cfg["quiet_end"]), ("22:00", "07:30"))
        self.assertEqual((st["breaks"]["quiet_start"], st["breaks"]["quiet_end"]), ("22:00", "07:30"))
        for bad in ({"start": "22:00", "end": "22:00"}, {"start": "late", "end": "08:00"}, "22:00"):
            self.assertNotEqual(self.run_cmd({"op": "set", "key": "quiet_hours", "value": bad})["error"], "")
        self.assertEqual(self.breaks.cfg["quiet_start"], "22:00")        # a refusal changes nothing
        self.run_cmd({"op": "set", "key": "quiet_hours", "value": None})
        self.assertEqual((self.breaks.cfg["quiet_start"], self.breaks.cfg["quiet_end"]), ("", ""))
        st = self.run_cmd({"op": "set", "key": "water_goal", "value": 2500})
        self.assertEqual((st["error"], self.breaks.cfg["goal_ml"], st["breaks"]["goal_ml"]), ("", 2500, 2500))
        for bad in (100, 9000, "2000", True):
            self.assertNotEqual(self.run_cmd({"op": "set", "key": "water_goal", "value": bad})["error"], "")
        self.assertEqual(self.breaks.cfg["goal_ml"], 2500)
        self.assertNotEqual(self.run_cmd({"op": "set", "key": "water_goal", "value": 3000, "source": "phone"})["error"], "")

    def test_spend_limits_validate_and_use_the_wallet_ui_role(self):
        self.run_cmd({"op": "set", "key": "spend", "value": {"per_order": 500, "per_day": 2500}})
        self.d.wallet.call.assert_called_once_with("set_settings", _as="ui", per_order_limit=500.0, per_day_limit=2500.0)
        self.d.wallet.call.reset_mock()
        for bad in ({"per_order": 900, "per_day": 100}, {"per_order": -1, "per_day": 5}, {"per_order": "9", "per_day": 9},
                    {"per_order": True, "per_day": 9}, {"per_order": 1, "per_day": 10**9}, None):
            self.assertNotEqual(self.run_cmd({"op": "set", "key": "spend", "value": bad})["error"], "", bad)
        self.d.wallet.call.assert_not_called()

    def test_nothing_changes_from_the_phone_or_mcp(self):
        for src in ("phone", "mcp", "api", "remote", "model"):
            st = self.run_cmd({"op": "set", "key": "spend", "value": {"per_order": 9999, "per_day": 99999}, "source": src})
            self.assertNotEqual(st["error"], "", src)
            self.run_cmd({"op": "set", "key": "run_confirm", "value": "always", "source": src})
        self.d.wallet.call.assert_not_called()
        self.assertEqual(self.saved, {})
        self.assertEqual(self.run_cmd({"op": "state", "source": "phone"})["error"], "")     # reading is fine

    def test_wallet_failure_is_a_message_not_a_crash(self):
        self.d.wallet.call.side_effect = RuntimeError("wallet is not running")
        st = self.run_cmd({"op": "set", "key": "spend", "value": {"per_order": 5, "per_day": 5}})
        self.assertIn("wallet", st["error"])

    def test_unknown_key(self):
        self.assertNotEqual(self.run_cmd({"op": "set", "key": "nope", "value": 1})["error"], "")

    def test_daemon_dispatches_the_command(self):
        src = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        self.assertIn('elif cmd == "behaviour"', src)


if __name__ == "__main__":
    unittest.main()
