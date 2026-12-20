"""Settings > Accounts: the daemon's `accounts` command (accounts.py) and AccountsPage + its wiring.
Nothing here touches the network, a camera, a mic, a real window or a real account: every outside call is replaced.
Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_accounts"""
from __future__ import annotations

import imaplib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="accounts_test_")
os.environ["XDG_CONFIG_HOME"] = _TMP            # before any module reads its config folder
os.environ["NIMBUS_CONFIG_DIR"] = os.path.join(_TMP, "nimbus")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import accounts  # noqa: E402
import invoices  # noqa: E402
import mailcal  # noqa: E402
import mediacreds  # noqa: E402
import messaging  # noqa: E402
import obs  # noqa: E402
import quick  # noqa: E402
import receivables  # noqa: E402
import spotify_api  # noqa: E402

from tests.test_settings_entry import HAVE_QT, Scene, pump  # noqa: E402

CFG = os.path.join(_TMP, "nimbus")
SECRET = "123456:SECRET-token-value-XYZ"
ROOT = Path(__file__).resolve().parent.parent


class Base(unittest.TestCase):
    def setUp(self):
        import shutil
        shutil.rmtree(CFG, ignore_errors=True)
        os.makedirs(CFG)
        self.events: list = []
        self.saved: dict = {}
        for mod in (invoices, receivables, quick):
            self._patch(mod, "CONFIG_DIR", CFG)
        accounts._PENDING.clear()
        accounts._BUSY.clear()
        accounts._LAST.clear()

    def _patch(self, obj, name, value):
        old = getattr(obj, name)
        setattr(obj, name, value)
        self.addCleanup(setattr, obj, name, old)

    def save(self, k, v):   # like nimbusd.save_config_value: one key of config.json
        self.saved[k] = v
        path = os.path.join(CFG, "config.json")
        try:
            cur = json.loads(Path(path).read_text())
        except (OSError, ValueError):
            cur = {}
        cur[k] = v
        Path(path).write_text(json.dumps(cur))

    def run_op(self, **o):
        o.setdefault("source", "local")
        return accounts.handle(None, o, lambda ev, d: self.events.append((ev, d)), self.save, sync=True)

    def svc(self, st, sid):
        return next(s for s in st["services"] if s["id"] == sid)

    def no_secret(self, *secrets):
        blob = json.dumps(self.events, default=str)
        for s in secrets:
            self.assertNotIn(s, blob)


class State(Base):
    def test_every_service_listed_and_none_connected(self):
        st = self.run_op(op="state")
        ids = [s["id"] for s in st["services"]]
        self.assertEqual(ids, ["telegram", "discord", "slack", "whatsapp", "mail", "outlook", "obs", "spotify"])
        self.assertFalse(any(s["connected"] for s in st["services"]))
        self.assertEqual(self.events[-1][0], "accounts_state")
        self.assertFalse(st["business"]["saved"])

    def test_unknown_service_and_non_local_source_refused(self):
        self.assertEqual(self.run_op(op="connect", service="nope")["error"], "Unknown service.")
        st = self.run_op(op="connect", service="telegram", fields={"token": SECRET}, source="phone")
        self.assertIn("this computer", st["error"])
        self.assertFalse(self.svc(st, "telegram")["connected"])
        self.assertEqual(messaging.load_config(), {})


