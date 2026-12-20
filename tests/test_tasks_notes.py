"""Tasks and notes: Todoist, Notion and Obsidian, with the network, the clock and the OS mocked."""
import datetime as dt
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import quick  # noqa: E402
import tasks_notes as tn  # noqa: E402
from tests.winpaths import assert_mode  # noqa: E402

REAL_CONFIG_DIR, REAL_REGISTRY = tn.config_dir, tn.obsidian_registry_paths
NOW = dt.datetime(2026, 12, 19, 9, 30)


def put(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfgdir = os.path.join(self.tmp, "cfg")
        os.makedirs(self.cfgdir)
        self.calls = []
        for p in (mock.patch.object(tn, "config_dir", lambda: self.cfgdir),
                  mock.patch.object(tn, "_now", lambda: NOW),
                  mock.patch.object(tn, "obsidian_registry_paths", lambda: []),
                  mock.patch.dict(os.environ, {}, clear=False)):
            p.start()
            self.addCleanup(p.stop)
        for k in ("NIMBUS_TODOIST_TOKEN", "NIMBUS_NOTION_TOKEN"):
            os.environ.pop(k, None)

    def config(self, **kw):
        with open(os.path.join(self.cfgdir, "config.json"), "w") as f:
            json.dump({"tasks": kw}, f)

    def net(self, router):
        def fake(method, url, headers, body=None, timeout=12):
            self.calls.append((method, url, headers, body))
            return router(method, url, body)
        p = mock.patch.object(tn, "_request", fake)
        p.start()
        self.addCleanup(p.stop)


class Tokens(Base):
    def test_saved_private_and_loaded(self):
        path = tn.save_token("todoist", " abc123 \n")
        self.assertEqual(tn.load_token("todoist"), "abc123")
        if not sys.platform.startswith("win"):
            assert_mode(self, path, 0o600)
        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "config.json")))

    def test_bad_tokens_refused(self):
        with self.assertRaises(ValueError):
            tn.save_token("todoist", "two words")
        with self.assertRaises(ValueError):
            tn.save_token("obsidian", "x")

    def test_windows_and_mac_paths(self):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(os.environ, {"APPDATA": "/appdata"}):
            self.assertEqual(REAL_CONFIG_DIR(), os.path.join("/appdata", "nimbus"))
            self.assertTrue(REAL_REGISTRY()[0].endswith(os.path.join("obsidian", "obsidian.json")))
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertIn("Application Support", REAL_REGISTRY()[0])

    def test_env_token_wins(self):
        with mock.patch.dict(os.environ, {"NIMBUS_NOTION_TOKEN": "envtok"}):
            self.assertEqual(tn.load_token("notion"), "envtok")


class TodoistTests(Base):
    def router(self, method, url, body):
        if url.endswith("/tasks/quick"):
            return {"content": "Buy milk", "id": "9"}
        if "/tasks/filter" in url:
            return {"results": [{"id": "1", "content": "Pay rent", "due": {"date": "2026-12-18"}},
                                {"id": "2", "content": "Call mum", "due": {"date": "2026-12-19"}}]}
        if url.endswith("/close"):
            return {}
        return {}

    def test_not_set_up(self):
        with self.assertRaises(tn.NotSetUp):
            tn.run("add_task", {"text": "x", "provider": "todoist"})

    def test_add_list_complete_search(self):
        tn.save_token("todoist", "tok")
        self.net(self.router)
        r = tn.run("add_task", {"text": "buy milk", "due": "tomorrow", "provider": "todoist"})
        self.assertIn("Added to Todoist", r["say"])
        m, url, h, body = self.calls[-1]
        self.assertEqual((m, body), ("POST", {"text": "Buy milk tomorrow"}))
        self.assertEqual(h["Authorization"], "Bearer tok")
        r = tn.run("list_today", {"provider": "todoist"})
        self.assertIn("2 tasks today", r["say"])
        self.assertIn("Pay rent (overdue)", r["card"]["items"])
        r = tn.run("complete", {"text": "call mum", "provider": "todoist"})
        self.assertEqual(r["say"], "Done: Call mum")
        self.assertTrue(self.calls[-1][1].endswith("/tasks/2/close"))
        self.assertEqual(tn.run("search", {"text": "rent", "provider": "todoist"})["card"]["type"], "notes")

    def test_ambiguous_does_not_close(self):
        tn.save_token("todoist", "tok")
        self.net(lambda m, u, b: {"results": [{"id": "1", "content": "Call mum"}, {"id": "2", "content": "Call dad"}]})
        r = tn.run("complete", {"text": "call", "provider": "todoist"})
        self.assertIn("Which one", r["say"])
        self.assertFalse(any(c[1].endswith("/close") for c in self.calls))

    def test_refused_token_message_has_no_secret(self):
        tn.save_token("todoist", "supersecret")
        def boom(m, u, b):
            raise tn.TaskError("The token was refused. Make a new one and save it again.")
        self.net(boom)
        with self.assertRaises(tn.TaskError) as c:
            tn.run("list_today", {"provider": "todoist"})
        self.assertNotIn("supersecret", str(c.exception))


