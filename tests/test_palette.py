import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import palette
import quick
from tests.winpaths import assert_mode  # noqa: E402


def make(tmp, **kw):
    store = palette.Store(os.path.join(tmp, "palette.json"))
    kw.setdefault("apps", lambda: [])
    kw.setdefault("files", lambda: [])
    kw.setdefault("recent", lambda: [])
    kw.setdefault("routines", lambda: [])
    p = palette.Palette(store, **kw)
    p.warm(2)
    return p


class _Bridge:
    up = False
    clients: list = []


def fast(text):
    import nimbusd
    return nimbusd.fast_path(text, _Bridge())


class Fuzzy(unittest.TestCase):
    def test_order_of_quality(self):
        exact = palette.fuzzy("firefox", "Firefox")
        prefix = palette.fuzzy("fire", "Firefox")
        word = palette.fuzzy("fox", "Mozilla Fox")
        sub = palette.fuzzy("ref", "Firefox")
        letters = palette.fuzzy("ffx", "Firefox")
        self.assertTrue(exact > prefix > word > sub > letters > 0)

    def test_no_match(self):
        self.assertIsNone(palette.fuzzy("zzz", "Firefox"))
        self.assertIsNone(palette.fuzzy("fire fox q", "Firefox"))

    def test_all_words_must_match_and_keywords_count(self):
        self.assertIsNotNone(palette.fuzzy("sound up", "Volume up", "louder sound audio"))
        self.assertLess(palette.fuzzy("sound", "Volume up", "louder sound audio"), palette.fuzzy("volume", "Volume up"))

    def test_scattered_letters_rejected(self):
        self.assertIsNone(palette.fuzzy("fx", "a very long title with f and then far away x"))


class Catalog(unittest.TestCase):
    def test_every_command_is_understood_by_quick(self):
        for title, text, icon, kw, kind in palette.CATALOG:
            if kind == "fill":
                self.assertTrue(text.endswith(" "), title)
            else:
                self.assertTrue(quick.match(text) or fast(text), f"{title}: {text!r}")

    def test_ids_unique(self):
        ids = [c[1] for c in palette.CATALOG]
        self.assertEqual(len(ids), len(set(ids)))