class Messaging(Base):
    def http(self, results):
        def fake(url, headers=None, data=None, form=False, timeout=12):
            r = results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        self._patch(messaging, "http", fake)

    def test_telegram_connect_saves_token_privately_and_never_echoes_it(self):
        self.http([{"ok": True, "result": {"username": "mybot"}}])
        st = self.run_op(op="connect", service="telegram", fields={"token": SECRET})
        self.assertEqual(st["error"], "")
        self.assertTrue(self.svc(st, "telegram")["connected"])
        self.assertEqual(messaging.token("telegram"), SECRET)
        self.assertEqual(st["result"]["message"], "Connected as @mybot")
        self.assertEqual(os.stat(os.path.join(CFG, "messaging.json")).st_mode & 0o077, 0)
        self.no_secret(SECRET)

    def test_rejected_token_is_not_saved(self):
        self.http([messaging.MessagingError("401 from api.telegram.org")])
        st = self.run_op(op="connect", service="telegram", fields={"token": SECRET})
        self.assertFalse(st["result"]["ok"])
        self.assertEqual(messaging.token("telegram"), "")

    def test_no_network_saves_with_a_note_and_scrubs_the_secret(self):
        self.http([messaging.MessagingError(f"couldn't reach api.telegram.org/bot{SECRET}: down")])
        st = self.run_op(op="connect", service="telegram", fields={"token": SECRET})
        self.assertTrue(st["result"]["ok"])
        self.assertTrue(st["result"]["message"].startswith("Saved."))
        self.assertEqual(messaging.token("telegram"), SECRET)
        self.no_secret(SECRET)

    def test_slack_and_discord_verify_calls(self):
        self.http([{"ok": True, "team": "Acme"}, {"username": "bot"}])
        self.assertEqual(self.run_op(op="connect", service="slack", fields={"token": "xoxb-1234567890"})["result"]["message"], "Connected to Acme")
        self.assertEqual(self.run_op(op="connect", service="discord", fields={"token": "abcdefghijklmnop"})["result"]["message"], "Connected as bot")

    def test_short_or_spaced_token_refused(self):
        st = self.run_op(op="connect", service="telegram", fields={"token": "a b"})
        self.assertIn("whole token", st["error"])

    def test_test_op_checks_the_saved_token(self):
        self.http([{"ok": True, "result": {"username": "mybot"}}, {"ok": True, "result": {"username": "mybot"}}])
        self.run_op(op="connect", service="telegram", fields={"token": SECRET})
        st = self.run_op(op="test", service="telegram")
        self.assertTrue(st["result"]["ok"] and st["result"]["op"] == "test")

    def test_disconnect_needs_confirmation_then_forgets(self):
        self.http([{"ok": True, "result": {"username": "mybot"}}])
        self.run_op(op="connect", service="telegram", fields={"token": SECRET})
        st = self.run_op(op="disconnect", service="telegram")
        self.assertIn("Confirm", st["error"])
        self.assertTrue(self.svc(st, "telegram")["connected"])
        st = self.run_op(op="disconnect", service="telegram", confirmed=True)
        self.assertFalse(self.svc(st, "telegram")["connected"])
        self.assertEqual(messaging.token("telegram"), "")

    def test_disconnect_keeps_a_token_file_the_user_owns(self):
        f = os.path.join(CFG, "tg.txt")
        Path(f).write_text(SECRET)
        messaging.save_config({"telegram": {"token_file": f}})
        self.assertTrue(self.svc(self.run_op(op="state"), "telegram")["connected"])
        self.run_op(op="disconnect", service="telegram", confirmed=True)
        self.assertTrue(os.path.exists(f))
        self.assertFalse(self.svc(self.run_op(op="state"), "telegram")["connected"])

    def test_whatsapp_status_follows_the_extension(self):
        self._patch(messaging, "BRIDGE", type("B", (), {"up": True})())
        self.assertTrue(self.svc(self.run_op(op="state"), "whatsapp")["connected"])
        self.assertTrue(self.run_op(op="test", service="whatsapp")["result"]["ok"])
        self._patch(messaging, "BRIDGE", None)
        self.assertFalse(self.run_op(op="test", service="whatsapp")["result"]["ok"])


class FakeBox:
    fail = False

    def __init__(self, host):
        self.host = host

    def login(self, u, p):
        if FakeBox.fail:
            raise imaplib.IMAP4.error("bad")

    def logout(self):
        pass