class NotionTests(Base):
    SCHEMA = {"properties": {"Name": {"type": "title"}, "Due": {"type": "date"}, "Done": {"type": "checkbox"}}}

    def router(self, method, url, body):
        if method == "GET" and "/databases/" in url:
            return self.SCHEMA
        if url.endswith("/query"):
            return {"results": [
                {"id": "p1", "properties": {"Name": {"type": "title", "title": [{"plain_text": "Write report"}]},
                                            "Due": {"type": "date", "date": {"start": "2026-12-19"}},
                                            "Done": {"type": "checkbox", "checkbox": False}}},
                {"id": "p2", "properties": {"Name": {"type": "title", "title": [{"plain_text": "Old thing"}]},
                                            "Due": {"type": "date", "date": {"start": "2026-12-01"}},
                                            "Done": {"type": "checkbox", "checkbox": True}}}]}
        if url.endswith("/search"):
            return {"results": [{"id": "n1", "url": "https://notion.so/n1",
                                 "properties": {"title": {"type": "title", "title": [{"plain_text": "Trip plan"}]}}}]}
        return {}

    def test_needs_database(self):
        tn.save_token("notion", "tok")
        with self.assertRaises(tn.NotSetUp):
            tn.run("list_today", {"provider": "notion"})

    def test_flow(self):
        tn.save_token("notion", "tok")
        self.config(notion_database="db1")
        self.net(self.router)
        r = tn.run("add_task", {"text": "ship it", "due": "tomorrow", "provider": "notion"})
        m, url, h, body = self.calls[-1]
        self.assertEqual(body["parent"], {"database_id": "db1"})
        self.assertEqual(body["properties"]["Due"], {"date": {"start": "2026-12-20"}})
        self.assertEqual(h["Notion-Version"], "2022-06-28")
        r = tn.run("list_today", {"provider": "notion"})
        self.assertEqual(r["card"]["items"], ["Write report"])  # the done one is skipped
        r = tn.run("complete", {"text": "report", "provider": "notion"})
        m, url, h, body = self.calls[-1]
        self.assertEqual((m, body), ("PATCH", {"properties": {"Done": {"checkbox": True}}}))
        self.assertIn("Trip plan", tn.run("search", {"text": "trip", "provider": "notion"})["card"]["items"][0])

    def test_status_property(self):
        tn.save_token("notion", "tok")
        self.config(notion_database="db1")
        schema = {"properties": {"Task": {"type": "title"}, "Status": {"type": "status", "status": {"options": [{"name": "To do"}, {"name": "Done"}]}}}}
        def router(m, u, b):
            if m == "GET":
                return schema
            if u.endswith("/query"):
                return {"results": [{"id": "p1", "properties": {"Task": {"type": "title", "title": [{"plain_text": "Fix bug"}]},
                                                                "Status": {"type": "status", "status": {"name": "To do"}}}}]}
            return {}
        self.net(router)
        tn.run("complete", {"text": "fix bug", "provider": "notion"})
        self.assertEqual(self.calls[-1][3], {"properties": {"Status": {"status": {"name": "Done"}}}})


