"""Settings > Wallet and the pay / approval cards, offscreen: WalletPage (settings_wiring2/wallet.js) and WalletCards over the
real WalletHost, with the daemon's event payloads fed in and every command it would receive recorded. Secrets never appear
in any readout; a yes goes out only after a click and never carries a remote `source`.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_ui_wallet
"""
from __future__ import annotations

import json
import os
import sys
import time
import unittest
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.test_settings_entry import HAVE_QT, Scene, pump  # noqa: E402

UI = """
    QtObject {
        id: ui
        property bool iconFont: false
        property real fs: 1
        property string sans: "sans-serif"
        property color hairline: "#24ffffff"
        property color cyan: "#83e4fa"
        property color violet: "#bdaaff"
        property color ink: "#f5f5ff"
        property color dim: "#b0b4ce"
        property color danger: "#ff899c"
        property color onAccent: "#121929"
        property color toggleOff: "#46495d"
        property var walletHost: wh
        function toClient(m) { top.sentJson = JSON.stringify(JSON.parse(top.sentJson).concat([m])) }
    }
    WalletHost { id: wh; ui: ui }
    function feed(ev, js) { return wh.onEvent(ev, JSON.parse(js)) }
    function submit(kind, task, text) { return wh.sink.submit(kind, task, text) }
    function answer(name, arg) { wh[name](arg) }
"""

PAGE = """
import QtQuick
import "%(shell_ui)s"
import "%(shell)s/settings_wiring2/wallet.js" as WWallet
Item {
    id: top
    width: 760; height: 1900
    property string sentJson: "[]"
    property string readout: JSON.stringify({ state: wh.state, error: wh.error, notice: wh.notice, items: wh.items, audit: wh.audit,
        inSetup: page.inSetup, createFailed: wh.createFailed, adding: page.adding, formError: page.formError })
""" + UI + """
    WalletPage { id: page; objectName: "page"; anchors.fill: parent }
    Component.onCompleted: WWallet.attach(ui, page, Qt)
}
"""

CARDS = """
import QtQuick
import QtQuick.Layouts
import "%(shell_ui)s"
Item {
    id: top
    width: 620; height: 1400
    property string sentJson: "[]"
    property string readout: JSON.stringify({ confirm: wh.confirm ? wh.confirm.kind : null, handoff: wh.handoff ? wh.handoff.state : null,
        notice: wh.notice })
""" + UI + """
    ColumnLayout { width: 600; WalletCards { id: cards; objectName: "cards"; ui: ui; host: wh } }
}
"""

PAY = {"id": "c1", "task": "o1", "merchant": "Blinkit", "origin": "https://blinkit.com",
       "lines": [{"name": "Amul milk 500 ml", "qty": 2, "unit_price": 30.0, "line_total": 60.0}], "fees": [{"label": "Delivery", "amount": 15.0}],
       "discounts": [], "total": 75.0, "currency": "INR", "address_display": "Home, Pune", "payment_hint": "Visa ••1111",
       "slot_or_eta": "10 min", "cart_hash": "sha256:abc", "needs_extra_confirm": False, "reasons": [], "findings": [],
       "expires_at": 0, "first_time_merchant": False}


def card(**kw):
    d = dict(PAY)
    d.update(kw)
    d["expires_at"] = time.time() + 300
    return d


APPROVAL = {"id": "a1", "task": "o1", "merchant": "blinkit.com", "origin": "https://blinkit.com", "lines": [], "fees": [], "discounts": [],
            "total": 0, "currency": "", "address_display": "", "payment_hint": "login:blinkit", "slot_or_eta": "", "cart_hash": "",
            "needs_extra_confirm": False, "reasons": ["Nimbus wants to use login:blinkit on blinkit.com"], "findings": [],
            "expires_at": 0, "first_time_merchant": False}


