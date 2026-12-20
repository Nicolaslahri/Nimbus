import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import stat
import tempfile
import unittest
from unittest import mock

import prompts
from tests.winpaths import assert_mode  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.object(prompts, "DIR", os.path.join(self.tmp.name, "prompts"))
        patch.start()
        self.addCleanup(patch.stop)

    def ctx(self, **kw):
        page = kw.get("page")
        return prompts.Context(page=(lambda: page) if page else None,
                               clipboard=lambda: kw.get("clip", ""), selection=lambda: kw.get("sel", ""),
                               now=lambda: 1_700_000_000)

    def shortcuts(self, **kw):
        return prompts.Shortcuts(context=lambda: self.ctx(**kw))


class Templating(Base):
    def test_fills_each_placeholder(self):
        out = prompts.render("Read {url} ({title}, {domain}) on {date}: {selection} / {clipboard} / {args}",
                             {"url": "https://a.com/x", "title": "T", "domain": "a.com", "date": "D",
                              "selection": "S", "clipboard": "C"}, "extra")
        self.assertEqual(out, "Read https://a.com/x (T, a.com) on D: S / C / extra")

    def test_values_are_not_expanded_again(self):
        out = prompts.render("a {clipboard} b {url}", {"clipboard": "{url}", "url": "U"})
        self.assertEqual(out, "a {url} b U")

    def test_escape_and_unknown_braces_stay(self):
        self.assertEqual(prompts.render(r"keep \{url} and {foo} and {url}", {"url": "U"}), "keep {url} and {foo} and U")
        self.assertEqual(prompts.placeholders(r"\{url} {selection} {selection} {url}"), ["selection", "url"])

    def test_missing_data_is_an_error_naming_it(self):
        with self.assertRaises(prompts.Missing) as e:
            prompts.render("Fix: {selection} for {url}", {"url": "U", "selection": "  "})
        self.assertEqual(e.exception.names, ["selection"])
        self.assertIn("select some text", str(e.exception))
        # title and date may be empty without failing
        self.assertEqual(prompts.render("[{title}]", {"title": ""}), "[]")

    def test_args_fill_placeholder_or_are_appended(self):
        self.assertEqual(prompts.render("Plan {args} now", {}, "friday"), "Plan friday now")
        self.assertEqual(prompts.render("Write standup", {}, "only blockers"), "Write standup\n\nonly blockers")
        with self.assertRaises(prompts.Missing):
            prompts.render("Plan {args}", {}, "")

    def test_context_reads_only_what_the_prompt_uses(self):
        clip = mock.Mock(return_value="CLIP")
        sel = mock.Mock(return_value="SEL")
        ctx = prompts.Context(clipboard=clip, selection=sel)
        p = prompts.Prompt("x", "use {clipboard}")
        self.assertEqual(prompts.expand(p, "", ctx), "use CLIP")
        clip.assert_called_once()
        sel.assert_not_called()

    def test_selection_prefers_the_browser(self):
        ctx = self.ctx(page={"url": "https://a.com", "selection": "from page"}, sel="from desktop")
        self.assertEqual(ctx.get("selection"), "from page")
        ctx = self.ctx(sel="from desktop")
        self.assertEqual(ctx.get("selection"), "from desktop")

    def test_page_failure_gives_empty_values(self):
        def boom():
            raise RuntimeError("the browser extension is not connected")
        ctx = prompts.Context(page=boom)
        self.assertEqual(ctx.get("url"), "")


