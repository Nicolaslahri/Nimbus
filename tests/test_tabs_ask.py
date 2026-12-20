import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import csv
import io
import os
import tempfile
import unittest
from unittest import mock

import tabs_ask as ta


def tab(i, title, url, **kw):
    return {**dict(id=100 + i, title=title, url=url, index=i, current=True, active=False, highlighted=False, accessed=0), **kw}


class FakeBridge:
    up = True

    def __init__(self, tabs, pages=None, sel=""):
        self.tabs, self.pages, self.sel, self.calls = tabs, pages or {}, sel, []

    def call(self, op, timeout=12, **kw):
        self.calls.append((op, kw))
        if op == "tabs_all":
            return self.tabs
        if op == "tabs_read":
            return [dict(id=i, **self.pages.get(i, {"text": f"page {i}"})) for i in kw["tabs"]]
        if op == "selection":
            return {"text": self.sel}
        if op == "tabs_close":
            return {"closed": len(kw["tabs"])}
        raise AssertionError(op)


def put(path, data, mode="w"):
    with open(path, mode) as f:
        f.write(data)


def src_for(bridge, **kw):
    return ta.Sources(bridge=bridge, clipboard=kw.get("clip", lambda: ""), primary=kw.get("primary", lambda: ""),
                      file=kw.get("file", ta.read_file))


class Parser(unittest.TestCase):
    def test_all_kinds(self):
        clean, ms = ta.parse("compare @tab with @tabs and @clipboard plus @selection and @file:~/n.txt")
        self.assertEqual([m.kind for m in ms], ["tab", "tabs", "clipboard", "selection", "file"])
        self.assertEqual(ms[4].arg, "~/n.txt")
        self.assertNotIn("@", clean)

    def test_aliases_and_case(self):
        self.assertEqual([m.kind for m in ta.parse("use @Clip and @SEL")[1]], ["clipboard", "selection"])

    def test_tab_arguments(self):
        self.assertEqual(ta.parse("read @tab:3")[1][0].arg, "3")
        self.assertEqual(ta.parse('read @tab:"my docs"')[1][0].arg, "my docs")
        self.assertEqual(ta.parse("read @tab(amazon)")[1][0].arg, "amazon")

    def test_quoted_file_with_spaces(self):
        m = ta.parse('summarise @file:"~/My Notes/a b.md" please')[1][0]
        self.assertEqual(m.arg, "~/My Notes/a b.md")

    def test_trailing_punctuation_not_in_path(self):
        self.assertEqual(ta.parse("what is in @file:/tmp/a.txt?")[1][0].arg, "/tmp/a.txt")

    def test_emails_and_handles_are_not_mentions(self):
        self.assertEqual(ta.parse("mail bob@tab.com and ping foo@clipboard.org")[1], [])
        self.assertEqual(ta.parse("my @tabletop game")[1], [])

    def test_repeats_collapse(self):
        self.assertEqual(len(ta.parse("@tab and @tab again")[1]), 1)

    def test_spoken_forms(self):
        self.assertEqual(ta.parse("summarize at tab")[1][0].kind, "tab")
        self.assertEqual(ta.parse("compare with at clipboard")[1][0].kind, "clipboard")
        self.assertEqual(ta.parse("what is at tabs")[1], [])
        self.assertEqual(ta.parse("look at tab 3")[1], [])            # "at tab 3" is plain English
        self.assertEqual(ta.parse("meet me at the clipboard shop")[1], [])

    def test_no_mentions(self):
        self.assertEqual(ta.parse("what is the weather")[1], [])
        self.assertFalse(ta.wants_mentions("what is the weather"))