class ObsidianTests(Base):
    def setUp(self):
        super().setUp()
        self.vault = os.path.join(self.tmp, "vault")
        os.makedirs(os.path.join(self.vault, ".obsidian"))
        os.makedirs(os.path.join(self.vault, "Daily"))
        put(os.path.join(self.vault, ".obsidian", "daily-notes.json"), json.dumps({"folder": "Daily"}))
        self.config(obsidian_vault=self.vault)

    def daily(self):
        return os.path.join(self.vault, "Daily", "2026-12-19.md")

    def test_add_task_and_note_then_list_complete(self):
        tn.run("add_task", {"text": "water plants", "due": "tomorrow", "provider": "obsidian"})
        tn.run("add_task", {"text": "pay bills", "provider": "obsidian"})
        tn.run("add_note", {"text": "idea: ternary models", "provider": "obsidian"})
        txt = open(self.daily(), encoding="utf-8").read()
        self.assertIn("- [ ] Water plants 📅 2026-12-20", txt)
        self.assertIn("- 09:30 Idea: ternary models", txt)
        r = tn.run("list_today", {"provider": "obsidian"})
        self.assertEqual(sorted(r["card"]["items"]), ["Pay bills", "Water plants"])
        r = tn.run("complete", {"text": "pay bills", "provider": "obsidian"})
        self.assertEqual(r["say"], "Done: Pay bills")
        self.assertIn("- [x] Pay bills ✅ 2026-12-19", open(self.daily(), encoding="utf-8").read())
        self.assertIn("- [ ] Water plants", open(self.daily(), encoding="utf-8").read())

    def test_crlf_notes_keep_their_line_endings(self):
        with open(self.daily(), "w", encoding="utf-8", newline="") as f:
            f.write("# Day\r\n- [ ] Pay bills\r\n- [ ] Call mum\r\n")
        tn.run("add_task", {"text": "water plants", "provider": "obsidian"})
        tn.run("complete", {"text": "pay bills", "provider": "obsidian"})
        raw = open(self.daily(), "rb").read()
        self.assertNotIn(b"\r\r", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))  # no bare LF introduced
        self.assertIn(b"- [x] Pay bills \xe2\x9c\x85 2026-12-19\r\n", raw)
        self.assertIn(b"- [ ] Call mum\r\n", raw)

    def test_overdue_task_in_other_note_counts(self):
        put(os.path.join(self.vault, "Project.md"), "- [ ] Send invoice 📅 2026-12-10\n- [ ] Later 📅 2027-01-01\n- [ ] No date\n")
        r = tn.run("list_today", {"provider": "obsidian"})
        self.assertEqual(r["card"]["items"], ["Send invoice (overdue)"])
        # a task with no date elsewhere can still be completed by name
        r = tn.run("complete", {"text": "no date", "provider": "obsidian"})
        self.assertEqual(r["say"], "Done: No date")

    def test_search_title_then_body_skips_hidden(self):
        put(os.path.join(self.vault, "Ternary models.md"), "body")
        put(os.path.join(self.vault, "Other.md"), "we like TERNARY weights a lot")
        put(os.path.join(self.vault, ".obsidian", "hidden.md"), "ternary")
        r = tn.run("search", {"text": "ternary", "provider": "obsidian"})
        self.assertEqual(len(r["card"]["items"]), 2)
        self.assertTrue(r["card"]["items"][0].startswith("Ternary models"))

    def test_daily_folder_cannot_escape(self):
        self.config(obsidian_vault=self.vault, obsidian_daily_folder="../..")
        with self.assertRaises(tn.TaskError):
            tn.run("add_task", {"text": "x", "provider": "obsidian"})

    def test_vault_found_from_obsidian_registry(self):
        self.config()
        reg = os.path.join(self.tmp, "obsidian.json")
        put(reg, json.dumps({"vaults": {"a": {"path": self.vault, "open": True}}}))
        with mock.patch.object(tn, "obsidian_registry_paths", lambda: [reg]):
            self.assertEqual(tn.Obsidian().vault(), self.vault)

    def test_no_vault(self):
        self.config()
        with self.assertRaises(tn.NotSetUp):
            tn.Obsidian().vault()