class Storage(Base):
    def test_create_list_roundtrip_with_header(self):
        prompts.save("Stand Up!", "Summarise {url}", description="Daily", scope="page",
                     domains=["GitHub.com", "*.wikipedia.org"], auto=True)
        prompts.save("haiku", "Write a haiku about {args}")
        names = [p.name for p in prompts.list_prompts()]
        self.assertEqual(names, ["haiku", "stand-up"])
        p = prompts.get("/stand-up")
        self.assertEqual((p.scope, p.domains, p.auto, p.description),
                         ("page", ["github.com", "*.wikipedia.org"], True, "Daily"))
        self.assertEqual(p.body, "Summarise {url}")
        self.assertEqual(prompts.get("haiku").scope, "global")

    def test_file_is_private_markdown(self):
        prompts.save("a", "text")
        path = os.path.join(prompts.prompts_dir(), "a.md")
        if os.name != "nt":
            assert_mode(self, path, 0o600)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "text\n")

    def test_hand_written_file_with_comment_and_crlf(self):
        os.makedirs(prompts.prompts_dir())
        with open(os.path.join(prompts.prompts_dir(), "prices.md"), "w", encoding="utf-8", newline="") as f:
            f.write("---\r\ndescription: Extract prices\r\nscope: page\r\ndomains: shop.example.com # store\r\n---\r\nList prices")
        p = prompts.get("prices")
        self.assertEqual((p.description, p.scope, p.domains), ("Extract prices", "page", ["shop.example.com"]))
        self.assertEqual(p.body.strip(), "List prices")

    def test_unclosed_header_is_just_text(self):
        p = prompts.parse("x", "---\nnot a header\nbody")
        self.assertIn("not a header", p.body)

    def test_names_cannot_escape_the_folder(self):
        for bad in ("../../etc/passwd", "a/b", "..", "   ", "!!!"):
            try:
                name = prompts.slug(bad)
            except prompts.PromptError:
                continue
            self.assertNotIn("/", name)
            self.assertNotIn("..", name)
        prompts.save("../../evil", "x")
        self.assertEqual(os.listdir(prompts.prompts_dir()), ["evil.md"])

    def test_no_silent_overwrite_and_empty_body(self):
        prompts.save("a", "one")
        with self.assertRaises(prompts.PromptError):
            prompts.save("a", "two")
        prompts.save("a", "two", overwrite=True)
        self.assertEqual(prompts.get("a").body, "two")
        with self.assertRaises(prompts.PromptError):
            prompts.save("b", "   ")

    def test_delete_moves_to_trash(self):
        prompts.save("a", "one")
        self.assertTrue(prompts.delete("a"))
        self.assertIsNone(prompts.get("a"))
        self.assertEqual(len(os.listdir(os.path.join(prompts.prompts_dir(), ".trash"))), 1)
        self.assertFalse(prompts.delete("a"))


class Domains(Base):
    def test_matching(self):
        self.assertTrue(prompts.domain_matches("https://www.github.com/x", ["github.com"]))
        self.assertTrue(prompts.domain_matches("https://gist.github.com/x", ["github.com"]))
        self.assertTrue(prompts.domain_matches("https://en.wikipedia.org/wiki/A", ["*.wikipedia.org"]))
        self.assertFalse(prompts.domain_matches("https://notgithub.com", ["github.com"]))
        self.assertFalse(prompts.domain_matches("https://github.com.evil.io", ["github.com"]))
        self.assertFalse(prompts.domain_matches("", ["github.com"]))

    def test_for_page_and_auto(self):
        prompts.save("any", "x", scope="page")
        prompts.save("gh", "x", scope="page", domains=["github.com"], auto=True)
        prompts.save("glob", "x")
        prompts.save("autoall", "x", scope="page", auto=True)  # auto without a domain must never fire
        self.assertEqual([p.name for p in prompts.for_page("https://github.com/a")], ["any", "autoall", "gh"])
        self.assertEqual([p.name for p in prompts.for_page("https://example.com")], ["any", "autoall"])
        self.assertEqual([p.name for p in prompts.for_page("https://github.com/a", auto_only=True)], ["gh"])

    def test_auto_cooldown(self):
        prompts.save("gh", "x", scope="page", domains=["github.com"], auto=True)
        seen: dict = {}
        self.assertEqual(prompts.auto_for("https://github.com/a", seen, 1000).name, "gh")
        self.assertIsNone(prompts.auto_for("https://github.com/b", seen, 1100))
        self.assertEqual(prompts.auto_for("https://github.com/b", seen, 1000 + 1801).name, "gh")