class Mail(Base):
    def setUp(self):
        super().setUp()
        FakeBox.fail = False
        self._patch(mailcal, "imap_connect", FakeBox)

    def test_connect_imap_saves_password_file_and_the_mail_key(self):
        st = self.run_op(op="connect", service="mail", fields={"user": "me@gmail.com", "password": "app-pass-1234"})
        self.assertEqual(st["error"], "")
        row = self.svc(st, "mail")
        self.assertTrue(row["connected"])
        self.assertEqual(row["accounts"][0]["label"], "me@gmail.com")
        self.assertEqual(mailcal.read_secret("me@gmail.com"), "app-pass-1234")
        self.assertEqual(self.saved["mail"]["user"], "me@gmail.com")
        self.assertEqual(self.saved["mail"]["password_file"], mailcal._secret_path("me@gmail.com"))
        self.no_secret("app-pass-1234")

    def test_wrong_password_is_not_saved(self):
        FakeBox.fail = True
        st = self.run_op(op="connect", service="mail", fields={"user": "me@gmail.com", "password": "nope-nope"})
        self.assertFalse(st["result"]["ok"])
        self.assertEqual(mailcal.accounts(), {})

    def test_unknown_server_asks_for_one(self):
        st = self.run_op(op="connect", service="mail", fields={"user": "me@corp.example", "password": "app-pass-1234"})
        self.assertIn("Mail server", st["error"])

    def test_test_and_disconnect_one_account(self):
        self.run_op(op="connect", service="mail", fields={"user": "me@gmail.com", "password": "app-pass-1234"})
        self.assertTrue(self.run_op(op="test", service="mail", account="me@gmail.com")["result"]["ok"])
        st = self.run_op(op="disconnect", service="mail", account="me@gmail.com", confirmed=True)
        self.assertFalse(self.svc(st, "mail")["connected"])
        self.assertEqual(mailcal.read_secret("me@gmail.com"), "")
        self.assertEqual(self.saved["mail"], {})

    def test_outlook_device_flow_shows_code_and_can_be_cancelled(self):
        flow = {"user_code": "ABCD-1234", "verification_uri": "https://microsoft.com/devicelogin", "device_code": "DEVSECRET",
                "interval": 1, "expires_in": 60, "client_id": "cid"}
        self._patch(mailcal, "start_device_flow", lambda client_id="": flow)
        started, ended = threading.Event(), threading.Event()
        errs = []

        def fake_finish(fl, name="outlook", sleep=time.sleep):
            started.set()
            try:
                while True:
                    sleep(0.2)
            except RuntimeError as e:
                errs.append(str(e))
                raise
            finally:
                ended.set()
        self._patch(mailcal, "finish_device_flow", fake_finish)
        st = accounts.handle(None, {"op": "connect", "service": "outlook", "fields": {"client_id": "my-app-id-123"}, "source": "local"},
                             lambda ev, d: self.events.append((ev, d)), self.save)
        self.assertTrue(started.wait(2))
        row = self.svc(st, "outlook")
        self.assertEqual(row["pending"]["code"], "ABCD-1234")
        self.assertNotIn("DEVSECRET", json.dumps(st))
        self.assertEqual(mailcal.load_conf()["graph_client_id"], "my-app-id-123")
        st = self.run_op(op="cancel", service="outlook")
        self.assertIsNone(self.svc(st, "outlook")["pending"])
        self.assertTrue(ended.wait(3))
        self.assertEqual(errs, ["Sign-in cancelled"])

    def test_outlook_without_app_id_says_what_is_needed(self):
        st = self.run_op(op="connect", service="outlook", fields={})
        self.assertIn("app registration", st["result"]["message"])


class FakeObs:
    up = False
    version = ""
    scene = ""
    wanted = False
    cfg = None
    fail = None

    def __init__(self):
        self.disconnects = 0

    def conf(self):
        return {}

    def password(self):
        p = os.path.join(quick.CONFIG_DIR, "obs-password")
        return Path(p).read_text().strip() if os.path.exists(p) else ""

    def connect(self):
        if self.fail:
            raise self.fail
        self.up, self.version, self.scene = True, "5.5", "Main"

    def disconnect(self):
        self.up = False
        self.disconnects += 1


class Obs(Base):
    def setUp(self):
        super().setUp()
        self.fake = FakeObs()
        self._patch(obs, "client", lambda: self.fake)

    def test_connect_writes_password_privately_and_config(self):
        st = self.run_op(op="connect", service="obs", fields={"host": "127.0.0.1", "port": "4455", "password": "obs-pass-9"})
        self.assertTrue(st["result"]["ok"])
        pw = os.path.join(CFG, "obs-password")
        self.assertEqual(Path(pw).read_text(), "obs-pass-9")
        self.assertEqual(os.stat(pw).st_mode & 0o077, 0)
        self.assertEqual(self.saved["obs"], {"host": "127.0.0.1", "port": 4455})
        self.assertTrue(self.svc(st, "obs")["connected"])
        self.no_secret("obs-pass-9")

    def test_obs_closed_still_saves_and_says_so(self):
        self.fake.fail = obs.ObsDown("OBS isn't reachable.")
        st = self.run_op(op="connect", service="obs", fields={"port": "4455"})
        self.assertFalse(st["result"]["ok"])
        self.assertTrue(st["result"]["message"].startswith("Saved."))
        self.assertEqual(self.saved["obs"]["port"], 4455)

    def test_bad_port_refused(self):
        self.assertIn("port", self.run_op(op="connect", service="obs", fields={"port": "99999"})["error"])
        self.assertNotIn("obs", self.saved)

    def test_disconnect_removes_password_file(self):
        self.run_op(op="connect", service="obs", fields={"password": "obs-pass-9"})
        self.run_op(op="disconnect", service="obs", confirmed=True)
        self.assertFalse(os.path.exists(os.path.join(CFG, "obs-password")))
        self.assertFalse(self.fake.wanted)