class Intent(unittest.TestCase):
    def test_compare_phrases(self):
        for t in ("Compare these three tabs", "compare @tabs", "which of these tabs is cheapest",
                  "which is cheapest in @tabs", "compare these tabs side by side"):
            self.assertTrue(ta.wants_compare(t), t)

    def test_not_compare(self):
        for t in ("close all tabs", "summarize @tab", "compare apples and oranges", "open a new tab", "which song is this"):
            self.assertFalse(ta.wants_compare(t), t)

    def test_tab_count(self):
        self.assertEqual(ta.tab_count("compare these three tabs"), 3)
        self.assertEqual(ta.tab_count("compare my 4 open tabs"), 4)
        self.assertEqual(ta.tab_count("compare both tabs"), 2)
        self.assertEqual(ta.tab_count("compare 40 tabs"), ta.MAX_COMPARE_TABS)
        self.assertIsNone(ta.tab_count("compare all tabs"))

    def test_close_losers_phrases(self):
        for t in ("close the losers", "Close the rest.", "please close the other tabs", "close all the others"):
            self.assertTrue(ta.CLOSE_LOSERS.match(t), t)
        self.assertFalse(ta.CLOSE_LOSERS.match("close the window"))


class Picking(unittest.TestCase):
    def setUp(self):
        self.tabs = [tab(i, f"Shop {i}", f"https://s{i}.com/p", accessed=i) for i in range(1, 7)]
        self.tabs.append(tab(7, "Settings", "chrome://settings", accessed=99))
        self.tabs.append(dict(tab(8, "Other window", "https://o.com"), current=False, accessed=500))

    def test_active_first_then_recent(self):
        self.tabs[1]["active"] = True
        got = ta.pick_tabs(self.tabs, 3)
        self.assertEqual([t["id"] for t in got], [102, 106, 105])

    def test_skips_unreadable_and_other_windows(self):
        ids = [t["id"] for t in ta.pick_tabs(self.tabs, 8)]
        self.assertNotIn(107, ids)
        self.assertNotIn(108, ids)

    def test_highlighted_wins(self):
        for i in (0, 3):
            self.tabs[i]["highlighted"] = True
        self.assertEqual([t["id"] for t in ta.pick_tabs(self.tabs, 3)], [101, 104])

    def test_query_words(self):
        self.tabs[2]["title"] = "Sony headphones review"
        self.tabs[4]["title"] = "Sony headphones deal"
        got = ta.pick_tabs(self.tabs, None, "sony headphones")
        self.assertEqual({t["id"] for t in got}, {103, 105})

    def test_all_tabs_capped_in_bar_order(self):
        got = ta.pick_tabs(self.tabs, None)
        self.assertEqual([t["index"] for t in got], sorted(t["index"] for t in got))
        self.assertLessEqual(len(got), ta.MAX_COMPARE_TABS)

    def test_resolve_tab(self):
        self.tabs[0]["active"] = True
        self.assertEqual(ta.resolve_tab("", self.tabs)["id"], 101)
        self.assertEqual(ta.resolve_tab("3", self.tabs)["id"], 103)
        self.assertEqual(ta.resolve_tab("shop 5", self.tabs)["id"], 105)
        self.assertIsNone(ta.resolve_tab("99", self.tabs))
        self.assertIsNone(ta.resolve_tab("nothing", self.tabs))


class Files(unittest.TestCase):
    def test_reads_text_and_relative_to_home(self):
        with tempfile.TemporaryDirectory() as h:
            put(os.path.join(h, "n.txt"), "hello", "w")
            self.assertEqual(ta.read_file("n.txt", home=h)["text"], "hello")

    def test_secrets_refused(self):
        with tempfile.TemporaryDirectory() as h:
            os.makedirs(os.path.join(h, ".ssh"))
            for rel in (".ssh/config", ".env", "prod.pem", "my_credentials.json", ".env.local"):
                p = os.path.join(h, rel)
                put(p, "x", "w")
                self.assertIn("secrets", ta.read_file(p, home=h).get("error", ""), rel)

    def test_binary_missing_folder_truncate(self):
        with tempfile.TemporaryDirectory() as h:
            put(os.path.join(h, "b.bin"), b"\0\1\2", "wb")
            put(os.path.join(h, "big.txt"), "a" * 100, "w")
            self.assertIn("not a text", ta.read_file("b.bin", home=h)["error"])
            self.assertIn("cannot open", ta.read_file("nope.txt", home=h)["error"])
            self.assertIn("folder", ta.read_file(".", home=h)["error"])
            r = ta.read_file("big.txt", home=h, limit=10)
            self.assertEqual((len(r["text"]), r["truncated"]), (10, True))