class Routes(Base):
    def test_slash_route(self):
        prompts.save("standup", "Write my standup. Notes: {args}")
        r = self.shortcuts().handle("/standup shipped login")
        self.assertEqual(r, {"run": "Write my standup. Notes: shipped login", "name": "standup"})

    def test_voice_route_longest_name_and_args(self):
        prompts.save("standup", "Standup notes")
        prompts.save("daily-report", "Report")
        s = self.shortcuts()
        self.assertEqual(s.handle("run standup")["run"], "Standup notes")
        self.assertEqual(s.handle("run the standup shortcut")["name"], "standup")
        self.assertEqual(s.handle("Run daily report for monday")["run"], "Report\n\nfor monday")
        self.assertEqual(s.handle("please run my standup for monday")["name"], "standup")

    def test_voice_leaves_ordinary_requests_alone(self):
        prompts.save("standup", "x")
        s = self.shortcuts()
        for text in ("run the dishwasher", "open firefox", "/home/nicolas/file.txt", "what time is it"):
            self.assertIsNone(s.handle(text), text)

    def test_unknown_slash_name_is_reported(self):
        r = self.shortcuts().handle("/nope")
        self.assertIn("no shortcut called /nope", r["say"])

    def test_placeholders_from_page_selection_clipboard(self):
        prompts.save("fix", "Fix {selection} on {url} given {clipboard}")
        page = {"url": "https://a.com/p", "title": "A", "selection": "bad code"}
        r = self.shortcuts(page=page, clip="stack trace").handle("/fix")
        self.assertEqual(r["run"], "Fix bad code on https://a.com/p given stack trace")

    def test_missing_selection_says_so_instead_of_running(self):
        prompts.save("fix", "Fix {selection}")
        r = self.shortcuts().handle("/fix")
        self.assertNotIn("run", r)
        self.assertIn("select some text", r["say"])

    def test_page_scope_needs_the_browser(self):
        prompts.save("sum", "Summarise this page in 5 bullets", scope="page")
        self.assertIn("web page", self.shortcuts().handle("/sum")["say"])
        r = self.shortcuts(page={"url": "https://a.com"}).handle("/sum")
        self.assertEqual(r["run"], "Summarise this page in 5 bullets")

    def test_save_that_captures_last_prompt(self):
        s = self.shortcuts()
        self.assertIn("no earlier request", s.handle("save that as a shortcut")["say"])
        s.remember("write my standup from yesterday's commits")
        r = s.handle("Save that as a shortcut called standup")
        self.assertEqual(r["saved"], "standup")
        self.assertEqual(prompts.get("standup").body, "write my standup from yesterday's commits")
        self.assertEqual(s.last, "write my standup from yesterday's commits")  # saving is not itself a prompt to save
        s.remember("save that as a shortcut")
        self.assertEqual(s.last, "write my standup from yesterday's commits")

    def test_save_that_without_name_derives_one_and_slash_form(self):
        s = self.shortcuts()
        s.remember("Summarize the open pull requests")
        self.assertEqual(s.handle("save that as a shortcut")["saved"], "summarize-open-pull")
        s.remember("do the thing")
        self.assertEqual(s.handle("save that as /thing")["saved"], "thing")
        s.remember("look at this page")
        r = s.handle("save that as a page shortcut named look")
        self.assertEqual(prompts.get("look").scope, "page")
        self.assertTrue(r["changed"])

    def test_save_refuses_to_overwrite(self):
        prompts.save("a", "keep me")
        s = self.shortcuts()
        s.remember("something else")
        self.assertIn("already exists", s.handle("save that as a shortcut called a")["say"])
        self.assertEqual(prompts.get("a").body, "keep me")

    def test_list_voice(self):
        s = self.shortcuts()
        self.assertIn("no saved shortcuts", s.handle("list my shortcuts")["say"])
        prompts.save("b", "x")
        prompts.save("a", "x")
        self.assertEqual(s.handle("what shortcuts do i have")["say"], "Your shortcuts: /a, /b.")

    def test_delete_needs_a_yes_and_expires(self):
        prompts.save("a", "x")
        now = [100.0]
        s = prompts.Shortcuts(context=lambda: self.ctx(), clock=lambda: now[0])
        self.assertIn("Delete /a?", s.handle("delete shortcut a")["say"])
        self.assertIsNotNone(prompts.get("a"))  # nothing happens until the yes
        self.assertIsNone(s.handle("something unrelated"))  # any other request cancels it
        self.assertIsNone(s.handle("yes delete it"))
        self.assertIsNotNone(prompts.get("a"))
        s.handle("delete shortcut a")
        now[0] += prompts.CONFIRM_SECONDS + 1
        self.assertIn("too long", s.handle("yes, delete it")["say"])
        self.assertIsNotNone(prompts.get("a"))
        s.handle("delete shortcut a")
        self.assertTrue(s.handle("yes, delete it")["changed"])
        self.assertIsNone(prompts.get("a"))