class Spotify(Base):
    def test_browser_sign_in_runs_the_existing_login_and_disconnect_keeps_client_id(self):
        calls = []

        def fake_login(open_browser=None, timeout=180):
            calls.append(open_browser)
            mediacreds.save("spotify", {"access_token": "AT", "refresh_token": "RT", "expires_at": time.time() + 3000})
            return "ok"
        self._patch(spotify_api, "login", fake_login)
        self._patch(accounts, "OPEN", lambda url: None)
        st = self.run_op(op="connect", service="spotify", fields={"client_id": "abcdef1234567890"})
        self.assertEqual(calls, [accounts.OPEN])
        self.assertTrue(self.svc(st, "spotify")["connected"])
        self.no_secret("AT", "RT")
        st = self.run_op(op="disconnect", service="spotify", confirmed=True)
        self.assertFalse(self.svc(st, "spotify")["connected"])
        self.assertEqual(mediacreds.get("spotify")["client_id"], "abcdef1234567890")

    def test_needs_a_client_id_first(self):
        st = self.run_op(op="connect", service="spotify", fields={})
        self.assertIn("client id", st["result"]["message"])


class Business(Base):
    def test_save_writes_invoice_json_and_the_two_config_keys(self):
        g = "27ABCDE1234F1Z0"
        st = self.run_op(op="business_save", fields={"name": " Acme Studio ", "gstin": g.lower(), "upi_id": "acme@okbank",
                                                     "phone": "98765 43210", "bank": "HDFC\n1234", "due_days": "30"})
        self.assertEqual(st["error"], "")
        d = json.loads(Path(invoices.seller_path()).read_text())
        self.assertEqual((d["name"], d["gstin"], d["due_days"], d["upi_id"]), ("Acme Studio", g, 30, "acme@okbank"))
        self.assertEqual(os.stat(invoices.seller_path()).st_mode & 0o077, 0)
        self.assertEqual(self.saved, {"business_name": "Acme Studio", "upi_id": "acme@okbank"})
        self.assertEqual(invoices.load_seller()["name"], "Acme Studio")
        b = st["business"]
        self.assertTrue(b["saved"])
        self.assertEqual((b["name"], b["gstin"], b["bank"]), ("Acme Studio", g, "HDFC\n1234"))

    def test_bad_values_refused_and_nothing_written(self):
        for f, why in (({"name": ""}, "name"), ({"name": "A", "gstin": "27ABCDE1234F1Z9"}, "GSTIN"),
                       ({"name": "A", "upi_id": "nobank"}, "UPI"), ({"name": "A", "due_days": "0"}, "days"),
                       ({"name": "A", "due_days": "x"}, "number")):
            st = self.run_op(op="business_save", fields=f)
            self.assertIn(why, st["error"])
        self.assertFalse(os.path.exists(invoices.seller_path()))
        self.assertEqual(self.saved, {})

    def test_keeps_unknown_keys_of_an_existing_file(self):
        Path(invoices.seller_path()).write_text(json.dumps({"name": "Old", "output_dir": "/x", "terms": "T"}))
        self.run_op(op="business_save", fields={"name": "New"})
        d = json.loads(Path(invoices.seller_path()).read_text())
        self.assertEqual((d["name"], d["output_dir"], d["terms"]), ("New", "/x", "T"))

    def test_state_falls_back_to_the_receivables_config(self):
        Path(CFG, "config.json").write_text(json.dumps({"business_name": "Cfg Co", "upi_id": "cfg@bank"}))
        b = self.run_op(op="state")["business"]
        self.assertEqual((b["name"], b["upi_id"]), ("Cfg Co", "cfg@bank"))