class Base(unittest.TestCase):
    def sent(self):
        return json.loads(self.top.property("sentJson"))

    def clear(self):
        self.top.setProperty("sentJson", "[]")

    def r(self):
        return json.loads(self.top.property("readout"))

    def call(self, name, *args):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC
        QMetaObject.invokeMethod(self.top, name, QtC.DirectConnection, *[Q_ARG("QVariant", a) for a in args])

    def feed(self, ev, data):
        self.call("feed", ev, json.dumps(data))
        pump(0.1)

    def wallet(self, cmd, result=None, ok=True, error=""):
        self.feed("wallet", {"cmd": cmd, "ok": ok, **({"result": result} if ok else {"error": error})})

    def submit(self, kind, text, task=""):
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt as QtC, Q_RETURN_ARG
        QMetaObject.invokeMethod(self.top, "submit", QtC.DirectConnection, Q_ARG("QVariant", kind), Q_ARG("QVariant", task), Q_ARG("QVariant", text))
        pump(0.05)

    def click(self, name):
        from PySide6.QtCore import QMetaObject
        it = self.s.find(name)
        self.assertIsNotNone(it, name)
        QMetaObject.invokeMethod(it, "click")
        pump(0.15)

    def cmds(self):
        return [m.get("cmd") for m in self.sent()]

    def no_remote_source(self):
        for m in self.sent():
            self.assertNotIn("source", m, m)


STATUS_UNLOCKED = {"backend": {"name": "local", "state": "unlocked", "unlock_mode": "password", "items": 2, "note": ""}, "locked": False,
                   "autolock_s": 300, "store_cvv": False, "audit_ok": True,
                   "settings": {"per_order_limit": 1000.0, "per_day_limit": 3000.0, "autolock_s": 300, "merchant_allowlist": [],
                                "store_cvv": False, "remote_pay_yes": False}}