class Hotkeys(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(prompts.parse_hotkey("Ctrl+Alt+1"), (0x1 | 0x2 | 0x4000, ord("1")))
        self.assertEqual(prompts.parse_hotkey("ctrl + shift + f5"), (0x2 | 0x4 | 0x4000, 0x74))
        for bad in ("1", "ctrl", "ctrl+alt", "ctrl+1+2", "ctrl+f13", "", "ctrl+space"):
            self.assertIsNone(prompts.parse_hotkey(bad), bad)


class DaemonHook(Base):
    """The hooks in nimbusd.py, run against a stand-in daemon (no model, no bar)."""

    def setUp(self):
        super().setUp()
        import nimbusd
        self.nimbusd = nimbusd
        self.d = mock.Mock()
        self.d.shortcuts = self.shortcuts(page={"url": "https://a.com/p", "title": "A"})
        self.d.cfg = {"prompt_auto": True}
        self.d.task = None
        self.d._auto_seen = {}
        self.emitted = []
        p = mock.patch.object(nimbusd, "emit", lambda ev, data: self.emitted.append((ev, data)))
        p.start()
        self.addCleanup(p.stop)

    def test_slash_replaces_the_request(self):
        prompts.save("sum", "Summarise {url}")
        out = self.nimbusd.Daemon.shortcut(self.d, {"cmd": "run", "text": "/sum", "mode": "drive"})
        self.assertEqual((out["text"], out["mode"], out["_expanded"]), ("Summarise https://a.com/p", "drive", True))
        self.assertEqual(self.emitted, [])

    def test_answered_here_never_reaches_the_model(self):
        self.assertIsNone(self.nimbusd.Daemon.shortcut(self.d, {"text": "/missing"}))
        self.assertEqual(self.emitted[-1], ("exit", {"ok": True, "ms": 0}))
        self.assertEqual(self.emitted[0][0], "say")

    def test_ordinary_request_is_remembered_and_untouched(self):
        o = {"text": "open firefox"}
        self.assertIs(self.nimbusd.Daemon.shortcut(self.d, o), o)
        self.assertEqual(self.d.shortcuts.last, "open firefox")

    def test_saving_refreshes_the_picker(self):
        self.d.shortcuts.remember("tidy my downloads")
        self.assertIsNone(self.nimbusd.Daemon.shortcut(self.d, {"text": "save that as a shortcut called tidy"}))
        self.assertIn(("prompts", [prompts.get("tidy").as_dict()]), self.emitted)

    def test_a_broken_prompt_file_does_not_block_requests(self):
        self.d.shortcuts = mock.Mock(handle=mock.Mock(side_effect=RuntimeError("boom")))
        o = {"text": "hello"}
        with mock.patch.object(self.nimbusd, "log_error"):
            self.assertIs(self.nimbusd.Daemon.shortcut(self.d, o), o)

    def test_auto_trigger_is_off_by_default_and_read_only(self):
        prompts.save("gh", "Summarise {url} in 5 bullets", scope="page", domains=["github.com"], auto=True)
        page = {"url": "https://github.com/x/y", "title": "Y"}
        self.d.cfg = {}
        self.nimbusd.Daemon._page_loaded(self.d, page)
        self.d.start.assert_not_called()
        self.d.cfg = {"prompt_auto": True}
        self.nimbusd.Daemon._page_loaded(self.d, {"url": "https://example.com", "title": ""})
        self.d.start.assert_not_called()
        self.nimbusd.Daemon._page_loaded(self.d, page)
        run = self.d.start.call_args[0][0]
        self.assertEqual((run["read_only"], run["text"]), (True, "Summarise https://github.com/x/y in 5 bullets"))
        self.d.start.reset_mock()
        self.nimbusd.Daemon._page_loaded(self.d, page)  # cooldown
        self.d.start.assert_not_called()

    def test_auto_trigger_waits_for_a_running_task(self):
        prompts.save("gh", "x", scope="page", domains=["github.com"], auto=True)
        self.d.task = mock.Mock(_running=True)
        self.nimbusd.Daemon._page_loaded(self.d, {"url": "https://github.com/x", "title": ""})
        self.d.start.assert_not_called()


class Command(Base):
    def test_cli(self):
        import io
        from contextlib import redirect_stdout
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(prompts.main(["save", "hi", "Say", "hello", "to", "{args}"]), 0)
            self.assertEqual(prompts.main(["run", "hi", "Bob"]), 0)
            self.assertEqual(prompts.main(["list"]), 0)
        self.assertIn("Say hello to Bob", out.getvalue())
        self.assertIn("/hi", out.getvalue())


if __name__ == "__main__":
    unittest.main()