class Resolve(Base):
    def test_default_and_first_configured(self):
        with self.assertRaises(tn.NotSetUp):
            tn.resolve()
        tn.save_token("todoist", "t")
        self.assertEqual(tn.resolve(), "todoist")
        self.config(default="obsidian", obsidian_vault=self.tmp)
        self.assertEqual(tn.resolve(), "obsidian")
        self.assertEqual(tn.resolve("notion"), "notion")


class Phrases(unittest.TestCase):
    def setUp(self):  # a service is set up: its phrases come before the local notes and todos
        p = mock.patch.object(quick, "_tn_active", lambda: True)
        p.start()
        self.addCleanup(p.stop)

    def test_without_a_service_the_local_todo_list_answers(self):
        with mock.patch.object(quick, "_tn_active", lambda: False):
            self.assertEqual(self.m("add pay rent to my to-do list")["do"], "todo_add")
            self.assertEqual(self.m("what's on my to-do list")["do"], "todo_list")
            self.assertEqual(self.m("add buy milk to my todoist")["do"], "tn_add_task")  # naming the service still counts

    def m(self, text):
        r = quick.match(text)
        return r[1] if r else None

    def test_add(self):
        self.assertEqual(self.m("add buy milk to my todoist"), {"do": "tn_add_task", "text": "buy milk", "due": "", "provider": "todoist"})
        a = self.m("Nimbus add call the dentist to my tasks for tomorrow")
        self.assertEqual((a["do"], a["text"], a["due"], a["provider"]), ("tn_add_task", "call the dentist", "tomorrow", ""))
        self.assertEqual(self.m("add pay rent to my to-do list")["do"], "tn_add_task")
        self.assertEqual(self.m("todoist: renew passport")["provider"], "todoist")
        a = self.m("add idea for a video to my obsidian")
        self.assertEqual((a["do"], a["provider"]), ("tn_add_note", "obsidian"))

    def test_calendar_unchanged(self):
        self.assertEqual(self.m("schedule dentist tomorrow at 3pm")["do"], "add_event")

    def test_list(self):
        for t in ("what's on my to-do list", "what are my tasks for today", "show my todoist tasks for today", "my tasks today",
                  "what do i have to do today", "what's on my todo list today"):
            self.assertEqual((self.m(t) or {}).get("do"), "tn_list_today", t)
        self.assertEqual(self.m("what's on my calendar")["do"], "agenda")

    def test_complete(self):
        self.assertEqual(self.m("mark pay rent as done")["text"], "pay rent")
        self.assertEqual(self.m("complete task call mum")["text"], "call mum")
        self.assertEqual(self.m("check off buy milk in my todoist")["provider"], "todoist")
        self.assertIsNone(self.m("complete the update"))  # plain English is not a task command

    def test_search(self):
        a = self.m("search my notes for ternary")
        self.assertEqual((a["do"], a["text"]), ("tn_search", "ternary"))
        a = self.m("find project plan in my obsidian")
        self.assertEqual((a["do"], a["text"], a["provider"]), ("tn_search", "project plan", "obsidian"))

    def test_existing_notes_rules_survive(self):
        self.assertEqual(self.m("take a note buy eggs")["do"], "note")
        self.assertEqual(self.m("read my notes")["do"], "read_notes")


class RunThroughQuick(Base):
    def test_not_set_up_gives_setup_card(self):
        out = []
        quick.run({"do": "tn_list_today", "provider": "todoist"}, lambda k, v: out.append((k, v)))
        self.assertEqual(out[0][0], "card")
        self.assertIn("token", out[0][1]["text"])

    def test_task_error_is_spoken(self):
        tn.save_token("todoist", "tok")
        def boom(m, u, b):
            raise tn.TaskError("Could not reach the service")
        self.net(boom)
        out = []
        r = quick.run({"do": "tn_list_today", "provider": "todoist"}, lambda k, v: out.append((k, v)))
        self.assertEqual(r, "Could not reach the service")


if __name__ == "__main__":
    unittest.main()
