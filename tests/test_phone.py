import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import sqlite3
import stat
import tempfile
import time
import unittest
from unittest import mock

import phone_link as phone  # the KDE Connect module (the phone/ package is the remote-access gateway)
import quick
from tests.winpaths import assert_mode  # noqa: E402

KDE_LIST = "- Pixel 8: abc123 (paired and reachable)\n- Old Tab: dead99 (paired)\n"


class FakeRun:
    """Stands in for phone.run: records calls, answers by the first matching key."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, cmd, timeout=8):
        self.calls.append(cmd)
        joined = " ".join(cmd)
        for k, v in self.answers.items():
            if k in joined:
                return v
        return 0, ""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(phone, "CONFIG_DIR", self.tmp.name)
        p.start()
        self.addCleanup(p.stop)
        phone.DRAFT = None
        with mock.patch.object(phone, "_which", return_value="/bin/busctl"):  # same caps on every OS
            self.kde = phone.KdeConnect("kdeconnect-cli")
        for t, v in (("backends", lambda: [self.kde]),):
            q = mock.patch.object(phone, t, v)
            q.start()
            self.addCleanup(q.stop)

    def fake(self, answers):
        f = FakeRun(answers)
        q = mock.patch.object(phone, "run", f)
        q.start()
        self.addCleanup(q.stop)
        return f


class Words(unittest.TestCase):
    def test_commands_parse(self):
        cases = {
            "find my phone": "phone_find", "ring my phone": "phone_find", "where is my phone": "phone_find",
            "what's my phone battery": "phone_battery", "how much battery does my phone have": "phone_battery",
            "send my clipboard to my phone": "phone_clipboard", "read my texts": "phone_texts",
            "any new texts": "phone_texts", "show my phone notifications": "phone_notifs",
            "mirror my phone notifications": "phone_mirror", "stop mirroring my phone notifications": "phone_mirror",
        }
        for text, do in cases.items():
            self.assertEqual((phone.parse(text) or {}).get("do"), do, text)

    def test_draft_words(self):
        a = phone.parse("text Rahul saying I'm running late")
        self.assertEqual((a["do"], a["to"], a["text"]), ("phone_draft", "Rahul", "I'm running late"))
        a = phone.parse("send a text to +91 98765 43210 saying hi")
        self.assertEqual(a["to"], "+91 98765 43210")

    def test_send_it_needs_a_draft(self):
        phone.DRAFT = None
        self.assertIsNone(phone.parse("send it"))
        phone.DRAFT = {"to": "x", "number": "1234567", "text": "hi", "at": time.time()}
        self.assertEqual(phone.parse("send it")["do"], "phone_send")
        self.assertEqual(phone.parse("cancel the text")["do"], "phone_cancel")
        phone.DRAFT = {"to": "x", "number": "1234567", "text": "hi", "at": time.time() - 999}
        self.assertIsNone(phone.parse("send it"))
        phone.DRAFT = None

    def test_wired_into_quick(self):
        m = quick.match("find my phone")
        self.assertEqual(m[1]["do"], "phone_find")
        self.assertEqual(quick.match("what time is it")[1]["do"], "say_time")
        self.assertIsNone(quick.match("open the pod bay doors"))


class Kde(Base):
    def test_devices(self):
        self.fake({"--list-devices": (0, KDE_LIST)})
        d = self.kde.devices()
        self.assertEqual([x["id"] for x in d], ["abc123", "dead99"])
        self.assertTrue(d[0]["reachable"] and not d[1]["reachable"])
        self.assertEqual(phone.device_for(self.kde)["name"], "Pixel 8")

    def test_unreachable(self):
        self.fake({"--list-devices": (0, "- Old Tab: dead99 (paired)")})
        with self.assertRaises(phone.PhoneError):
            phone.device_for(self.kde)

    def test_ring(self):
        f = self.fake({"--list-devices": (0, KDE_LIST)})
        r = phone.run_args({"do": "phone_find"})
        self.assertIn("Pixel 8", r["say"])
        self.assertIn(["kdeconnect-cli", "--ring", "-d", "abc123"], f.calls)

    def test_battery(self):
        self.fake({"--list-devices": (0, KDE_LIST),
                   "isCharging": (0, '{"type":"b","data":true}'), "charge": (0, '{"type":"i","data":87}')})
        with mock.patch.object(phone, "_which", return_value="/usr/bin/busctl"):
            r = phone.run_args({"do": "phone_battery"})
        self.assertIn("87 percent and charging", r["say"])
        self.assertEqual(r["card"]["rows"][0]["pct"], 87)

    def test_clipboard(self):
        f = self.fake({"--list-devices": (0, KDE_LIST)})
        r = phone.run_args({"do": "phone_clipboard"}, lambda: "https://example.com")
        self.assertIn("Sent to Pixel 8", r["say"])
        self.assertIn(["kdeconnect-cli", "--share-text", "https://example.com", "-d", "abc123"], f.calls)
        with self.assertRaises(phone.PhoneError):
            phone.run_args({"do": "phone_clipboard"}, lambda: "  ")

    def test_notifications_over_busctl(self):
        base = "/modules/kdeconnect/devices/abc123/notifications"
        props = {"appName": "Messages", "title": "Mum", "text": "Dinner at 8?", "ticker": "", "dismissable": True, "silent": False}

        def run(cmd, timeout=8):
            if "--list-devices" in cmd:
                return 0, KDE_LIST
            if "call" in cmd:
                return 0, json.dumps({"type": "ao", "data": [[base + "/1", base + "/2"]]})
            prop = cmd[-1]
            if cmd[-3].endswith("/2"):
                return 0, json.dumps({"type": "b", "data": False if prop == "dismissable" else True})
            return 0, json.dumps({"data": props[prop]})
        with mock.patch.object(phone, "run", run), mock.patch.object(phone, "_which", return_value="/bin/busctl"):
            items = self.kde.notifications({"id": "abc123"})
            self.assertEqual(len(items), 1)  # #2 is ongoing and silent
            self.assertEqual((items[0]["app"], items[0]["title"]), ("Messages", "Mum"))
            self.assertIn("Dinner at 8?", phone.recent_texts()["say"])


class Drafts(Base):
    def test_draft_does_not_send(self):
        f = self.fake({"--list-devices": (0, KDE_LIST)})
        r = phone.run_args({"do": "phone_draft", "to": "+1 555 010 9999", "text": "on my way"})
        self.assertIn("send it", r["card"]["text"])
        self.assertFalse([c for c in f.calls if "--send-sms" in c])
        self.assertTrue(phone.has_draft())

    def test_send_on_yes(self):
        f = self.fake({"--list-devices": (0, KDE_LIST)})
        phone.run_args({"do": "phone_draft", "to": "5550109999", "text": "on my way"})
        r = phone.run_args({"do": "phone_send"})
        self.assertIn("Sent", r["say"])
        sent = [c for c in f.calls if "--send-sms" in c]
        self.assertEqual(sent[0][:5], ["kdeconnect-cli", "--send-sms", "on my way", "--destination", "5550109999"])
        self.assertFalse(phone.has_draft())
        self.assertIn("No text", phone.run_args({"do": "phone_send"})["say"])  # nothing sent twice

    def test_cancel_and_expiry(self):
        self.fake({"--list-devices": (0, KDE_LIST)})
        phone.run_args({"do": "phone_draft", "to": "5550109999", "text": "x"})
        phone.run_args({"do": "phone_cancel"})
        self.assertFalse(phone.has_draft())
        phone.run_args({"do": "phone_draft", "to": "5550109999", "text": "x"})
        phone.DRAFT["at"] -= 1000
        self.assertIn("No text", phone.run_args({"do": "phone_send"})["say"])

    def test_name_needs_known_number(self):
        with mock.patch.object(phone.memory, "facts", return_value=["Rahul's phone number is +91 98765 43210"]):
            self.assertEqual(phone.resolve_number("Rahul"), "+919876543210")
        with mock.patch.object(phone.memory, "facts", return_value=[]):
            with self.assertRaises(phone.PhoneError):
                phone.resolve_number("Rahul")


class Config(unittest.TestCase):
    def test_config_private(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(phone, "CONFIG_DIR", d):
            phone.set_cfg(mirror=True)
            self.assertTrue(phone.load_cfg()["mirror"])
            if os.name != "nt":
                assert_mode(self, phone.cfg_path(), 0o600)


class Mirror(Base):
    def test_first_poll_primes_then_announces_new(self):
        seen = []
        mon = phone.Monitor(lambda ev, d: seen.append(d))
        batch = [[{"id": "1", "app": "Messages", "title": "Mum", "text": "hi"}]]
        with mock.patch.object(phone, "device_for", return_value={"id": "abc123", "name": "P"}), \
                mock.patch.object(phone.KdeConnect, "notifications", side_effect=lambda dev: batch[0]):
            self.assertEqual(mon.poll(), [])  # what was already there stays quiet
            self.assertEqual(mon.poll(), [])  # and does not repeat
            batch[0] = batch[0] + [{"id": "2", "app": "Slack", "title": "Bob", "text": "lunch?"}]
            self.assertEqual(len(mon.poll()), 1)
        self.assertEqual(seen[0]["title"], "Bob")
        self.assertEqual(seen[0]["type"], "info")

    def test_blocked_app(self):
        phone.set_cfg(block_apps=["Slack"])
        mon = phone.Monitor(lambda ev, d: None)
        mon.primed = True
        with mock.patch.object(phone, "device_for", return_value={"id": "a", "name": "P"}), \
                mock.patch.object(phone.KdeConnect, "notifications", return_value=[{"id": "9", "app": "Slack", "title": "t", "text": ""}]):
            self.assertEqual(mon.poll(), [])


class PhoneLink(unittest.TestCase):
    def make_db(self, d):
        path = os.path.join(d, "wpndatabase.db")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE NotificationHandler (RecordId INTEGER PRIMARY KEY, PrimaryId TEXT)")
        con.execute("CREATE TABLE Notification (Id INTEGER PRIMARY KEY, HandlerId INTEGER, Type TEXT, Payload BLOB, ArrivalTime INTEGER)")
        con.execute("INSERT INTO NotificationHandler VALUES (1, 'Microsoft.YourPhone_8wekyb3d8bbwe!App')")
        con.execute("INSERT INTO NotificationHandler VALUES (2, 'Chrome')")
        toast = "<toast><visual><binding template='ToastGeneric'><text>Mum</text><text>Dinner?</text></binding></visual></toast>"
        con.execute("INSERT INTO Notification VALUES (10, 1, 'toast', ?, 5)", (toast.encode(),))
        con.execute("INSERT INTO Notification VALUES (11, 2, 'toast', ?, 6)", (toast.encode(),))
        con.execute("INSERT INTO Notification VALUES (12, 1, 'toast', ?, 7)", (b"not xml",))
        con.commit()
        con.close()
        return path

    def test_reads_only_phone_link_toasts(self):
        with tempfile.TemporaryDirectory() as d:
            items = phone.phone_link_notifications(self.make_db(d))
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["title"], items[0]["text"]), ("Mum", "Dinner?"))

    def test_missing_db(self):
        self.assertEqual(phone.phone_link_notifications("/nonexistent/x.db"), [])

    def test_windows_without_kde_connect_degrades(self):
        link = phone.PhoneLink()
        with mock.patch.object(phone, "backends", return_value=[link]):
            with self.assertRaises(phone.PhoneError) as e:
                phone.pick("ring")
            self.assertIn("KDE Connect", str(e.exception))
            self.assertIs(phone.pick("notifications"), link)
            with mock.patch.object(phone, "WIN", True), mock.patch.dict("sys.modules", {"winsys": mock.Mock()}), \
                    mock.patch.object(phone.PhoneLink, "open_app") as opened:
                r = phone.run_args({"do": "phone_draft", "to": "Mum", "text": "hi"})
            opened.assert_called_once()
            self.assertIn("Paste", r["say"])
            self.assertFalse(phone.has_draft())

    def test_nothing_installed(self):
        with mock.patch.object(phone, "backends", return_value=[]):
            with self.assertRaises(phone.PhoneError):
                phone.run_args({"do": "phone_find"})


class Hardening(Base):
    def test_gsconnect_text_cannot_break_out_of_the_variant(self):
        f = self.fake({})
        phone.GSConnect().share_text({"id": "d1"}, "it's \\ a\ntest'] evil")
        arg = f.calls[0][-2]
        self.assertEqual(arg, "[<'it\\'s \\\\ a\\ntest\\'] evil'>]")

    def test_kde_on_windows_has_no_dbus_jobs(self):
        with mock.patch.object(phone, "_which", return_value=None):
            k = phone.KdeConnect("kdeconnect-cli.exe")
        self.assertNotIn("battery", k.caps)
        self.assertNotIn("notifications", k.caps)
        self.assertIn("ring", k.caps)
        with mock.patch.object(phone, "backends", return_value=[k]):
            with self.assertRaises(phone.PhoneError) as e:
                phone.run_args({"do": "phone_notifs"})
            self.assertIn("Phone Link", str(e.exception))

    def test_name_match_is_whole_word(self):
        with mock.patch.object(phone.memory, "facts", return_value=["Rahul's phone number is +91 98765 43210"]):
            with self.assertRaises(phone.PhoneError):
                phone.resolve_number("ra")
            self.assertEqual(phone.resolve_number("Rahul"), "+919876543210")

    def test_with_is_not_a_text_command(self):
        self.assertIsNone(phone.parse("message about dinner with mum"))


class Cli(unittest.TestCase):
    def test_windows_install_path_and_mac_missing(self):
        with mock.patch.object(phone, "_which", return_value=None), mock.patch.object(phone, "WIN", False), \
                mock.patch.object(phone, "MAC", False):
            self.assertIsNone(phone.kdeconnect_cli())
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "KDE Connect", "bin", "kdeconnect-cli.exe")
            os.makedirs(os.path.dirname(exe))
            open(exe, "w").close()
            with mock.patch.object(phone, "_which", return_value=None), mock.patch.object(phone, "WIN", True), \
                    mock.patch.dict(os.environ, {"ProgramFiles": d}):
                self.assertEqual(phone.kdeconnect_cli(), exe)


if __name__ == "__main__":
    unittest.main()
