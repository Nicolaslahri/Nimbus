import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import pathlib
import stat
import sys
import tempfile
import unittest
from unittest import mock

import cloudfiles
import filecmds
import phonesend
import quick


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "home")
        os.makedirs(self.home)
        self.cfg = os.path.join(self.tmp.name, "cfg")
        os.makedirs(self.cfg)
        for mod in (cloudfiles,):
            p = mock.patch.object(mod, "HOME", self.home)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(cloudfiles, "config_dir", lambda: self.cfg)
        p.start()
        self.addCleanup(p.stop)
        for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial", "LOCALAPPDATA", "APPDATA"):
            p = mock.patch.dict(os.environ, {}, clear=False)
            p.start()
            self.addCleanup(p.stop)
            os.environ.pop(k, None)
        cloudfiles._tok.clear()

    def mk(self, *parts):
        path = os.path.join(self.home, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("x")
        return path


class SyncFolders(Base):
    def test_finds_roots_per_provider(self):
        self.mk("Dropbox", "a.txt")
        self.mk("OneDrive - Work", "b.txt")
        self.mk("Google Drive", "c.txt")
        r = cloudfiles.sync_roots()
        self.assertEqual(set(r), {"google", "onedrive", "dropbox"})
        self.assertEqual(list(cloudfiles.sync_roots("dropbox")), ["dropbox"])

    def test_windows_env_and_dropbox_info(self):
        d = os.path.join(self.tmp.name, "OD")
        db = os.path.join(self.tmp.name, "DB")
        os.makedirs(d)
        os.makedirs(db)
        os.environ["OneDrive"] = d
        os.environ["LOCALAPPDATA"] = os.path.join(self.tmp.name, "local")
        os.makedirs(os.path.join(os.environ["LOCALAPPDATA"], "Dropbox"))
        with open(os.path.join(os.environ["LOCALAPPDATA"], "Dropbox", "info.json"), "w") as f:
            json.dump({"personal": {"path": db}}, f)
        r = cloudfiles.sync_roots()
        self.assertEqual(r["onedrive"], [os.path.normpath(d)])
        self.assertEqual(r["dropbox"], [os.path.normpath(db)])

    def test_extra_folders_from_config(self):
        d = os.path.join(self.tmp.name, "rclone")
        os.makedirs(d)
        with open(os.path.join(self.cfg, "config.json"), "w") as f:
            json.dump({"cloud_folders": {"google drive": d}}, f)
        self.assertEqual(cloudfiles.sync_roots("google")["google"], [d])

    def test_search_all_words_any_order_and_rank(self):
        self.mk("Dropbox", "Taxes", "invoice march 2026.pdf")
        self.mk("Dropbox", "invoice.pdf")
        self.mk("Dropbox", ".hidden", "invoice secret.pdf")
        self.mk("Dropbox", "notes.txt")
        hits = cloudfiles.search_local("invoice")
        self.assertEqual([h["name"] for h in hits][0], "invoice.pdf")  # exact name first
        self.assertEqual(len(hits), 2)
        self.assertEqual(len(cloudfiles.search_local("2026 invoice")), 1)
        self.assertEqual(cloudfiles.search_local("nothing here"), [])
        self.assertEqual(cloudfiles.search_local("   "), [])

    def test_find_not_set_up(self):
        with self.assertRaises(cloudfiles.NotSetUp):
            cloudfiles.find("x")


class Api(Base):
    def save(self, d):
        cloudfiles.write_private(os.path.join(self.cfg, "cloud.json"), json.dumps(d))

    def test_secrets_file_is_private(self):
        self.save({"dropbox": {"access_token": "t"}})
        if os.name == "posix":
            mode = stat.S_IMODE(os.stat(os.path.join(self.cfg, "cloud.json")).st_mode)
            self.assertEqual(mode, 0o600)

    def test_dropbox_search_and_dedupe_with_local(self):
        self.mk("Dropbox", "plan.pdf")
        self.save({"dropbox": {"access_token": "T"}})
        seen = {}

        def fake(url, data=None, headers=None, timeout=10):
            seen["auth"] = headers["Authorization"]
            seen["url"] = url
            return {"matches": [
                {"metadata": {"metadata": {".tag": "file", "name": "plan.pdf", "path_lower": "/plan.pdf"}}},
                {"metadata": {"metadata": {".tag": "file", "name": "plan v2.pdf", "path_lower": "/old/plan v2.pdf"}}},
                {"metadata": {"metadata": {".tag": "folder", "name": "plans"}}}]}
        with mock.patch.object(cloudfiles, "_http", fake):
            hits = cloudfiles.find("plan", "dropbox")
        self.assertEqual(seen["auth"], "Bearer T")
        self.assertEqual([h["name"] for h in hits], ["plan.pdf", "plan v2.pdf"])
        self.assertTrue(hits[0].get("path"))  # the local copy wins
        self.assertIn("dropbox.com", hits[1]["url"])

    def test_google_query_is_escaped_and_refresh_flow(self):
        self.save({"google": {"client_id": "c", "client_secret": "s", "refresh_token": "r"}})
        calls = []

        def fake(url, data=None, headers=None, timeout=10):
            calls.append(url)
            if "oauth2" in url:
                self.assertIn(b"refresh_token=r", data)
                return {"access_token": "AT", "expires_in": 3600}
            self.assertEqual(headers["Authorization"], "Bearer AT")
            return {"files": [{"id": "1", "name": "O'Brien.doc", "webViewLink": "https://docs.google.com/x"}]}
        with mock.patch.object(cloudfiles, "_http", fake):
            hits = cloudfiles.find("O'Brien", "google")
        self.assertIn("O%5C%27Brien", calls[-1])  # \' in the query
        self.assertEqual(cloudfiles.target_of(hits[0]), "https://docs.google.com/x")

    def test_onedrive_only_files(self):
        self.save({"onedrive": {"access_token": "T"}})
        resp = {"value": [{"name": "cv.docx", "webUrl": "https://onedrive.live.com/x", "file": {}},
                          {"name": "folder", "webUrl": "u"}]}
        with mock.patch.object(cloudfiles, "_http", lambda *a, **k: resp):
            hits = cloudfiles.find("cv", "onedrive")
        self.assertEqual([h["name"] for h in hits], ["cv.docx"])

    def test_api_down_reports(self):
        self.save({"dropbox": {"access_token": "T"}})
        import urllib.error

        def boom(*a, **k):
            raise urllib.error.URLError("down")
        with mock.patch.object(cloudfiles, "_http", boom):
            with self.assertRaises(RuntimeError):
                cloudfiles.find("x", "dropbox")


class Commands(Base):
    def test_rules(self):
        m = quick.match("find the budget in dropbox")
        self.assertEqual(m[1], {"do": "cloud_find", "name": "budget", "where": "dropbox"})
        self.assertEqual(quick.match("open my resume pdf from google drive")[1]["name"], "resume pdf")
        self.assertEqual(quick.match("search onedrive for tax return")[1]["name"], "tax return")
        self.assertEqual(quick.match("find the file notes.txt")[1]["do"], "find_file")  # unchanged
        self.assertEqual(quick.match("send this file to my phone")[1], {"do": "send_phone", "target": "this file", "how": ""})
        self.assertEqual(quick.match("send report.pdf to my phone via telegram")[1]["how"], "telegram")
        self.assertEqual(quick.match("save my last download to telegram saved messages")[1]["how"], "telegram")
        self.assertEqual(quick.match("send it to desktop 2")[1]["do"], "window")  # unrelated rule untouched

    def test_cloud_find_opens_top_hit(self):
        self.mk("Dropbox", "budget.xlsx")
        opened = []
        r = filecmds.cloud_find({"name": "budget", "where": "dropbox"}, opened.append)
        self.assertTrue(opened[0].endswith("budget.xlsx"))
        self.assertIn("Dropbox", r["say"])

    def test_cloud_find_not_connected(self):
        r = filecmds.cloud_find({"name": "x", "where": "onedrive"}, lambda p: self.fail("opened"))
        self.assertIn("isn't connected", r["say"])

    def test_resolve_target(self):
        f = self.mk("Downloads", "a.pdf")
        kw = dict(clipboard=lambda: "", last_download=lambda: f, local_hits=lambda n: [])
        self.assertEqual(filecmds.resolve_target(f, **kw), f)
        self.assertEqual(filecmds.resolve_target("my last download", **kw), f)
        with self.assertRaises(RuntimeError):
            filecmds.resolve_target("this file", **kw)
        kw["clipboard"] = lambda: pathlib.Path(f).as_uri() + "\n"
        self.assertEqual(filecmds.resolve_target("this", **kw), f)
        with self.assertRaises(RuntimeError):
            filecmds.resolve_target("ghost", **kw)

    def test_send_asks_before_sending(self):
        f = self.mk("a.pdf")
        with mock.patch.object(phonesend, "available", return_value=["kdeconnect"]), \
                mock.patch.object(phonesend, "send", side_effect=AssertionError("sent without asking")):
            emitted = []
            with self.assertRaises(quick.NeedInfo) as cm:
                quick.run({"do": "send_phone", "target": f, "how": ""}, lambda *a: emitted.append(a))
        q = cm.exception
        self.assertEqual(q.slot, "confirm")
        self.assertIn("a.pdf", q.question)
        self.assertTrue(q.then["confirmed"])
        with mock.patch.object(phonesend, "send", return_value="Sent to Pixel with KDE Connect") as s, \
                mock.patch.object(phonesend, "available", return_value=["kdeconnect"]):
            quick.run(q.then, lambda *a: emitted.append(a))
            s.assert_called_once_with(f, "kdeconnect")

    def test_model_cannot_forge_confirmation(self):
        f = self.mk("a.pdf")
        with mock.patch.object(phonesend, "available", return_value=["kdeconnect"]), \
                mock.patch.object(phonesend, "send", side_effect=AssertionError("sent on a forged yes")):
            for forged in (True, 1, "yes"):
                with self.assertRaises(quick.NeedInfo):
                    quick.run({"do": "send_phone", "path": f, "via": "kdeconnect", "confirmed": forged}, lambda *a: None)

    def test_confirm_slot_rejects_no(self):
        with self.assertRaises(ValueError):
            quick.answer_slot("confirm", "no", "")
        self.assertEqual(quick.answer_slot("confirm", "yes please", ""), "yes")

    def test_send_without_any_method(self):
        f = self.mk("a.pdf")
        with mock.patch.object(phonesend, "available", return_value=[]):
            r = filecmds.send_phone({"target": f}, resolve=lambda t: t)
        self.assertIn("phone", r["card"]["title"].lower())


class Phone(Base):
    def setUp(self):
        super().setUp()
        self.f = self.mk("doc.txt")

    def test_kdeconnect_send(self):
        calls = []

        def run(cmd, timeout=15):
            calls.append(cmd)
            out = "abc123 Pixel 8\n" if "-a" in cmd else ""
            return mock.Mock(returncode=0, stdout=out, stderr="")
        with mock.patch.object(phonesend, "kdeconnect_cli", return_value="kdeconnect-cli"), \
                mock.patch.object(phonesend, "_run", run):
            self.assertIn("kdeconnect", phonesend.available())
            msg = phonesend.send(self.f, "kdeconnect")
        self.assertIn("Pixel 8", msg)
        self.assertEqual(calls[-1], ["kdeconnect-cli", "-d", "abc123", "--share", self.f])

    def test_kdeconnect_failure_and_no_device(self):
        with mock.patch.object(phonesend, "kdeconnect_cli", return_value="k"), \
                mock.patch.object(phonesend, "_run", lambda c, timeout=15: mock.Mock(returncode=0, stdout="", stderr="")):
            with self.assertRaises(RuntimeError):
                phonesend.send(self.f, "kdeconnect")

    def test_windows_kdeconnect_path_is_searched(self):
        d = os.path.join(self.tmp.name, "pf", "KDE Connect", "bin")
        os.makedirs(d)
        exe = os.path.join(d, "kdeconnect-cli.exe")
        open(exe, "w").close()
        with mock.patch.object(phonesend, "WIN", True), mock.patch.object(phonesend.shutil, "which", return_value=None), \
                mock.patch.dict(os.environ, {"ProgramFiles": os.path.join(self.tmp.name, "pf")}):
            self.assertEqual(phonesend.kdeconnect_cli(), exe)

    def test_phonelink_fallback_on_windows_is_honest(self):
        with mock.patch.object(phonesend, "WIN", True), mock.patch.object(phonesend, "kdeconnect_cli", return_value=None):
            self.assertEqual(phonesend.available(), ["phonelink"])
            self.assertEqual(phonesend.pick(), "phonelink")
        with mock.patch.object(phonesend, "WIN", False):
            self.assertEqual(phonesend.available(), [])
            with self.assertRaises(phonesend.NotSetUp):
                phonesend.pick()
            with self.assertRaises(phonesend.NotSetUp):
                phonesend.pick("phonelink")

    def test_telegram_bot_upload_does_not_leak_token(self):
        cloudfiles.write_private(os.path.join(self.cfg, "phone.json"),
                                 json.dumps({"telegram": {"bot_token": "SECRETTOKEN", "chat_id": "42"}}))
        got = {}

        def post(url, body, ctype, timeout=120):
            got.update(url=url, body=body, ctype=ctype)
            return {"ok": True}
        with mock.patch.object(phonesend, "_post", post):
            self.assertEqual(phonesend.telegram_mode(), "bot")
            msg = phonesend.send(self.f, "telegram")
        self.assertTrue(got["url"].endswith("/sendDocument"))
        self.assertIn(b'name="chat_id"\r\n\r\n42', got["body"])
        self.assertIn(b'filename="doc.txt"', got["body"])
        self.assertNotIn("SECRETTOKEN", msg)

        def bad(url, body, ctype, timeout=120):
            raise OSError("https://api.telegram.org/botSECRETTOKEN/sendDocument failed")
        with mock.patch.object(phonesend, "_post", bad):
            with self.assertRaises(RuntimeError) as cm:
                phonesend.send(self.f, "telegram")
        self.assertNotIn("SECRETTOKEN", str(cm.exception))

    def test_telegram_size_limit_and_not_set_up(self):
        cloudfiles.write_private(os.path.join(self.cfg, "phone.json"),
                                 json.dumps({"telegram": {"bot_token": "T", "chat_id": "1"}}))
        with mock.patch.object(phonesend, "check_file", return_value=60 * 1024 * 1024):
            with self.assertRaises(RuntimeError) as cm:
                phonesend.send(self.f, "telegram")
        self.assertIn("50 MB", str(cm.exception))
        os.remove(os.path.join(self.cfg, "phone.json"))
        with self.assertRaises(RuntimeError):
            phonesend.send(self.f, "telegram")

    def test_missing_file(self):
        with self.assertRaises(RuntimeError):
            phonesend.send(os.path.join(self.home, "nope"), "kdeconnect")

    def test_human_size(self):
        self.assertEqual(phonesend.human_size(500), "500 B")
        self.assertEqual(phonesend.human_size(5 * 1024 * 1024), "5.0 MB")


if __name__ == "__main__":
    unittest.main()