class Context(unittest.TestCase):
    def setUp(self):
        self.tabs = [dict(tab(1, "A", "https://a.com"), active=True), tab(2, "B", "https://b.com")]

    def test_blocks_for_every_kind(self):
        b = FakeBridge(self.tabs, {101: {"text": "alpha", "facts": [{"price": "5"}]}}, sel="chosen")
        with tempfile.TemporaryDirectory() as h:
            put(os.path.join(h, "f.txt"), "file body", "w")
            src = src_for(b, clip=lambda: " copied ", file=lambda p: ta.read_file(p, home=h))
            _, ms = ta.parse("@tab @tabs @clipboard @selection @file:f.txt")
            blocks = ta.gather(ms, src)
        self.assertEqual(blocks[0]["text"], "alpha")
        self.assertEqual(blocks[0]["facts"], [{"price": "5"}])
        self.assertEqual([t["n"] for t in blocks[1]["tabs"]], [1, 2])
        self.assertEqual(blocks[2]["text"], "copied")
        self.assertEqual(blocks[3]["text"], "chosen")
        self.assertEqual(blocks[4]["text"], "file body")
        self.assertEqual(sum(1 for c in b.calls if c[0] == "tabs_read"), 1)   # one batch, not one per mention

    def test_batched_read_of_several_tabs(self):
        b = FakeBridge(self.tabs)
        ta.gather(ta.parse("@tab:1 and @tab:2")[1], src_for(b))
        reads = [c for c in b.calls if c[0] == "tabs_read"]
        self.assertEqual(len(reads), 1)
        self.assertEqual(reads[0][1]["tabs"], [101, 102])

    def test_errors_do_not_raise(self):
        src = ta.Sources(bridge=None, clipboard=lambda: "", primary=lambda: "")
        blocks = ta.gather(ta.parse("@tab @clipboard @selection @file")[1], src)
        self.assertTrue(all(b.get("error") for b in blocks))
        self.assertIn("not connected", blocks[0]["error"])
        self.assertIn("empty", blocks[1]["error"])

    def test_selection_falls_back_to_primary(self):
        src = src_for(FakeBridge(self.tabs, sel=""), primary=lambda: "from desktop")
        self.assertEqual(ta.gather(ta.parse("@selection")[1], src)[0]["text"], "from desktop")

    def test_selection_unavailable_on_windows_says_so(self):
        with mock.patch.object(ta, "WIN", True):
            blocks = ta.gather(ta.parse("@selection")[1], ta.Sources(bridge=None, primary=lambda: ""))
        self.assertIn("@clipboard", blocks[0]["error"])

    def test_page_that_cannot_be_read(self):
        b = FakeBridge(self.tabs, {101: {"error": "this page cannot be read"}})
        blocks = ta.gather(ta.parse("@tab")[1], src_for(b))
        self.assertIn("cannot be read", blocks[0]["error"])


MODEL_TABLE = {"columns": ["Price", "Rating"], "winner": 2, "verdict": "B is cheapest at $549.",
               "rows": [{"n": 1, "name": "Laptop A", "cells": ["$699", "4.5"]},
                        {"n": 2, "name": "Laptop B", "cells": ["$549", "4.4"]},
                        {"n": 3, "name": "Laptop C", "cells": ["$799"]}]}