class Daemon(unittest.TestCase):
    def test_nimbusd_routes_the_command(self):
        src = (ROOT / "nimbusd.py").read_text()
        self.assertIn('elif cmd == "accounts":', src)
        self.assertIn("accounts.handle", src)

    def test_router_keeps_the_event_for_both_hosts(self):
        self.assertIn('"accounts_state"', (ROOT / "shell/ui/OnboardingWizard/Router.qml").read_text())

    def test_settings_body_lists_the_page(self):
        body = (ROOT / "shell/SettingsAppBody.qml").read_text()
        self.assertIn('{id: "accounts"', body)
        self.assertIn("WAccounts.attach", body)
        self.assertTrue((ROOT / "shell/ui/AccountsPage.qml").exists())
        self.assertIn("AccountsPage 1.0", (ROOT / "shell/ui/qmldir").read_text())


QML = """
import QtQuick
import "%(shell)s/ui"
import "%(shell)s/settings_wiring2/accounts.js" as WA
Item {
    width: 800; height: 900
    QtObject {
        id: ui
        objectName: "ui"
        property var obLive: ({})
        property string sent: "[]"
        function toClient(o) { sent = JSON.stringify(JSON.parse(sent).concat([o])) }
    }
    AccountsPage { id: page; objectName: "page"; anchors.fill: parent }
    Component.onCompleted: WA.attach(ui, page, Qt)
}
"""


def fields_of(name, vals):
    return {"id": name, "label": name, "secret": name in ("token", "password"), "optional": False, "placeholder": "", "help": ""}


def svc(sid, label, group, fields=(), **kw):
    d = {"id": sid, "label": label, "group": group, "icon": "extension", "intro": "Intro " + sid, "fields": list(fields),
         "connected": False, "configured": False, "detail": "", "accounts": [], "pending": None, "busy": False, "error": ""}
    d.update(kw)
    return d


STATE = {
    "services": [
        svc("telegram", "Telegram", "messaging", [fields_of("token", None)]),
        svc("slack", "Slack", "messaging", [fields_of("token", None)], connected=True, configured=True, detail="Token saved"),
        svc("mail", "Mail and calendar", "mail", [fields_of("user", None), fields_of("password", None)], connected=True, configured=True,
            accounts=[{"id": "me@gmail.com", "label": "me@gmail.com", "detail": "mail"}]),
        svc("spotify", "Spotify", "media", [], pending={"message": "Finish in your browser."}),
    ],
    "business": {"name": "Acme", "gstin": "", "address": "", "phone": "", "upi_id": "acme@bank", "bank": "", "due_days": 15, "saved": True},
    "result": None, "error": "",
}