class Search(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_command_found_by_fuzzy_text(self):
        p = make(self.tmp.name)
        r = p.search("screen sho")
        self.assertEqual(r[0]["title"], "Screenshot")
        self.assertEqual(r[0]["text"], "take a screenshot")
        self.assertEqual(r[-1]["kind"], "ask")

    def test_typed_instant_command_first(self):
        p = make(self.tmp.name)
        r = p.search("2+2")
        self.assertEqual(r[0]["text"], "2+2")
        self.assertEqual(r[0]["kind"], "command")

    def test_apps_files_routines_widgets(self):
        p = make(self.tmp.name,
                 apps=lambda: [{"name": "Firefox", "keywords": "browser web", "target": "firefox"}],
                 files=lambda: ["/home/u/Documents/budget 2026.xlsx"],
                 routines=lambda: [{"name": "Morning", "steps": ["volume 30", "what's the weather"]}])
        kinds = {r["kind"]: r for r in p.search("firef")}
        self.assertEqual(kinds["app"]["title"], "Firefox")
        self.assertEqual(p.search("browser")[0]["title"], "Firefox")
        self.assertEqual(p.search("budget 2026")[0]["kind"], "file")  # bare "budget" is now the Budgets quick command
        self.assertEqual(p.search("morn")[0]["kind"], "routine")
        self.assertEqual(p.search("weather")[0]["kind"], "widget")
        self.assertEqual(len([r for r in p.search("weather") if r["kind"] != "ask"]), 1)  # no duplicate typed copy

    def test_files_not_listed_for_empty_query(self):
        p = make(self.tmp.name, files=lambda: ["/home/u/x.txt"])
        self.assertFalse([r for r in p.search("") if r["kind"] == "file"])

    def test_empty_query_shows_recent_then_defaults(self):
        p = make(self.tmp.name)
        self.assertTrue(p.search(""))
        item = {"id": "cmd:x", "kind": "command", "title": "Time", "text": "what time is it", "icon": "schedule"}
        p.store.record(item)
        first = p.search("")[0]
        self.assertEqual((first["kind"], first["text"]), ("recent", "what time is it"))

    def test_usage_boost(self):
        p = make(self.tmp.name)
        base = [r["id"] for r in p.search("vol")]
        up = next(i for i in p.last.values() if i["title"] == "Volume down")
        for _ in range(4):
            p.store.record(up)
        self.assertEqual(p.search("vol")[0]["title"], "Volume down")
        self.assertTrue(base)

    def test_limit_and_ask_last(self):
        p = make(self.tmp.name)
        r = p.search("o")
        self.assertLessEqual(len(r), palette.LIMIT)
        self.assertEqual(r[-1]["kind"], "ask")

    def test_results_hide_internals(self):
        p = make(self.tmp.name, apps=lambda: [{"name": "Firefox", "keywords": "", "target": "firefox"}])
        r = p.search("firefox")[0]
        self.assertNotIn("target", r)
        self.assertNotIn("path", r)


class Running(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.said = []
        self.emit = lambda ev, d: self.said.append((ev, d))

    def test_launches_only_known_apps(self):
        p = make(self.tmp.name, apps=lambda: [{"name": "Firefox", "keywords": "", "target": "firefox"}])
        p.search("firefox")
        with mock.patch.object(palette, "launch_app") as la:
            self.assertTrue(p.run_item("app:firefox", self.emit))
            la.assert_called_once_with("firefox")
            la.reset_mock()
            self.assertFalse(p.run_item("app:rm -rf", self.emit))  # not in the last results
            la.assert_not_called()

    def test_opens_file_that_exists(self):
        f = os.path.join(self.tmp.name, "note.txt")
        open(f, "w").close()
        p = make(self.tmp.name, files=lambda: [f])
        p.search("note")
        with mock.patch.object(palette, "open_file") as of:
            self.assertTrue(p.run_item("file:" + f, self.emit))
            of.assert_called_once_with(f)

    def test_missing_file_says_so(self):
        p = make(self.tmp.name, files=lambda: ["/nonexistent/zzz.txt"])
        p.search("zzz")
        with mock.patch.object(palette, "open_file") as of:
            self.assertFalse(p.run_item("file:/nonexistent/zzz.txt", self.emit))
            of.assert_not_called()

    def test_routine_runs_instant_steps(self):
        r = {"name": "Morning", "steps": ["what time is it", "what's the weather"]}
        p = make(self.tmp.name, routines=lambda: [r])
        ran = []
        with mock.patch.object(quick, "run", side_effect=lambda a, emit: ran.append(a["do"])):
            p.search("morning")
            p.run_item("routine:morning", self.emit)
        self.assertEqual(len(ran), 2)
        self.assertIn("2 steps done", self.said[-1][1])

    def test_routine_stops_at_ai_step_and_risky_step(self):
        for steps, word in ((["what time is it", "write my boss a poem about tuesday"], "assistant"),
                            (["shut down"], "ask")):
            said = []
            r = {"name": "R", "steps": steps}
            p = make(self.tmp.name, routines=lambda: [r])
            with mock.patch.object(quick, "run") as run:
                p.run_routine(r, lambda ev, d: said.append(d))
                if word == "ask":
                    run.assert_not_called()
            self.assertIn(word, said[-1])

    def test_stale_id(self):
        p = make(self.tmp.name)
        palette.PALETTE = p
        self.addCleanup(setattr, palette, "PALETTE", None)
        palette.on_run({"id": "app:gone"}, self.emit)
        self.assertIn("out of date", self.said[-1][1])

    def test_on_query_shape(self):
        palette.PALETTE = make(self.tmp.name)
        self.addCleanup(setattr, palette, "PALETTE", None)
        d = palette.on_query({"q": "time", "seq": 5})
        self.assertEqual((d["seq"], d["q"]), (5, "time"))
        json.dumps(d)


class Adapters(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    @unittest.skipIf(os.name == "nt", "freedesktop .desktop files")
    def test_linux_desktop_files(self):
        d = os.path.join(self.tmp.name, "applications")
        os.makedirs(d)
        open(os.path.join(d, "firefox.desktop"), "w").write("[Desktop Entry]\nType=Application\nName=Firefox\nKeywords=web;browser;\n")
        open(os.path.join(d, "hidden.desktop"), "w").write("[Desktop Entry]\nType=Application\nName=Hidden\nNoDisplay=true\n")
        with mock.patch.dict(os.environ, {"XDG_DATA_DIRS": self.tmp.name}), mock.patch.object(palette, "HOME", self.tmp.name):
            apps = palette.apps_linux()
        self.assertEqual([a["target"] for a in apps], ["firefox"])
        self.assertIn("browser", apps[0]["keywords"])

    def test_windows_start_menu_mocked(self):
        root = os.path.join(self.tmp.name, "Programs", "Notepad++")
        os.makedirs(root)
        for n in ("Notepad++.lnk", "Uninstall Notepad++.lnk", "Readme.url"):
            open(os.path.join(root, n), "w").close()
        apps = palette.apps_windows([os.path.join(self.tmp.name, "Programs")])
        self.assertEqual([a["name"] for a in apps], ["Notepad++"])
        with mock.patch.object(palette, "WIN", True), mock.patch.object(palette.os, "startfile", create=True) as sf:
            palette.launch_app(apps[0]["target"])
            sf.assert_called_once_with(apps[0]["target"])

    def test_windows_recent_shortcuts(self):
        for n in ("a.docx.lnk", "b.txt", "c.pdf.lnk"):
            open(os.path.join(self.tmp.name, n), "w").close()
        os.utime(os.path.join(self.tmp.name, "a.docx.lnk"), (1, 1))
        got = palette.recent_files_windows(self.tmp.name)
        self.assertEqual([os.path.basename(g) for g in got], ["c.pdf.lnk", "a.docx.lnk"])

    def test_mac_apps(self):
        os.makedirs(os.path.join(self.tmp.name, "Safari.app"))
        open(os.path.join(self.tmp.name, "notes.txt"), "w").close()
        self.assertEqual([a["name"] for a in palette.apps_macos([self.tmp.name])], ["Safari"])

    def test_linux_recent_xbel(self):
        f = os.path.join(self.tmp.name, "my doc.txt")
        open(f, "w").close()
        x = os.path.join(self.tmp.name, "r.xbel")
        import urllib.parse
        open(x, "w").write(f'<xbel><bookmark href="file://{urllib.parse.quote(f)}"/><bookmark href="file:///gone/x"/></xbel>')
        self.assertEqual(palette.recent_files_linux(x), [f])

    def test_scan_depth_and_hidden(self):
        os.makedirs(os.path.join(self.tmp.name, "a", "b", "c"))
        os.makedirs(os.path.join(self.tmp.name, ".hid"))
        for rel in ("top.txt", "a/mid.txt", "a/b/low.txt", "a/b/c/deep.txt", ".hid/x.txt", ".dot"):
            open(os.path.join(self.tmp.name, rel), "w").close()
        names = sorted(os.path.basename(p) for p in palette.scan_folders([self.tmp.name], depth=2))
        self.assertEqual(names, ["low.txt", "mid.txt", "top.txt"])

    def test_routines_file(self):
        p = os.path.join(self.tmp.name, "routines.json")
        json.dump({"routines": [{"name": "A", "steps": ["x", " "]}, {"name": "", "steps": ["y"]}, {"name": "B"}]}, open(p, "w"))
        self.assertEqual(palette.load_routines(p), [{"name": "A", "steps": ["x"]}])
        self.assertEqual(palette.load_routines(os.path.join(self.tmp.name, "none.json")), [])

    @unittest.skipIf(sys.platform.startswith("win"), "POSIX permissions")
    def test_store_private_and_reloads(self):
        path = os.path.join(self.tmp.name, "s", "palette.json")
        s = palette.Store(path)
        s.record({"id": "cmd:t", "kind": "command", "title": "T", "text": "t", "icon": "x"})
        assert_mode(self, path, 0o600)
        self.assertEqual(palette.Store(path).recents()[0]["text"], "t")


if __name__ == "__main__":
    unittest.main()


class RunnableFiles(unittest.TestCase):
    def test_programs_are_not_listed_or_opened(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        files = [os.path.join(tmp.name, n) for n in ("setup.exe", "run.sh", "notes.txt", "deploy.ps1")]
        for f in files:
            open(f, "w").close()
        p = make(tmp.name, files=lambda: files)
        self.assertEqual([i["title"] for i in p.search("notes") if i["kind"] == "file"], ["notes.txt"])
        for q in ("setup", "run.sh", "deploy"):
            self.assertEqual([i for i in p.search(q) if i["kind"] == "file"], [], q)
        p.last["file:" + files[0]] = {"id": "file:" + files[0], "kind": "file", "title": "setup.exe", "path": files[0], "text": ""}
        said = []
        with mock.patch.object(palette, "open_file") as of:
            self.assertFalse(p.run_item("file:" + files[0], lambda ev, d: said.append(d)))
            of.assert_not_called()
        self.assertTrue(palette.is_runnable("a.EXE") and not palette.is_runnable("a.pdf.lnk"))

    def test_routine_will_not_add_calendar_events(self):
        said = []
        p = make(tempfile.gettempdir())
        with mock.patch.object(quick, "run") as run:
            p.run_routine({"name": "R", "steps": ["add dentist to my calendar tomorrow at 3pm"]}, lambda ev, d: said.append(d))
            run.assert_not_called()