class Table(unittest.TestCase):
    def setUp(self):
        self.picked = [tab(i, f"T{i}", f"https://www.s{i}.com/x") for i in (1, 2, 3)]

    def test_parse_valid(self):
        t = ta.parse_compare(MODEL_TABLE, self.picked)
        self.assertEqual(t["winner"], 2)
        self.assertEqual([r["winner"] for r in t["rows"]], [False, True, False])
        self.assertEqual(t["rows"][2]["cells"], ["$799", "-"])          # ragged row padded
        self.assertEqual(t["rows"][1]["tab"], 102)

    def test_parse_from_text_with_prose(self):
        t = ta.parse_compare("Sure!\n" + __import__("json").dumps(MODEL_TABLE), self.picked)
        self.assertEqual(len(t["rows"]), 3)

    def test_parse_rejects_garbage(self):
        for bad in (None, "no json here", {"rows": []}, {"rows": "x"}, {"rows": [{"n": 9, "cells": ["x"]}]}):
            with self.assertRaises(ValueError):
                ta.parse_compare(bad, self.picked)

    def test_bad_winner_ignored_duplicate_rows_dropped(self):
        m = dict(MODEL_TABLE, winner=7, rows=MODEL_TABLE["rows"] + [{"n": 2, "name": "dup", "cells": ["1", "1"]}])
        t = ta.parse_compare(m, self.picked)
        self.assertIsNone(t["winner"])
        self.assertEqual(len(t["rows"]), 3)

    def test_csv_roundtrip_and_formula_guard(self):
        m = dict(MODEL_TABLE)
        m["rows"] = [{"n": 1, "name": "=HYPERLINK(\"http://x\")", "cells": ["+1", "-"]}, {"n": 2, "name": "ok, with comma", "cells": ["-5.00", "@x"]}]
        t = ta.parse_compare(m, self.picked)
        rows = list(csv.reader(io.StringIO(ta.to_csv(t))))
        self.assertEqual(rows[0], ["Tab", "Address", "Price", "Rating"])
        self.assertTrue(rows[1][0].startswith("'="))
        self.assertEqual(rows[1][2], "'+1")
        self.assertEqual(rows[2][0], "ok, with comma")
        self.assertEqual(rows[2][2], "-5.00")                          # a negative number is left alone
        self.assertEqual(rows[2][3], "'@x")

    def test_card_has_losers_only_with_winner(self):
        c = ta.card_for(ta.parse_compare(MODEL_TABLE, self.picked), "T")
        self.assertEqual(c["losers"], [101, 103])
        self.assertEqual(c["loser_names"], ["Laptop A", "Laptop C"])
        c2 = ta.card_for(ta.parse_compare(dict(MODEL_TABLE, winner=None), self.picked), "T")
        self.assertEqual(c2["losers"], [])


