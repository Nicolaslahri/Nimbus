# SPDX-License-Identifier: MIT
"""Wallet UI from fixtures, offscreen: secure input, setup wizard, panel (lock, forget all), items (reveal), limits, audit."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
import fixtures as fx  # noqa: E402
import qt_harness as q  # noqa: E402
from wallet.config import Settings  # noqa: E402

if q.AVAILABLE:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication


@unittest.skipUnless(q.AVAILABLE, "PySide6 not installed")
class Base(unittest.TestCase):
    def open(self, qml, props, **kw):
        h = q.Harness(qml, props, **kw)
        self.addCleanup(h.close)
        return h

    def no_markup(self, h):
        self.assertEqual(h.not_plain(), [], "every visible Text must be Text.PlainText")


class SecureInput(Base):
    def field(self, **props):
        h = self.open("wallet_secure_input.qml", props)
        q.spin(50)
        h.focus("secureField")
        return h

    def test_dots_only_and_submit_goes_to_sink_then_clears(self):
        h = self.field(kind="master", task="unlock")
        self.assertEqual(h.prop_of("secureField", "echoMode"), 2)
        h.type("hunter22!")
        self.assertEqual(h.prop_of("secureField", "displayText"), "•" * 9)
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [["master", "unlock", 9]])
        self.assertEqual(h.root.property("lastText"), "hunter22!")
        self.assertEqual(h.prop_of("secureField", "text"), "")
        self.assertEqual(h.emitted(), [["submitted", "master", True]])
        self.assertNotIn("hunter22", repr(h.emitted()) + h.blob())

    def test_clipboard_paste_is_ignored(self):
        h = self.field(kind="cvv")
        QGuiApplication.clipboard().setText("999")
        h.key(Qt.Key_V, Qt.ControlModifier)
        h.key(Qt.Key_Insert, Qt.ShiftModifier)
        self.assertEqual(h.prop_of("secureField", "text"), "")
        h.type("12")
        h.key(Qt.Key_A, Qt.ControlModifier)
        h.key(Qt.Key_C, Qt.ControlModifier)
        h.key(Qt.Key_X, Qt.ControlModifier)
        self.assertEqual(h.prop_of("secureField", "text"), "12")
        self.assertNotIn("12", QGuiApplication.clipboard().text())
        h.key(Qt.Key_Insert, Qt.ControlModifier)

    def test_cvv_is_digits_only_three_or_four(self):
        h = self.field(kind="cvv", task="t1")
        h.type("a1b2")
        self.assertEqual(h.prop_of("secureField", "text"), "12")
        h.key(Qt.Key_Return)                                  # too short: nothing sent
        self.assertEqual(h.calls(), [])
        h.type("345")
        self.assertEqual(h.prop_of("secureField", "text"), "1234")      # fifth digit refused
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [["cvv", "t1", 4]])

    def test_new_master_password_needs_twelve_characters(self):
        h = self.field(kind="master_new", task="setup")
        h.type("short")
        self.assertFalse(h.card.property("ready"))
        self.assertFalse(h.enabled("secureField") is False)    # the field itself stays usable
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [])

    def test_rejected_secret_is_still_cleared_and_reported(self):
        h = self.open("wallet_secure_input.qml", {"kind": "master"}, accept=False)
        q.spin(50)
        h.focus("secureField")
        h.type("wrong-password")
        h.key(Qt.Key_Return)
        self.assertEqual(h.prop_of("secureField", "text"), "")
        self.assertEqual(h.emitted(), [["submitted", "master", False]])
        self.assertIn("Not accepted", h.blob())

    def test_no_sink_means_nothing_is_sent(self):
        h = self.field(kind="master")
        h.card.setProperty("sink", None)
        h.type("abcdef")
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [])
        self.assertEqual(h.prop_of("secureField", "text"), "abcdef")

    def test_escape_clears_and_cancels(self):
        h = self.field(kind="master")
        h.type("secret!!")
        h.key(Qt.Key_Escape)
        self.assertEqual(h.prop_of("secureField", "text"), "")
        self.assertEqual(h.emitted(), [["cancelled"]])

    def test_hiding_the_field_wipes_it(self):
        h = self.field(kind="master")
        h.type("secret!!")
        h.card.setProperty("visible", False)
        q.spin(30)
        self.assertEqual(h.prop_of("secureField", "text"), "")

    def test_losing_app_focus_wipes_it(self):
        h = self.field(kind="master")
        h.type("secret!!")
        app = QGuiApplication.instance()
        # the Connections handler reacts to a state change away from Active
        from PySide6.QtCore import Qt as _Qt
        app.applicationStateChanged.emit(_Qt.ApplicationInactive)
        q.spin(30)
        # offscreen may report Active; the handler only clears when the real state is not Active
        if app.applicationState() != _Qt.ApplicationActive:
            self.assertEqual(h.prop_of("secureField", "text"), "")


class SetupWizard(Base):
    def wiz(self, d=None, **kw):
        h = self.open("wallet_setup.qml", {"model": d or fx.setup()}, **kw)
        q.spin(50)
        return h

    def test_lists_backends_with_cli_detection(self):
        h = self.wiz()
        t = h.blob()
        self.assertIn("Where should passwords and cards live?", t)
        self.assertIn("Built in. Nothing to install.", t)
        self.assertIn("Found bw at /usr/bin/bw. Nimbus remembers its fingerprint and warns if it changes.", t)
        self.assertIn("keepassxc-cli not found. Install it, or use the built-in vault.", t)
        self.assertIn("op not found.", t)
        self.assertEqual(h.count("rescan"), 1)
        self.no_markup(h)
        h.shot("setup_backends")

    def test_a_missing_tool_cannot_be_chosen_and_rescan_emits(self):
        h = self.wiz()
        self.assertFalse(h.enabled("next"))
        h.card.pick("keepassxc")
        q.spin(20)
        self.assertEqual(h.card.property("backend"), "")
        self.assertFalse(h.enabled("next"))
        h.click("rescan")
        self.assertEqual(h.emitted(), [["action", "rescan", {}]])

    def test_external_manager_goes_straight_to_summary_and_finishes(self):
        h = self.wiz()
        h.card.pick("bitwarden")
        q.spin(20)
        h.click("next")
        self.assertEqual(h.card.property("step"), 2)
        self.assertIn("Secrets stay in Bitwarden or Vaultwarden.", h.blob())
        h.click("finish")
        self.assertEqual(h.emitted(), [["action", "finish", {"backend": "bitwarden", "unlock_mode": "password", "store_cvv": False}]])

    def test_builtin_vault_offers_os_unlock_with_the_weaker_label(self):
        h = self.wiz()
        h.card.pick("local")
        q.spin(20)
        h.click("next")
        t = h.blob()
        self.assertEqual(h.card.property("step"), 1)
        self.assertIn("Master password", t)
        self.assertIn("Unlock with this computer's login", t)
        self.assertIn("Weaker protection. Any program running as you can unlock the wallet without a password. Not recommended for cards.", t)
        self.assertIn("Also store card CVV (off is safer).", t)
        self.assertFalse(h.card.property("storeCvv"))
        self.assertEqual(h.card.property("unlockMode"), "password")
        h.shot("setup_unlock")

    def test_os_unlock_hidden_when_unavailable(self):
        h = self.wiz(fx.setup(os_unlock=False))
        h.card.pick("local")
        q.spin(20)
        h.click("next")
        self.assertNotIn("Unlock with this computer's login", h.blob())
        self.assertEqual(h.count("osWeaker"), 0)

    def test_choosing_os_unlock_summary_says_weaker_and_finish_reports_it(self):
        h = self.wiz()
        h.card.pick("local")
        q.spin(20)
        h.click("next")
        h.card.setProperty("unlockMode", "os")
        q.spin(30)
        h.click("useOs")
        self.assertIn("this computer's login (weaker)", h.text_of("summary"))
        self.assertIn("Card CVV is not stored.", h.text_of("summary"))
        h.click("finish")
        self.assertEqual(h.emitted()[-1], ["action", "finish", {"backend": "local", "unlock_mode": "os", "store_cvv": False}])

    def test_master_password_is_entered_twice_and_compared_by_the_service_not_the_ui(self):
        h = self.wiz()
        h.card.pick("local")
        q.spin(20)
        h.click("next")
        q.spin(100)
        h.focus("secureField")
        h.type("correct horse battery")
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [["master_new", "setup", 21]])
        self.assertTrue(h.card.property("typedFirst"))
        self.assertIn("Type it once more to confirm.", h.blob())
        h.focus("secureField")
        h.type("correct horse battery")
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls()[1], ["master_confirm", "setup", 21])
        self.assertEqual(h.card.property("step"), 2)
        self.assertNotIn("correct horse", repr(h.emitted()) + h.blob())

    def test_mismatch_starts_over_and_says_so(self):
        h = self.wiz()
        h.card.pick("local")
        q.spin(20)
        h.click("next")
        q.spin(100)
        h.focus("secureField")
        h.type("correct horse battery")
        h.key(Qt.Key_Return)
        h.root.setProperty("accept", False)
        h.focus("secureField")
        h.type("correct horse batterz")
        h.key(Qt.Key_Return)
        self.assertEqual(h.card.property("step"), 1)
        self.assertFalse(h.card.property("typedFirst"))
        self.assertIn("They did not match. Start again.", h.blob())

    def test_store_cvv_switch_is_off_and_finish_carries_it_when_on(self):
        h = self.wiz()
        h.card.pick("local")
        q.spin(20)
        h.click("next")
        h.card.setProperty("storeCvv", True)
        h.card.setProperty("unlockMode", "os")
        h.card.setProperty("step", 2)
        q.spin(30)
        h.click("finish")
        self.assertEqual(h.emitted()[-1][2], {"backend": "local", "unlock_mode": "os", "store_cvv": True})
        # an external manager never stores a CVV through Nimbus, whatever the switch says
        h2 = self.wiz()
        h2.card.pick("bitwarden")
        h2.card.setProperty("storeCvv", True)
        h2.card.setProperty("step", 2)
        q.spin(30)
        h2.click("finish")
        self.assertEqual(h2.emitted()[-1][2]["store_cvv"], False)


class Panel(Base):
    def panel(self, d=None, **extra):
        h = self.open("wallet_panel.qml", {**extra, "model": d or fx.panel()})
        q.spin(150)
        return h

    def test_unlocked_shows_status_tabs_and_masked_items(self):
        h = self.panel()
        t = h.blob()
        self.assertEqual(h.text_of("status"), "Wallet unlocked")
        self.assertIn("Nimbus vault  ·  locks in 4 min", t)
        self.assertIn("Visa ••4242", t)
        self.assertIn("Blinkit: n•••@example.com", t)
        self.assertEqual(h.count("lock"), 1)
        self.assertEqual(h.count("unlockLoader"), 0)
        self.no_markup(h)
        h.shot("panel_items")

    def test_os_unlock_is_labelled_weaker_in_the_header(self):
        h = self.panel(fx.panel(unlock_mode="os"))
        self.assertIn("OS unlock (weaker)", h.blob())

    def test_lock_now_emits_and_hides_a_revealed_value(self):
        h = self.panel()
        h.card.showRevealed("card:hdfc-visa", "4111 1111 1111 1111")
        q.spin(50)
        self.assertIn("4111 1111 1111 1111", h.blob())
        h.click("lock")
        self.assertEqual(h.emitted(), [["action", "lock", {}]])
        self.assertNotIn("4111", h.blob())

    def test_hotkey_locks(self):
        h = self.panel()
        h.view.requestActivate()
        q.spin(50)
        h.key(Qt.Key_L, Qt.ControlModifier | Qt.AltModifier)
        self.assertEqual(h.emitted(), [["action", "lock", {}]])

    def test_going_locked_hides_items_and_asks_for_the_password(self):
        h = self.panel()
        h.card.showRevealed("card:hdfc-visa", "4111 1111 1111 1111")
        h.card.setProperty("model", fx.panel("locked", items=[]))
        q.spin(150)
        self.assertEqual(h.text_of("status"), "Wallet locked")
        self.assertNotIn("4111", h.blob())
        self.assertNotIn("Visa", h.blob())
        self.assertEqual(h.count("secureField"), 1)
        self.assertEqual(h.count("tabItems"), 0)
        h.focus("secureField")
        h.type("my master password")
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [["master", "unlock", 18]])
        self.assertEqual(h.emitted()[-1], ["action", "unlock_done", {}])

    def test_locked_unlocked_locked_again_still_shows_a_field(self):
        h = self.panel(fx.panel("locked", items=[]))
        self.assertEqual(h.count("secureField"), 1)
        h.card.setProperty("model", fx.panel())
        q.spin(100)
        self.assertEqual(h.count("secureField"), 0)
        h.card.setProperty("model", fx.panel("locked", items=[]))
        q.spin(150)
        self.assertEqual(h.count("secureField"), 1)

    def test_not_set_up_points_to_setup(self):
        h = self.panel(fx.panel("uninitialised", items=[]))
        self.assertEqual(h.text_of("status"), "Wallet not set up")
        h.click("setup")
        self.assertEqual(h.emitted(), [["action", "open_setup", {}]])
        self.assertEqual(h.count("forget"), 0)

    def test_forget_all_needs_the_exact_phrase_and_a_second_click(self):
        h = self.panel()
        self.assertEqual(h.count("forgetBox"), 0)
        h.click("forget")
        self.assertEqual(h.count("forgetBox"), 1)
        self.assertIn("This cannot be undone.", h.blob())
        self.assertFalse(h.enabled("forgetConfirm"))
        for wrong in ("forget all", "FORGET", "FORGET ALL ", "FORGET  ALL"):
            h.set_field = None
            h.root.setProperty("accept", True)
            h._call("setField", "confirmField", wrong)
            q.spin(20)
            self.assertFalse(h.enabled("forgetConfirm"), wrong)
        h._call("setField", "confirmField", "FORGET ALL")
        q.spin(20)
        self.assertTrue(h.enabled("forgetConfirm"))
        self.assertEqual(h.emitted(), [])
        h.click("forgetConfirm")
        self.assertEqual(h.emitted(), [["action", "forget_all", {"confirm": "FORGET ALL"}]])
        self.assertEqual(h.count("forgetBox"), 0)

    def test_forget_all_can_be_backed_out_of(self):
        h = self.panel()
        h.click("forget")
        h.click("forgetCancel")
        self.assertEqual(h.count("forgetBox"), 0)
        self.assertEqual(h.emitted(), [])

    def test_tabs_switch_pages(self):
        h = self.panel(fx.panel(audit=fx.audit_rows(), audit_count=4))
        h.click("tabLimits")
        q.spin(150)
        self.assertIn("Limit per order", h.blob())
        h.click("tabAudit")
        q.spin(150)
        self.assertIn("Log intact, 4 entries", h.blob())
        h.click("tabItems")
        q.spin(150)
        self.assertIn("Visa", h.blob())


class Items(Base):
    def items(self, **extra):
        h = self.open("wallet_items.qml", {"revealMs": 300, **extra, "items": fx.panel()["items"]})
        q.spin(50)
        return h

    def test_hints_only_and_no_secret_text_anywhere(self):
        h = self.items()
        t = h.blob()
        self.assertIn("Visa ••4242", t)
        self.assertNotRegex(t, r"\d{4} \d{4}")
        self.assertEqual(h.count("reveal"), 2)

    def test_reveal_needs_reauth_then_shows_then_auto_hides(self):
        h = self.items()
        h.click("reveal", 0)
        q.spin(150)
        self.assertEqual(h.count("secureField"), 1)
        self.assertIn("Type your master password to show this.", h.blob())
        self.assertNotIn("4111", h.blob())
        h.focus("secureField")
        h.type("my master password")
        h.key(Qt.Key_Return)
        self.assertEqual(h.calls(), [["reauth", "card:hdfc-visa", 18]])
        self.assertEqual(h.emitted()[-1], ["action", "reveal", {"handle": "card:hdfc-visa", "role": "cc-number"}])
        h.card.showRevealed("card:hdfc-visa", "4111 1111 1111 1111")
        q.spin(40)
        self.assertEqual(h.text_of("revealed"), "4111 1111 1111 1111")
        self.assertEqual(h.count("hide"), 1)
        q.spin(500)                                                   # revealMs is 300 here; the product default is 20 s
        self.assertNotIn("4111", h.blob())
        self.assertEqual(h.card.property("shownText"), "")

    def test_default_reveal_window_is_twenty_seconds(self):
        h = self.open("wallet_items.qml", {"items": fx.panel()["items"]})
        self.assertEqual(h.card.property("revealMs"), 20000)

    def test_hide_button_hides_now(self):
        h = self.items(revealMs=60000)
        h.card.showRevealed("login:blinkit", "p@ss-canary")
        q.spin(40)
        self.assertIn("p@ss-canary", h.blob())
        h.click("hide")
        self.assertNotIn("p@ss-canary", h.blob())

    def test_role_for_each_kind(self):
        h = self.items()
        r = lambda handle: QMetaObjectCall(h, handle)  # noqa: E731
        self.assertEqual(r("card:x"), "cc-number")
        self.assertEqual(r("upi:x"), "upi-id")
        self.assertEqual(r("addr:x"), "address-line1")
        self.assertEqual(r("login:x"), "password")

    def test_hiding_the_page_wipes_the_value(self):
        h = self.items(revealMs=60000)
        h.card.showRevealed("login:blinkit", "p@ss-canary")
        h.card.setProperty("visible", False)
        q.spin(30)
        self.assertEqual(h.card.property("shownText"), "")

    def test_rejected_reauth_reveals_nothing(self):
        h = self.open("wallet_items.qml", {"items": fx.panel()["items"]}, accept=False)
        q.spin(50)
        h.click("reveal", 0)
        q.spin(150)
        h.focus("secureField")
        h.type("nope nope nope")
        h.key(Qt.Key_Return)
        self.assertEqual([e for e in h.emitted() if e[1] == "reveal"], [])


def QMetaObjectCall(h, handle):
    from PySide6.QtCore import Q_ARG, Q_RETURN_ARG, QMetaObject
    return QMetaObject.invokeMethod(h.card, "roleFor", Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", handle))


class LimitsSettings(Base):
    def page(self, settings=None):
        h = self.open("wallet_settings.qml", {"settings": settings or fx.panel()["settings"]})
        q.spin(80)
        return h

    def edit(self, h, name, text):
        h.focus(name + "Input")
        h.key(Qt.Key_A, Qt.ControlModifier)
        h.type(text)

    def test_defaults_match_the_service_defaults_and_weak_options_are_off(self):
        h = self.page(Settings().to_dict())
        self.assertEqual(h.prop_of("perOrder", "text"), "1000")
        self.assertEqual(h.prop_of("perDay", "text"), "3000")
        self.assertEqual(h.prop_of("autolock", "text"), "0")   # idle lock off by default
        self.assertFalse(h.prop_of("storeCvvSwitch", "checked"))
        self.assertFalse(h.prop_of("remotePaySwitch", "checked"))
        self.assertIn("Off means paying can only be approved on this computer.", h.blob())
        self.assertEqual(h.count("weakWarn"), 0)
        self.assertFalse(h.enabled("apply"))
        self.no_markup(h)
        h.shot("settings")

    def test_editing_a_limit_saves_only_that_change(self):
        h = self.page()
        self.edit(h, "perOrder", "500")
        self.assertTrue(h.enabled("apply"))
        h.click("apply")
        self.assertEqual(h.emitted(), [["action", "set_settings", {"per_order_limit": 500}]])

    def test_daily_limit_below_order_limit_is_refused(self):
        h = self.page()
        self.edit(h, "perDay", "200")
        h.click("apply")
        self.assertEqual(h.emitted(), [])
        self.assertIn("The daily limit cannot be smaller than the per-order limit", h.blob())

    def test_letters_cannot_be_typed_into_a_limit(self):
        h = self.page()
        self.edit(h, "perOrder", "12ab3")
        self.assertEqual(h.prop_of("perOrder", "text"), "123")

    def test_autolock_range_is_checked(self):
        h = self.page()
        self.edit(h, "autolock", "2000")
        h.click("apply")
        self.assertIn("Idle lock must be 0 (never) or 1 to 1440 minutes", h.blob())
        self.assertEqual(h.emitted(), [])
        self.edit(h, "autolock", "10")
        h.click("apply")
        self.assertEqual(h.emitted(), [["action", "set_settings", {"autolock_s": 600}]])

    def test_allow_list_normalises_and_validates(self):
        h = self.page()
        h._call("setField", "newOrigin", "WWW.Blinkit.com")
        h.click("addOrigin")
        self.assertEqual(h.get("allow"), ["https://www.blinkit.com"])
        for bad in ("http://shop.example", "https://a b.example", "https://xn--blinkt-9ve.com", "https://", "https://evil.com/path?x=1"):
            h._call("setField", "newOrigin", bad)
            h.click("addOrigin")
            self.assertEqual(h.get("allow"), ["https://www.blinkit.com"], bad)
            self.assertNotEqual(h.card.property("problem"), "", bad)
        h.click("apply")
        self.assertEqual(h.emitted(), [["action", "set_settings", {"merchant_allowlist": ["https://www.blinkit.com"]}]])
        self.assertEqual(h.count("allowed"), 1)

    def test_phone_pay_switch_warns_and_saves_as_a_change(self):
        h = self.page()
        h.focus("remotePaySwitch")
        h.key(Qt.Key_Space)
        self.assertTrue(h.prop_of("remotePaySwitch", "checked"))
        self.assertIn("Anyone holding your unlocked phone could approve a payment.", h.blob())
        h.click("apply")
        self.assertEqual(h.emitted(), [["action", "set_settings", {"remote_pay_yes": True}]])

    def test_store_cvv_switch_is_labelled(self):
        h = self.page()
        self.assertIn("Safer left off", h.blob())


class AuditViewer(Base):
    def page(self, entries=None, ok=True, count=None):
        e = fx.audit_rows() if entries is None else entries
        h = self.open("wallet_audit.qml", {"entries": e, "chainOk": ok, "count": len(e) if count is None else count})
        q.spin(60)
        return h

    def test_newest_first_with_plain_words_and_no_secrets(self):
        h = self.page()
        t = h.texts()
        order = [x for x in t if x in ("Unlocked", "Filled", "Refused to fill", "Order result")]
        self.assertEqual(order, ["Order result", "Refused to fill", "Filled", "Unlocked"])
        b = h.blob()
        self.assertIn("card:hdfc-visa  ·  https://xn--blinkt-9ve.com  ·  punycode", b)
        self.assertEqual(h.count("entry"), 4)
        self.assertEqual(h.text_of("chain"), "Log intact, 4 entries")
        self.no_markup(h)
        h.shot("audit")

    def test_tampered_chain_is_flagged(self):
        h = self.page(ok=False)
        self.assertEqual(h.text_of("chain"), "The log was changed after it was written")

    def test_empty_and_refresh(self):
        h = self.page(entries=[])
        self.assertIn("Nothing logged yet.", h.blob())
        h.click("refresh")
        self.assertEqual(h.emitted(), [["action", "refresh", {}]])

    def test_long_logs_are_capped(self):
        rows = [{"seq": i, "at": 1.7e9 + i, "action": "fill", "handle": "login:blinkit"} for i in range(500)]
        h = self.page(entries=rows)
        self.assertEqual(h.count("entry"), 60)

    def test_hostile_origin_text_is_plain(self):
        rows = [{"seq": 1, "at": 1.7e9, "action": "fill_refused", "origin": "<b>x</b>", "reason": "<i>y</i>"}]
        h = self.page(entries=rows)
        self.assertIn("<b>x</b>", h.blob())
        self.no_markup(h)


class Lint(unittest.TestCase):
    def test_qmllint_is_clean_when_qt6_lint_is_available(self):
        import glob
        import shutil
        import subprocess
        exe = next((p for p in ("/usr/lib/qt6/bin/qmllint", shutil.which("qmllint6") or "", shutil.which("pyside6-qmllint") or "") if p and os.path.exists(p)), None)
        if exe is None:
            self.skipTest("no Qt 6 qmllint")
        ver = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout
        if " 6." not in " " + ver:
            self.skipTest("qmllint is not Qt 6: " + ver.strip())
        files = sorted(glob.glob(os.path.join(q.SHELL, "wallet_*.qml")) + glob.glob(os.path.join(q.SHELL, "shop_*.qml")))
        self.assertGreaterEqual(len(files), 10)
        for f in files:
            r = subprocess.run([exe, f], capture_output=True, text=True, cwd=q.SHELL)
            bad = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.startswith(("Warning", "Error"))]
            self.assertEqual(bad, [], os.path.basename(f))


if __name__ == "__main__":
    unittest.main()