def sent(s):
    return json.loads(s.find("ui").property("sent"))


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class Page(unittest.TestCase):
    def scene(self):
        s = Scene(QML)
        s.find("ui").setProperty("obLive", {"accounts_state": STATE})
        pump(0.1)
        return s

    def click(self, s, name):
        from PySide6.QtCore import QMetaObject
        item = s.find(name)
        self.assertIsNotNone(item, name)
        QMetaObject.invokeMethod(item, "click")
        pump(0.05)

    def test_asks_for_state_on_attach_and_shows_one_card_per_service(self):
        s = Scene(QML)
        self.assertIn({"cmd": "accounts", "op": "state"}, sent(s))
        self.assertTrue(s.find("page").property("loading"))
        s.find("ui").setProperty("obLive", {"accounts_state": STATE})
        pump(0.1)
        self.assertFalse(s.find("page").property("loading"))
        shown = s.shown_texts()
        for t in ("Telegram", "Slack", "Mail and calendar", "Spotify", "Invoice business details", "Messaging", "Streaming and music"):
            self.assertIn(t, shown)

    def test_connect_sends_fields_once_then_clears_them(self):
        s = self.scene()
        s.find("page").setProperty("openId", "telegram")
        pump(0.1)
        field = s.find("acct_telegram_token")
        btn = s.find("acct_connect_telegram")
        self.assertFalse(btn.property("enabled"), "empty required field")
        field.setProperty("text", SECRET)
        pump(0.05)
        self.assertTrue(btn.property("enabled"))
        self.click(s, "acct_connect_telegram")
        self.assertIn({"cmd": "accounts", "service": "telegram", "op": "connect", "fields": {"token": SECRET}}, sent(s))
        self.assertEqual(field.property("text"), "")

    def test_disconnect_asks_first_then_sends_confirmed(self):
        s = self.scene()
        s.find("page").setProperty("openId", "slack")
        pump(0.1)
        self.click(s, "acct_disconnect_slack")
        self.assertFalse(any(m.get("op") == "disconnect" for m in sent(s)))
        s.find("acct_confirm_slack").action.emit()
        pump(0.05)
        self.assertIn({"cmd": "accounts", "service": "slack", "op": "disconnect", "confirmed": True, "account": ""}, sent(s))

    def test_test_button_and_result_line(self):
        s = self.scene()
        s.find("page").setProperty("openId", "slack")
        pump(0.1)
        self.click(s, "acct_test_slack")
        self.assertIn({"cmd": "accounts", "service": "slack", "op": "test"}, sent(s))
        st = dict(STATE, result={"service": "slack", "op": "test", "ok": True, "message": "Connected to Acme"})
        s.find("ui").setProperty("obLive", {"accounts_state": st})
        pump(0.1)
        self.assertIn("Connected to Acme", s.shown_texts())

    def test_mail_account_rows_test_and_pending_banner(self):
        s = self.scene()
        s.find("page").setProperty("openId", "mail")
        pump(0.1)
        self.assertIn("me@gmail.com", s.shown_texts())
        s.find("page").setProperty("openId", "spotify")
        pump(0.1)
        self.assertIn("Waiting for you", s.shown_texts())

    def test_business_save_sends_the_fields(self):
        s = self.scene()
        s.find("page").setProperty("openId", "business")
        pump(0.1)
        self.assertEqual(s.find("biz_name").property("text"), "Acme")
        self.assertEqual(s.find("biz_upi").property("text"), "acme@bank")
        s.find("biz_gstin").setProperty("text", "27ABCDE1234F1Z0")
        s.find("biz_days").setProperty("text", "30")
        self.click(s, "biz_save")
        m = [x for x in sent(s) if x.get("op") == "business_save"][0]
        self.assertEqual(m["cmd"], "accounts")
        self.assertEqual((m["fields"]["name"], m["fields"]["gstin"], m["fields"]["due_days"]), ("Acme", "27ABCDE1234F1Z0", "30"))

    def test_typing_in_business_is_not_overwritten_by_other_state(self):
        s = self.scene()
        s.find("page").setProperty("openId", "business")
        pump(0.1)
        from PySide6.QtCore import QMetaObject, Qt
        from PySide6.QtTest import QTest
        QMetaObject.invokeMethod(s.find("biz_name"), "forceActiveFocus")
        pump(0.05)
        for _ in range(2):
            QTest.keyClick(s.view, Qt.Key_Z)   # real keystrokes, so the field's textEdited fires
        pump(0.05)
        typed = s.find("biz_name").property("text")
        self.assertEqual(typed, "Acmezz")
        s.find("ui").setProperty("obLive", {"accounts_state": dict(STATE, error="")})
        pump(0.1)
        self.assertEqual(s.find("biz_name").property("text"), typed)

    def test_refused_business_save_keeps_the_typed_text_and_saved_one_takes_the_daemon_values(self):
        s = self.scene()
        s.find("page").setProperty("openId", "business")
        pump(0.1)
        from PySide6.QtCore import QMetaObject, Qt
        from PySide6.QtTest import QTest
        QMetaObject.invokeMethod(s.find("biz_name"), "forceActiveFocus")
        pump(0.05)
        for _ in range(2):
            QTest.keyClick(s.view, Qt.Key_Z)
        pump(0.05)
        self.click(s, "biz_save")
        refused = dict(STATE, result={"service": "business", "op": "business_save", "ok": False, "message": "That GSTIN is not valid.", "at": 1.0})
        s.find("ui").setProperty("obLive", {"accounts_state": refused})
        pump(0.1)
        self.assertEqual(s.find("biz_name").property("text"), "Acmezz")     # the refusal did not wipe the typing
        saved = dict(STATE, business=dict(STATE["business"], name="Acme Z"),
                     result={"service": "business", "op": "business_save", "ok": True, "message": "Business details saved.", "at": 2.0})
        s.find("ui").setProperty("obLive", {"accounts_state": saved})
        pump(0.1)
        self.assertEqual(s.find("biz_name").property("text"), "Acme Z")


if __name__ == "__main__":
    unittest.main()