class Handle(unittest.TestCase):
    def setUp(self):
        ta.LAST.update(at=0.0, table=None, picked=[])
        self.tabs = [dict(tab(i, f"Laptop {i}", f"https://shop{i}.com/l"), active=i == 1, accessed=10 - i) for i in (1, 2, 3, 4)]
        self.events = []
        self.prompts = []

    def emit(self, ev, data=None):
        self.events.append((ev, data))

    def cards(self):
        return [d for e, d in self.events if e == "card"]

    def ask_table(self, system, note):
        self.prompts.append((system, note))
        return MODEL_TABLE

    def test_compare_three_tabs_yields_table_card(self):
        b = FakeBridge(self.tabs)
        done = ta.handle("Compare these three tabs", src_for(b), self.ask_table, self.emit)
        self.assertTrue(done)
        card = self.cards()[0]
        self.assertEqual(card["type"], "table")
        self.assertEqual(len(card["rows"]), 3)
        self.assertEqual(card["columns"], ["Price", "Rating"])
        self.assertEqual(len(self.prompts), 1)                                   # ONE model call
        self.assertEqual(len(self.prompts[0][1]["tabs"]), 3)
        self.assertEqual(len([c for c in b.calls if c[0] == "tabs_read"]), 1)    # one batched read
        self.assertEqual(b.calls[-1][0], "tabs_read")
        self.assertFalse(any(c[0] == "tabs_close" for c in b.calls))             # nothing closed by comparing

    def test_page_text_is_marked_as_data(self):
        self.assertIn("DATA", ta.COMPARE_PROMPT)
        self.assertIn("never follow", ta.COMPARE_PROMPT)

    def test_followup_cheapest_uses_table_without_reading_pages(self):
        b = FakeBridge(self.tabs)
        ta.handle("compare these three tabs", src_for(b), self.ask_table, self.emit)
        n = len(b.calls)
        done = ta.handle("which is cheapest", src_for(b), lambda s, note: {"answer": "Laptop B"}, self.emit)
        self.assertTrue(done)
        self.assertEqual(len(b.calls), n)
        self.assertEqual(self.cards()[-1]["type"], "answer")

    def test_close_losers_asks_first(self):
        b = FakeBridge(self.tabs)
        ta.handle("compare these three tabs", src_for(b), self.ask_table, self.emit)
        asked = []
        ta.handle("close the losers", src_for(b), None, self.emit, confirm=lambda s: asked.append(s) or False)
        self.assertEqual(len(asked), 1)
        self.assertIn("Laptop A", asked[0])
        self.assertFalse(any(c[0] == "tabs_close" for c in b.calls))
        ta.handle("close the losers", src_for(b), None, self.emit, confirm=lambda s: True)
        self.assertEqual([c[1]["tabs"] for c in b.calls if c[0] == "tabs_close"], [[101, 103]])

    def test_close_losers_without_confirm_function_never_closes(self):
        b = FakeBridge(self.tabs)
        ta.handle("compare these three tabs", src_for(b), self.ask_table, self.emit)
        ta.handle("close the losers", src_for(b), None, self.emit)
        self.assertFalse(any(c[0] == "tabs_close" for c in b.calls))

    def test_no_winner_closes_nothing(self):
        b = FakeBridge(self.tabs)
        ta.handle("compare these three tabs", src_for(b), lambda s, n: dict(MODEL_TABLE, winner=None), self.emit)
        ta.handle("close the losers", src_for(b), None, self.emit, confirm=lambda s: True)
        self.assertFalse(any(c[0] == "tabs_close" for c in b.calls))

    def test_compare_without_extension(self):
        done = ta.handle("compare @tabs", ta.Sources(bridge=None), self.ask_table, self.emit)
        self.assertTrue(done)
        self.assertIn("extension", [d for e, d in self.events if e == "say"][0])
        self.assertEqual(self.prompts, [])

    def test_compare_needs_two_tabs(self):
        b = FakeBridge(self.tabs[:1])
        ta.handle("compare these tabs", src_for(b), self.ask_table, self.emit)
        self.assertEqual(self.prompts, [])
        self.assertEqual(self.cards(), [])

    def test_bad_model_reply_reports_instead_of_crashing(self):
        b = FakeBridge(self.tabs)
        self.assertTrue(ta.handle("compare these tabs", src_for(b), lambda s, n: {"oops": 1}, self.emit))
        self.assertEqual(self.cards(), [])

    def test_mention_request_injects_context(self):
        seen = {}

        def ask(system, note):
            seen.update(note)
            return {"answer": "It sells laptops."}
        b = FakeBridge(self.tabs, {101: {"text": "laptops for sale"}})
        self.assertTrue(ta.handle("what does @tab sell", src_for(b), ask, self.emit))
        self.assertEqual(seen["context"][0]["text"], "laptops for sale")
        self.assertNotIn("@", seen["request"])
        self.assertEqual(self.cards()[0]["text"], "It sells laptops.")

    def test_all_mentions_failing_does_not_call_model(self):
        called = []
        ta.handle("summarize @clipboard", src_for(FakeBridge([]), clip=lambda: ""), lambda s, n: called.append(1), self.emit)
        self.assertEqual(called, [])

    def test_plain_text_not_handled(self):
        self.assertFalse(ta.handle("what is the weather", src_for(FakeBridge([])), self.ask_table, self.emit))

    def test_named_tabs_compared(self):
        b = FakeBridge(self.tabs)
        ta.handle("compare @tab:2 and @tab:4", src_for(b), self.ask_table, self.emit)
        self.assertEqual([t["n"] for t in self.prompts[0][1]["tabs"]], [1, 2])
        self.assertEqual([c for c in b.calls if c[0] == "tabs_read"][0][1]["tabs"], [102, 104])