HINTS = [{"handle": "login:blinkit", "text": "Blinkit: n•••@example.com"}, {"handle": "card:hdfc", "text": "Visa ••1111"}]


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class WalletPageTests(Base):
    def setUp(self):
        self.s = Scene(PAGE)
        self.top = self.s.root
        pump(0.1)

    def unlocked(self):
        self.wallet("wallet.status", STATUS_UNLOCKED)
        self.wallet("wallet.hints", HINTS)
        self.wallet("wallet.audit", [{"seq": 1, "ts": 1700000000.0, "action": "unlock", "outcome": "ok", "hash": "x"}])

    def test_page_asks_the_daemon_for_the_wallet_state_when_it_opens(self):
        self.assertEqual(self.cmds()[:1], ["wallet.status"])

    def test_locked_page_shows_the_unlock_box_and_no_items(self):
        self.wallet("wallet.status", {"backend": {"name": "local", "state": "locked", "unlock_mode": "password", "items": None}, "locked": True,
                                      "autolock_s": 300, "store_cvv": False, "audit_ok": True})
        shown = self.s.shown_texts()
        self.assertIn("Wallet locked", shown)
        self.assertIsNotNone(self.s.find("unlockLoader"))
        self.assertNotIn("Add an item", shown)

    def test_unlock_sends_the_password_once_and_a_wrong_one_is_a_plain_error(self):
        self.submit("master", "Correct-horse-battery-1", "unlock")
        sent = [m for m in self.sent() if m["cmd"] == "wallet.unlock"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["password"], "Correct-horse-battery-1")
        self.no_remote_source()
        self.wallet("wallet.unlock", ok=False, error="wallet: locked")
        self.assertIn("That password did not unlock the wallet", self.r()["error"])
        self.assertNotIn("Correct-horse", json.dumps(self.r()))
        self.assertTrue(any("did not unlock" in t for t in self.s.shown_texts()))

    def test_unlocked_loads_items_and_audit_and_shows_masked_hints_only(self):
        self.clear()
        self.wallet("wallet.status", STATUS_UNLOCKED)
        self.assertIn("wallet.hints", self.cmds())
        self.assertIn("wallet.audit", self.cmds())
        self.wallet("wallet.hints", HINTS)
        shown = self.s.shown_texts()
        self.assertIn("Wallet unlocked", shown)
        self.assertIn("Visa ••1111", shown)
        self.assertIn("Show", shown, "the daemon can show a saved value after the master password")
        self.assertIn("Add an item", shown)

    def test_show_sends_the_master_password_once_and_the_value_comes_back_privately_for_20_seconds(self):
        self.unlocked()
        self.clear()
        self.click("reveal")                                   # the first item's Show button opens the secure field
        self.assertIsNotNone(self.s.find("secureField"))
        self.submit("reauth", "Correct-horse-battery-1", "card:hdfc")
        sent = [m for m in self.sent() if m["cmd"] == "wallet.reveal"]
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["handle"], sent[0]["password"]), ("card:hdfc", "Correct-horse-battery-1"))
        self.assertNotIn("source", sent[0])
        self.assertNotIn("Correct-horse", json.dumps(self.r()))
        self.assertNotIn("4111", json.dumps(self.r()))
        self.feed("wallet", {"cmd": "wallet.reveal", "ok": True, "result": {"revealed": "card:hdfc", "role": "cc-number", "show_s": 20}})
        self.assertNotIn("4111", " ".join(self.s.shown_texts()))
        self.assertTrue(self.feed_ev("wallet_reveal", {"handle": "card:hdfc", "role": "cc-number", "value": "4111 1111 1111 1111", "show_s": 20}))
        self.assertIn("4111 1111 1111 1111", self.s.shown_texts())
        self.assertNotIn("4111", json.dumps(self.r()), "the host keeps no copy")
        self.click("hide")
        self.assertNotIn("4111 1111 1111 1111", self.s.shown_texts())

    def feed_ev(self, ev, data):
        self.call("feed", ev, json.dumps(data))
        pump(0.1)
        return True

    def test_show_with_a_wrong_password_is_a_plain_error_and_shows_nothing(self):
        self.unlocked()
        self.submit("reauth", "wrong", "card:hdfc")
        self.feed("wallet", {"cmd": "wallet.reveal", "ok": False, "error": "wallet: locked"})
        self.assertIn("Nothing was shown", self.r()["error"])
        self.assertNotIn("wrong", json.dumps(self.r()))
        self.assertNotIn("4111", " ".join(self.s.shown_texts()))

    def test_show_is_refused_for_a_name_that_is_not_a_handle(self):
        self.unlocked()
        self.clear()
        self.submit("reauth", "pw", "not a handle; rm")
        self.assertEqual([m for m in self.sent() if m["cmd"] == "wallet.reveal"], [])

    def test_audit_uses_the_services_ts_field_as_the_time(self):
        self.unlocked()
        self.assertEqual(self.r()["audit"][0]["at"], 1700000000.0)

    def test_delete_asks_first_and_only_the_yes_deletes(self):
        self.unlocked()
        self.clear()
        self.click("delete")
        dlg = self.s.find("deleteDialog")
        self.assertTrue(dlg.property("shown"))
        self.assertNotIn("wallet.delete", self.cmds(), "nothing is deleted before the answer")
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(dlg, "_reject")
        pump(0.1)
        self.assertNotIn("wallet.delete", self.cmds())
        self.click("delete")
        QMetaObject.invokeMethod(self.s.find("deleteDialog"), "_accept")
        pump(0.1)
        d = [m for m in self.sent() if m["cmd"] == "wallet.delete"]
        self.assertEqual(len(d), 1)
        self.assertIn(d[0]["handle"], ("login:blinkit", "card:hdfc"))
        self.wallet("wallet.delete", {"ok": True})
        self.assertIn("wallet.hints", self.cmds()[-3:])

    def test_add_a_login_sends_one_put_and_clears_the_form(self):
        self.unlocked()
        self.click("addToggle")
        for name, text in (("fName", "Blinkit Shop"), ("fUser", "me@example.com"), ("fPass", "s3cret-Pass!"), ("fOrigin", "www.blinkit.com")):
            self.s.find(name).setProperty("text", text)
        self.clear()
        self.page_call("saveItem")
        put = [m for m in self.sent() if m["cmd"] == "wallet.put"]
        self.assertEqual(len(put), 1)
        self.assertEqual(put[0]["handle"], "login:blinkit-shop")
        self.assertEqual(put[0]["fields"], {"username": "me@example.com", "password": "s3cret-Pass!"})
        self.assertEqual(put[0]["origins"], ["https://www.blinkit.com"])
        self.assertEqual(self.s.find("fPass").property("text"), "")
        self.no_remote_source()
        self.assertNotIn("s3cret", json.dumps(self.r()))

    def page_call(self, name):
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(self.s.find("page"), name)
        pump(0.1)

    def test_bad_input_is_refused_before_anything_is_sent(self):
        self.unlocked()
        self.click("addToggle")
        self.clear()
        self.page_call("saveItem")                       # no name
        self.assertEqual(self.sent(), [])
        self.assertTrue(self.r()["formError"])
        self.s.find("page").setProperty("kind", "upi")
        self.s.find("fName").setProperty("text", "Me")
        self.s.find("fUpi").setProperty("text", "not-a-upi")
        self.page_call("saveItem")
        self.assertEqual(self.sent(), [])
        self.assertIn("name@bank", self.r()["formError"])

    def test_card_cvv_is_offered_only_when_storing_it_is_on(self):
        self.unlocked()
        self.click("addToggle")
        self.s.find("page").setProperty("kind", "card")
        pump(0.1)
        self.assertFalse(self.s.find("fCvv").isVisible())

    def test_first_run_shows_setup_and_a_matching_password_creates_the_vault(self):
        self.wallet("wallet.status", {"backend": {"name": "local", "state": "uninitialised", "unlock_mode": None}, "locked": True,
                                      "autolock_s": 300, "store_cvv": False, "audit_ok": True})
        self.assertIn("Where should passwords and cards live?", self.s.shown_texts())
        self.clear()
        self.submit("master_new", "short")
        self.assertEqual(self.sent(), [])
        self.submit("master_new", "long-enough-pass-1")
        self.submit("master_confirm", "long-enough-pass-2")      # a mismatch creates nothing
        self.assertEqual(self.sent(), [])
        self.submit("master_new", "long-enough-pass-1")
        self.submit("master_confirm", "long-enough-pass-1")
        create = [m for m in self.sent() if m["cmd"] == "wallet.create"]
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0]["password"], "long-enough-pass-1")
        self.assertNotIn("long-enough", json.dumps(self.r()))

    def test_a_refused_create_shows_an_error_and_starts_the_wizard_again(self):
        self.wallet("wallet.status", {"backend": {"name": "local", "state": "uninitialised", "unlock_mode": None}, "locked": True,
                                      "autolock_s": 300, "store_cvv": False, "audit_ok": True})
        self.submit("master_new", "long-enough-pass-1")
        self.submit("master_confirm", "long-enough-pass-1")
        self.wallet("wallet.create", ok=False, error="wallet: bad_request")
        self.assertTrue(self.r()["createFailed"])
        self.assertIn("could not be created", self.r()["error"])

    def test_limits_save_goes_to_wallet_settings(self):
        self.unlocked()
        self.click("tabLimits")
        self.clear()
        self.s.find("perOrderInput").setProperty("text", "500")
        pump(0.05)
        from PySide6.QtCore import QMetaObject
        QMetaObject.invokeMethod(self.s.find("settingsLoader").property("item"), "apply")
        pump(0.1)
        st = [m for m in self.sent() if m["cmd"] == "wallet.settings"]
        self.assertEqual(len(st), 1, self.sent())
        self.assertEqual(st[0]["changes"], {"per_order_limit": 500})

    def test_forget_all_needs_the_typed_phrase(self):
        self.unlocked()
        self.clear()
        self.click("forget")
        self.assertEqual(self.sent(), [])
        self.assertFalse(self.s.find("forgetConfirm").property("enabled"))
        self.s.find("confirmField").setProperty("text", "FORGET ALL")
        pump(0.05)
        self.click("forgetConfirm")
        f = [m for m in self.sent() if m["cmd"] == "wallet.forget_all"]
        self.assertEqual(f, [{"cmd": "wallet.forget_all", "confirm": "FORGET ALL"}])

    def test_lock_sends_lock_and_empties_the_list(self):
        self.unlocked()
        self.clear()
        self.click("lock")
        self.assertIn("wallet.lock", self.cmds())
        self.assertEqual(self.r()["items"], [])

    def test_wallet_service_down_is_said_plainly(self):
        self.wallet("wallet.status", ok=False, error="the wallet is not running")
        self.assertEqual(self.r()["state"], "down")
        self.assertTrue(self.s.find("walletDown").isVisible())

    def test_no_wallet_text_is_markup(self):
        import re
        for f in ("ui/WalletPage.qml", "ui/WalletCards.qml", "wallet_panel.qml", "wallet_items.qml"):
            src = (ROOT / "shell" / f).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"StyledText|RichText|Text\.AutoText", src), f)


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class WalletCardsTests(Base):
    def setUp(self):
        self.s = Scene(CARDS)
        self.top = self.s.root

    def test_nothing_shows_until_the_daemon_asks(self):
        self.assertFalse(self.s.find("cards").isVisible())

    def test_pay_card_pay_needs_the_arm_delay_the_box_and_a_click_then_carries_the_cart_hash(self):
        self.feed("confirm_card", card(needs_extra_confirm=True, reasons=["first_time_merchant: First order from Blinkit"]))
        self.assertEqual(self.r()["confirm"], "pay")
        self.assertTrue(self.s.find("payLoader").isVisible())
        pay = self.s.find("pay")
        self.assertFalse(pay.property("enabled"), "a fresh card ignores clicks")
        pump(1.1)
        self.assertFalse(pay.property("enabled"), "an extra-confirm card needs the box ticked")
        self.s.find("payLoader").property("item").setProperty("acknowledged", True)
        pump(0.1)
        self.assertTrue(pay.property("enabled"))
        self.clear()
        self.click("pay")
        a = self.sent()
        self.assertEqual(len(a), 1)
        self.assertEqual({k: a[0][k] for k in ("cmd", "id", "ok", "action", "cart_hash", "acknowledged")},
                         {"cmd": "shop.confirm", "id": "c1", "ok": True, "action": "pay", "cart_hash": "sha256:abc", "acknowledged": True})
        self.no_remote_source()
        self.assertIsNone(self.r()["confirm"])
        self.call("answer", "answerPay", "pay")           # a second answer for the same card goes nowhere
        self.assertEqual(len(self.sent()), 1)

    def test_pay_card_has_no_review_button_and_cancel_is_a_no(self):
        self.feed("confirm_card", card())
        self.assertFalse(self.s.find("review").isVisible())
        self.clear()
        self.click("cancel")
        a = self.sent()[0]
        self.assertEqual((a["cmd"], a["ok"], a["action"], a["id"]), ("shop.confirm", False, "deny", "c1"))

    def test_approval_card_names_the_item_and_allow_is_one_click_after_the_arm_delay(self):
        self.feed("wallet", {"cmd": "wallet.hints", "ok": True, "result": HINTS})
        self.feed("confirm_card", APPROVAL)
        self.assertEqual(self.r()["confirm"], "approval")
        shown = self.s.shown_texts()
        self.assertIn("Let Nimbus use this?", shown)
        self.assertIn("Blinkit: n•••@example.com", shown)
        self.clear()
        self.click("allowOnce")
        self.assertEqual(self.sent(), [], "not armed yet")
        pump(0.9)
        self.click("allowOnce")
        a = self.sent()
        self.assertEqual(len(a), 1)
        self.assertEqual((a[0]["cmd"], a[0]["id"], a[0]["ok"], a[0]["action"]), ("shop.confirm", "a1", True, "approve_item"))
        self.no_remote_source()

    def test_approval_deny_is_a_no(self):
        self.feed("confirm_card", APPROVAL)
        self.clear()
        self.click("deny")
        a = self.sent()[0]
        self.assertEqual((a["id"], a["ok"]), ("a1", False))

    def test_question_card_yes_waits_for_the_arm_delay(self):
        self.feed("confirm_card", dict(APPROVAL, id="m1", payment_hint="", merchant="Blinkit", reasons=["First order from this shop: check the address."],
                                       first_time_merchant=True))
        self.assertEqual(self.r()["confirm"], "ask")
        self.assertTrue(self.s.find("askCard").isVisible())
        self.clear()
        self.click("askYes")
        self.assertEqual(self.sent(), [])
        pump(0.8)
        self.click("askYes")
        a = self.sent()[0]
        self.assertEqual((a["cmd"], a["id"], a["ok"], a["action"]), ("shop.confirm", "m1", True, "continue"))

    def test_handoff_waits_for_the_users_finished_click_and_the_page_holds_the_cvv(self):
        self.feed("handoff", {"task": "o9", "state": "waiting_user_otp", "merchant": "Blinkit", "message": "Finish this in the browser, then press Continue.",
                              "cancellable": True, "at": time.time()})
        self.assertEqual(self.r()["handoff"], "waiting_user_otp")
        self.assertTrue(self.s.find("continue").isVisible())
        self.assertFalse(self.s.find("showBrowser").isVisible(), "there is no daemon command to raise the browser")
        self.clear()
        self.click("continue")
        a = self.sent()
        self.assertEqual((a[0]["cmd"], a[0]["id"], a[0]["ok"], a[0]["action"]), ("shop.confirm", "ho9", True, "continue"))
        self.no_remote_source()

    def test_cvv_is_typed_in_the_shops_page_not_in_a_nimbus_field(self):
        self.feed("handoff", {"task": "o9", "state": "waiting_user_cvv", "merchant": "Blinkit", "message": "Finish this in the browser, then press Continue.",
                              "cancellable": True, "at": time.time()})
        loader = self.s.find("cvvLoader")
        self.assertTrue(loader is None or loader.property("item") is None, "no native CVV field when the daemon cannot take one")
        self.assertTrue(self.s.find("continue").isVisible())

    def test_cvv_secure_field_appears_when_the_daemon_asks_and_the_code_goes_out_once_as_shop_cvv(self):
        self.feed("handoff", {"task": "o9", "state": "waiting_user_cvv", "merchant": "Blinkit", "message": "Type your card CVV below.",
                              "cancellable": True, "secure_input": True, "at": time.time()})
        self.assertIsNotNone(self.s.find("secureField"), "the daemon can take a typed CVV now")
        self.assertFalse(self.s.find("continue").isVisible(), "Continue comes after the CVV was filled in")
        self.clear()
        self.submit("cvv", "913", task="o9")
        sent = self.sent()
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["cmd"], sent[0]["task"], sent[0]["value"]), ("shop.cvv", "o9", "913"))
        self.assertNotIn("source", sent[0])
        self.assertNotIn("913", json.dumps(self.r()))
        self.clear()
        self.submit("cvv", "12", task="o9")                       # not 3 or 4 digits: not taken, nothing sent
        self.submit("cvv", "12a4", task="o9")
        self.assertEqual(self.sent(), [])
        # the daemon says it was filled: the field goes, Continue stays
        self.feed("handoff", {"task": "o9", "state": "waiting_user_cvv", "merchant": "Blinkit", "message": "Your CVV was filled in.",
                              "cancellable": True, "at": time.time()})
        self.assertTrue(self.s.find("continue").isVisible())

    def test_a_cvv_the_page_refused_says_so_in_a_notice(self):
        self.feed("shop", {"cmd": "shop.cvv", "ok": False, "error": "the page did not take the CVV"})
        self.assertIn("could not fill the CVV", self.r()["notice"])

    def test_cancel_a_handoff_answers_no_and_stops_the_order(self):
        self.feed("handoff", {"task": "o9", "state": "waiting_user_3ds", "merchant": "Blinkit", "message": "x", "cancellable": True, "at": time.time()})
        self.clear()
        self.click("cancel")
        c = self.sent()
        self.assertEqual((c[0]["cmd"], c[0]["id"], c[0]["ok"]), ("shop.confirm", "ho9", False))
        self.assertEqual((c[1]["cmd"], c[1]["task"]), ("shop.cancel", "o9"))
        self.assertIsNone(self.r()["handoff"])

    def test_a_placed_order_shows_the_result_card_and_closes_the_open_card(self):
        self.feed("confirm_card", card())
        self.feed("shop_state", {"task": "o1", "state": "placed", "message": "", "total": 75.0})
        self.assertIsNone(self.r()["confirm"])
        self.assertEqual(self.r()["handoff"], "done")
        self.assertIn("Order placed", self.s.shown_texts())

    def test_a_blocked_order_is_not_shown_as_placed(self):
        self.feed("shop_state", {"task": "o1", "state": "blocked", "message": "Over your limit"})
        self.assertNotIn("Order placed", self.s.shown_texts())

    def test_unknown_events_are_not_taken(self):
        self.call("feed", "say", "{}")
        self.assertIsNone(self.r()["confirm"])


if __name__ == "__main__":
    unittest.main()
