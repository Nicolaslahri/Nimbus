"""Settings > Phone (shell/ui/PhonePage.qml + shell/settings_wiring2/phone.js): switches, pairing, forgetting a phone,
the task page, and the daemon's dispatch revoke answer. Offscreen Qt only.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_ui_phone
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_settings_entry import HAVE_QT, Scene, pump, walk  # noqa: E402

SCENE = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring2/phone.js" as WPhone
Item {
    id: top
    width: 900; height: 1800
    property string sentJson: "[]"
    QtObject {
        id: ui
        property var phoneDevices: null
        property var phoneReach: null
        property var phonePair: null
        property var dispatchState: null
        function toClient(m) { var a = JSON.parse(top.sentJson); a.push(m); top.sentJson = JSON.stringify(a) }
    }
    property alias hostUi: ui
    PhonePage { id: page; objectName: "page"; anchors.fill: parent }
    Component.onCompleted: WPhone.attach(ui, page, Qt)
}
"""

PHONES = {"enabled": True, "allow_lan": False, "push": False, "screen_view": False, "max_devices": 5, "listening": "100.64.1.2:8443",
          "devices": [{"id": "a1", "name": "Pixel", "platform": "android", "fingerprint": "AABB", "last_seen": 0, "online": True},
                      {"id": "b2", "name": "iPhone", "platform": "ios", "fingerprint": "CCDD", "last_seen": 0, "online": False}]}


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class PhonePage(unittest.TestCase):
    def setUp(self):
        self.s = Scene(SCENE)
        self.ui = self.s.root.property("hostUi")
        self.page = self.s.find("page")

    def sent(self):
        return json.loads(self.s.root.property("sentJson"))

    def clear(self):
        self.s.root.setProperty("sentJson", "[]")

    def host(self, **kw):
        for k, v in kw.items():
            self.ui.setProperty(k, v)
        pump(0.1)

    def act(self, name, method):
        from PySide6.QtCore import QMetaObject
        it = self.s.find(name)
        self.assertIsNotNone(it, name)
        QMetaObject.invokeMethod(it, method)
        pump(0.05)

    def texts(self):
        return self.s.shown_texts()

    # ---- can a phone really get here (phone/reach.py)
    def reach(self, **kw):
        path_home = {"id": "home", "label": "At home", "state": "probably_blocked", "level": "bad", "title": "Probably blocked by this computer's firewall",
                     "detail": "The ufw firewall drops it.", "url": "https://192.168.0.61:8790", "cert": "selfsigned",
                     "cert_note": "Safari will say \"This Connection Is Not Private\". Tap Show Details.", "action": {"id": "fix_firewall", "label": "Fix it"}, "qr": False}
        path_ts = {"id": "tailscale", "label": "Anywhere (Tailscale)", "state": "phone_offline", "level": "warn", "title": "Open Tailscale on your phone",
                   "detail": "iPhone has not been online on Tailscale (18 days ago).", "url": "https://pc.tail1.ts.net:8443", "cert": "trusted",
                   "action": {"id": "open_tailscale_phone", "label": "Open Tailscale on your phone"}, "qr": False}
        d = {"headline": {"level": "bad", "title": "A phone cannot reach Nimbus yet", "text": "At home: blocked."}, "paths": [path_ts, path_home],
             "qr_path": None, "firewall": {"kind": "ufw", "port": "probably_blocked", "nimbus_rule": False}, "last": None}
        d.update(kw)
        return d

    def test_blocked_says_so_and_never_the_green_line(self):
        self.host(phoneDevices=PHONES, phoneReach=self.reach())
        t = self.texts()
        self.assertIn("A phone cannot reach Nimbus yet", t)
        self.assertNotIn("A phone can reach Nimbus", t)
        self.assertEqual(self.s.find("phoneStatus").property("severity"), "danger")
        self.assertIn("Probably blocked by this computer's firewall", t)
        self.assertIn("Open Tailscale on your phone", t)
        self.assertIn("https://192.168.0.61:8790", t)
        self.assertTrue(any("This Connection Is Not Private" in x for x in t))

    def test_fix_it_button_asks_for_the_firewall_change(self):
        self.host(phoneDevices=PHONES, phoneReach=self.reach())
        self.clear()
        self.act("phonePathAction_home", "click")
        self.assertIn({"cmd": "phone", "what": "reach_fix"}, self.sent())

    def test_no_pairing_until_a_path_works(self):
        self.host(phoneDevices=PHONES, phoneReach=self.reach())
        self.assertFalse(self.s.find("phonePairStart").property("enabled"))
        ok = self.reach(headline={"level": "ok", "title": "A phone can reach Nimbus", "text": "At home: works."}, qr_path="home")
        ok["paths"][1].update(state="ok", level="ok", qr=True, action=None, title="Works", cert_note="")
        self.host(phoneReach=ok)
        self.assertEqual(self.s.find("phoneStatus").property("severity"), "success")
        self.assertIn("A phone can reach Nimbus", self.texts())
        self.assertTrue(self.s.find("phonePairStart").property("enabled"))

    def test_open_tailscale_button_rechecks(self):
        self.host(phoneDevices=PHONES, phoneReach=self.reach())
        self.clear()
        self.act("phonePathAction_tailscale", "click")
        self.assertIn({"cmd": "phone", "what": "reach_check"}, self.sent())

    def test_result_of_the_fix_and_terminal_fallback(self):
        r = self.reach(last={"ok": False, "message": "Changing the firewall needs your password.", "needs_terminal": "sudo ufw allow 8790", "detail": ""})
        self.host(phoneDevices=PHONES, phoneReach=r)
        self.assertTrue(self.s.find("phoneReachResult").isVisible())
        self.assertTrue(any("sudo ufw allow 8790" in x for x in self.texts()))

    def test_close_again_only_when_nimbus_opened_something(self):
        self.host(phoneDevices=PHONES, phoneReach=self.reach())
        it = self.s.find("phoneReachClose")
        self.assertTrue(it is None or not it.isVisible())
        r = self.reach(firewall={"kind": "ufw", "port": "open", "nimbus_rule": True})
        self.host(phoneReach=r)
        self.clear()
        self.act("phoneReachClose", "click")
        self.assertIn({"cmd": "phone", "what": "reach_close"}, self.sent())

    def test_attach_asks_the_daemon_for_state(self):
        self.assertIn({"cmd": "phone", "what": "refresh"}, self.sent())
        self.assertIn({"cmd": "phone", "what": "reach_check"}, self.sent())
        self.assertIn({"cmd": "dispatch", "what": "status"}, self.sent())

    def test_everything_is_off_until_the_daemon_says_otherwise(self):
        self.assertIn("Off until you turn it on", self.texts())
        self.assertFalse(self.s.find("phoneSwitch_enabled").property("checked"))
        self.assertFalse(self.s.find("phoneSwitch_dispatch").property("checked"))
        self.assertNotIn("Paired phones (0 of 5)", self.texts())

    def test_switch_sends_the_setting(self):
        self.host(phoneDevices={"enabled": False, "devices": []})
        self.clear()
        self.act("phoneSwitch_enabled", "click")
        self.assertIn({"cmd": "phone", "what": "setting", "key": "enabled", "value": True}, self.sent())

    def test_wifi_needs_a_second_yes(self):
        self.host(phoneDevices=PHONES)
        self.clear()
        self.act("phoneSwitch_allow_lan", "click")
        self.assertFalse([m for m in self.sent() if m.get("key") == "allow_lan"], "first press only asks")
        self.assertIsNotNone(self.s.find("phoneLanAsk"))
        self.assertTrue(self.page.property("lanAsk"))
        self.page.setProperty("lanAsk", False)

    def test_paired_phones_listed_and_forget_takes_two_presses(self):
        self.host(phoneDevices=PHONES)
        self.assertIn("Pixel", self.texts())
        self.assertIn("iPhone", self.texts())
        self.assertIn("Connected now · android", self.texts())
        self.clear()
        self.act("phoneForget_a1", "click")
        self.assertEqual([m for m in self.sent() if m.get("what") == "revoke"], [])
        self.assertIn("Press again to forget", self.texts())
        self.act("phoneForget_a1", "click")
        self.assertIn({"cmd": "phone", "what": "revoke", "id": "a1"}, self.sent())

    def test_forget_all_takes_two_presses(self):
        self.host(phoneDevices=PHONES)
        self.clear()
        self.act("phoneForgetAll", "click")
        self.assertEqual([m for m in self.sent() if m.get("what") == "revoke_all"], [])
        self.act("phoneForgetAll", "click")
        self.assertIn({"cmd": "phone", "what": "revoke_all"}, self.sent())

    def test_pair_start_then_nothing_is_approved_by_default(self):
        self.host(phoneDevices=PHONES)
        self.clear()
        self.act("phonePairStart", "click")
        self.assertIn({"cmd": "phone", "what": "pair_start"}, self.sent())
        qr = ["1010", "0101", "1010", "0101"]
        self.host(phonePair={"id": "p1", "state": "waiting", "qr": qr, "expires_in_s": 300, "recv": 0, "where": "Tailscale 100.64.1.2"})
        self.assertTrue(self.s.find("phonePairPanel").isVisible())
        self.assertIn("Scan this with the phone camera", self.texts())
        self.host(phonePair={"id": "p1", "state": "request", "expires_in_s": 300, "recv": 0,
                             "device": {"name": "Pixel 9", "fingerprint": "a1b2c3d4e5f60718"}})
        self.assertEqual(self.s.find("phonePairFingerprint").property("text"), "A1B2 C3D4 E5F6 0718")
        self.assertEqual([m for m in self.sent() if m.get("what") == "pair_decision"], [], "no approval without a press")
        self.clear()
        self.act("phoneApprove", "click")
        self.assertIn({"cmd": "phone", "what": "pair_decision", "id": "p1", "approve": True}, self.sent())
        self.clear()
        self.act("phoneDeny", "click")
        self.assertIn({"cmd": "phone", "what": "pair_decision", "id": "p1", "approve": False}, self.sent())

    def rows(self):
        v = self.page.property("pairRows")
        return v.toVariant() if hasattr(v, "toVariant") else v

    def test_qr_rows_must_be_square(self):
        self.assertEqual(self.rows(), [])
        self.host(phonePair={"id": "x", "state": "waiting", "qr": ["10", "011"], "expires_in_s": 60, "recv": 0})
        self.assertEqual(self.rows(), [], "not square: not a QR code")
        self.host(phonePair={"id": "x", "state": "waiting", "qr": ["10", "01"], "expires_in_s": 60, "recv": 0})
        self.assertEqual(self.rows(), [[True, False], [False, True]])

    def test_task_page_switch_pair_and_forget(self):
        self.clear()
        self.act("phoneSwitch_dispatch", "click")
        self.assertIn({"cmd": "dispatch", "what": "enable"}, self.sent())
        self.host(dispatchState={"on": True, "url": "http://100.64.1.2:8788", "devices": [], "note": ""})
        self.assertTrue(self.s.find("phoneSwitch_dispatch").property("checked"))
        self.clear()
        self.act("dispatchPairStart", "click")
        self.assertIn({"cmd": "dispatch", "what": "pair"}, self.sent())
        self.host(dispatchState={"on": True, "pair": {"url": "http://100.64.1.2:8788", "code": "K7Q2M9", "expires_in": 600, "qr": ""}})
        self.assertEqual(self.s.find("dispatchCode").property("text"), "K7Q2M9")
        # a status answer has no pair: the code stays until the phone shows up in the list
        self.host(dispatchState={"on": True, "url": "http://100.64.1.2:8788", "devices": []})
        self.assertTrue(self.s.find("dispatchPairPanel").isVisible())
        self.host(dispatchState={"on": True, "url": "http://100.64.1.2:8788",
                                 "devices": [{"id": "d9", "name": "Pixel", "last_seen": 0}]})
        self.assertFalse(self.s.find("dispatchPairPanel").isVisible(), "the code was used")
        self.clear()
        self.act("dispatchForget_d9", "click")
        self.assertEqual([m for m in self.sent() if m.get("what") == "revoke"], [])
        self.act("dispatchForget_d9", "click")
        self.assertIn({"cmd": "dispatch", "what": "revoke", "id": "d9"}, self.sent())

    def test_switching_the_task_page_off_clears_the_code(self):
        self.host(dispatchState={"on": True, "pair": {"url": "u", "code": "ABC123", "expires_in": 600}})
        self.assertTrue(self.s.find("dispatchPairPanel").isVisible())
        self.host(dispatchState={"on": False})
        self.assertFalse(self.s.find("dispatchPairPanel").isVisible())


class DispatchRevokeAnswersWithTheList(unittest.TestCase):
    def test_revoke_emits_the_new_device_list(self):
        import dispatch
        events = []
        with tempfile.TemporaryDirectory() as d:
            store = dispatch.Store(d)
            auth = dispatch.Auth(store)
            token = auth.redeem(auth.new_code(), "Pixel", "100.64.0.2")
            self.assertTrue(token)
            dev = auth.devices()[0]
            ctl = dispatch.Controller(None, lambda ev, data: events.append((ev, data)))

            class Svc:
                pass
            svc = Svc()
            svc.auth, svc.url = auth, "http://x"
            svc.keep = type("K", (), {"mode": "tasks"})()
            ctl.svc = svc
            ctl.command({"what": "revoke", "id": dev["id"]})
        ev = [e for e in events if e[0] == "dispatch"]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0][1]["devices"], [])
        self.assertTrue(ev[0][1]["on"])


if __name__ == "__main__":
    unittest.main()