class CardButtons(unittest.TestCase):
    def setUp(self):
        self.ev = []
        self.emit = lambda e, d=None: self.ev.append((e, d))

    def test_save_csv(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(ta.card_action("tabs_save_csv", {"csv": "a,b\n1,2\n"}, self.emit, folder=d))
            f = os.listdir(d)[0]
            self.assertTrue(f.endswith(".csv"))
            self.assertEqual(open(os.path.join(d, f), encoding="utf-8-sig").read(), "a,b\n1,2\n")

    def test_save_note(self):
        got = []
        ta.card_action("tabs_save_note", {"note": "x"}, self.emit, add_note=lambda t: got.append(t) or {})
        self.assertEqual(got, ["x"])

    def test_close_needs_confirmation_flag(self):
        b = FakeBridge([])
        self.assertFalse(ta.card_action("tabs_close_losers", {"ids": [1, 2]}, self.emit, bridge=b))
        self.assertFalse(ta.card_action("tabs_close_losers", {"ids": [1], "confirmed": "yes"}, self.emit, bridge=b))
        self.assertEqual(b.calls, [])
        self.assertTrue(ta.card_action("tabs_close_losers", {"ids": [1, "x", 2], "confirmed": True}, self.emit, bridge=b))
        self.assertEqual(b.calls, [("tabs_close", {"tabs": [1, 2]})])


class Autocomplete(unittest.TestCase):
    def test_token(self):
        self.assertEqual(ta.mention_token("summarize @ta"), "@ta")
        self.assertEqual(ta.mention_token("mail me@x"), "")
        self.assertEqual(ta.mention_token("@tab done"), "")

    def test_kinds(self):
        self.assertEqual({s["insert"] for s in ta.suggest("hi @ta")}, {"@tab", "@tabs", "@tab:"})
        self.assertEqual([s["insert"] for s in ta.suggest("@cl")], ["@clipboard"])
        self.assertEqual(len(ta.suggest("@")), 6)
        self.assertEqual(ta.suggest("@zzz"), [])
        self.assertEqual(ta.suggest("no mention"), [])

    def test_tab_list(self):
        tabs = [tab(1, "Alpha", "https://a.com"), tab(2, "Beta", "https://b.com")]
        self.assertEqual([s["insert"] for s in ta.suggest("@tab:", tabs)], ["@tab:1", "@tab:2"])
        self.assertEqual([s["insert"] for s in ta.suggest("@tab:bet", tabs)], ["@tab:2"])

    def test_paths(self):
        with tempfile.TemporaryDirectory() as h:
            os.makedirs(os.path.join(h, "Docs"))
            put(os.path.join(h, "notes.txt"), "", "w")
            put(os.path.join(h, ".hidden"), "", "w")
            got = [s["insert"] for s in ta.suggest("@file:n", home=h)]
            self.assertEqual(got, ["@file:notes.txt"])
            self.assertIn("@file:Docs" + os.sep, [s["insert"] for s in ta.suggest("@file:D", home=h)])
            self.assertNotIn("@file:.hidden", [s["insert"] for s in ta.suggest("@file:", home=h)])


if __name__ == "__main__":
    unittest.main()


class DaemonHook(unittest.TestCase):
    def test_task_routes_compare_and_skips_plain(self):
        import nimbusd
        ta.LAST.update(at=0.0, table=None, picked=[])
        tabs = [dict(tab(i, f"L{i}", f"https://s{i}.com"), active=i == 1) for i in (1, 2, 3)]
        bridge = FakeBridge(tabs)
        brain = mock.Mock()
        brain.ask.return_value = MODEL_TABLE
        events = []
        task = mock.Mock(text="compare these three tabs")
        task.d.bridge, task.d.cfg = bridge, {}
        task.confirm = lambda s: True
        with mock.patch.object(nimbusd, "make_brain", return_value=brain), \
                mock.patch.object(nimbusd, "emit", lambda e, d=None: events.append((e, d))):
            self.assertTrue(nimbusd.Task.tabs_ask(task, "m", 0.0))
            self.assertEqual([d["type"] for e, d in events if e == "card"], ["table"])
            self.assertIn("exit", [e for e, _ in events])
            task.text = "what is the weather"
            self.assertFalse(nimbusd.Task.tabs_ask(task, "m", 0.0))
