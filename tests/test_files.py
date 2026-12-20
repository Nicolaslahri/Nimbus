import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import os
import tempfile
import time
import unittest
from unittest import mock

import filefinder as ff


def touch(path, data=b"x", age_s=0, now=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    t = (now or time.time()) - age_s
    os.utime(path, (t, t))
    return path


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.realpath(self.tmp.name)
        self.dl = os.path.join(self.home, "Downloads")
        os.makedirs(self.dl)
        os.makedirs(os.path.join(self.home, "Pictures"))
        state = os.path.join(self.home, "state")
        trash = os.path.join(self.home, "trash")
        self.patches = [mock.patch.object(ff, "HOME", self.home), mock.patch.object(ff, "STATE", state),
                        mock.patch.object(ff, "INDEX_FILE", os.path.join(state, "i.json")),
                        mock.patch.object(ff, "UNDO_FILE", os.path.join(state, "u.json")),
                        mock.patch.object(ff, "_trash_dir", lambda: trash),
                        mock.patch.object(ff, "roots", lambda: [self.dl, os.path.join(self.home, "Pictures")]),
                        mock.patch.object(ff, "_index", {"dirs": {}, "t": {}}), mock.patch.object(ff, "_loaded", False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        ff.LAST = []  # the list of the last search must not leak into other test modules
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class Parse(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 19, 15, 30)  # a Saturday

    def test_pdf_yesterday(self):
        q = ff.parse("find the pdf I downloaded yesterday", self.NOW)
        self.assertEqual(q.exts, {"pdf"})
        self.assertEqual(q.folders, ["Downloads"])
        self.assertEqual(dt.datetime.fromtimestamp(q.since), dt.datetime(2026, 12, 18))
        self.assertEqual(dt.datetime.fromtimestamp(q.until), dt.datetime(2026, 12, 19))
        self.assertEqual(q.words, [])

    def test_last_screenshot_opens_one(self):
        q = ff.parse("open my last screenshot", self.NOW)
        self.assertEqual((q.verb, q.count, q.kind), ("open", 1, "screenshot"))

    def test_invoice_from_amazon(self):
        q = ff.parse("where is the invoice from Amazon", self.NOW)
        self.assertEqual(q.words, ["invoice", "amazon"])
        self.assertIsNone(q.exts)

    def test_last_week_window(self):
        q = ff.parse("list my pdfs from last week", self.NOW)
        self.assertEqual(dt.datetime.fromtimestamp(q.since), dt.datetime(2026, 12, 7))
        self.assertEqual(dt.datetime.fromtimestamp(q.until), dt.datetime(2026, 12, 14))

    def test_relative_spans(self):
        q = ff.parse("find files from the last 3 days", self.NOW)
        self.assertAlmostEqual(q.since, self.NOW.timestamp() - 3 * 86400, delta=1)
        q = ff.parse("find the file from 2 days ago", self.NOW)
        self.assertEqual(dt.datetime.fromtimestamp(q.since), dt.datetime(2026, 12, 17))
        q = ff.parse("find the pdf from tuesday", self.NOW)
        self.assertEqual(dt.datetime.fromtimestamp(q.since), dt.datetime(2026, 12, 15))

    def test_count_and_reveal(self):
        self.assertEqual(ff.parse("open the latest 3 videos", self.NOW).count, 3)
        self.assertEqual(ff.parse("reveal the invoice from amazon in the folder", self.NOW).verb, "reveal")

    def test_what_did_i_download(self):
        q = ff.parse("what did I download today", self.NOW)
        self.assertEqual(q.folders, ["Downloads"])
        self.assertEqual(dt.datetime.fromtimestamp(q.since), dt.datetime(2026, 12, 19))

    def test_leaves_other_requests_alone(self):
        for t in ["find recipes on youtube", "find chrome", "open spotify", "what is the weather today", "what's a pdf",
                  "open my downloads folder", "open documents", "show me the weather", "find a window", "open the file manager",
                  "play lo-fi", "what is the capital of france", "where is the mail app"]:
            self.assertIsNone(ff.parse(t, self.NOW), t)

    def test_match_tidy_and_undo(self):
        self.assertEqual(ff.match("clean up my Downloads")[1], {"do": "files", "op": "tidy", "folder": "Downloads"})
        self.assertEqual(ff.match("tidy up the desktop")[1]["folder"], "Desktop")
        self.assertEqual(ff.match("undo the cleanup")[1]["op"], "undo")
        self.assertIsNone(ff.match("clean up the kitchen"))


class Finding(Env):
    def test_search_by_kind_time_and_name(self):
        now = time.time()
        touch(os.path.join(self.dl, "Amazon Invoice 123.pdf"), age_s=5, now=now)  # seconds, not an hour: "from today" must hold just after midnight
        touch(os.path.join(self.dl, "old.pdf"), age_s=5 * 86400, now=now)
        touch(os.path.join(self.dl, "notes.txt"), age_s=60, now=now)
        touch(os.path.join(self.home, "Pictures", "Screenshot_2026-12-19.png"), age_s=30, now=now)
        touch(os.path.join(self.home, "Pictures", "holiday.png"), age_s=10, now=now)
        q = ff.parse("where is the invoice from Amazon")
        self.assertEqual([os.path.basename(h["path"]) for h in ff.search(q)], ["Amazon Invoice 123.pdf"])
        q = ff.parse("open my last screenshot")
        self.assertEqual([os.path.basename(h["path"]) for h in ff.search(q)], ["Screenshot_2026-12-19.png"])
        q = ff.parse("find the pdf from today")
        self.assertEqual([os.path.basename(h["path"]) for h in ff.search(q)], ["Amazon Invoice 123.pdf"])
        q = ff.parse("list my pdfs")
        self.assertEqual([os.path.basename(h["path"]) for h in ff.search(q)], ["Amazon Invoice 123.pdf", "old.pdf"])

    def test_index_is_incremental_and_cached(self):
        for i in range(5):
            touch(os.path.join(self.dl, f"sub{i}", "a.txt"))
        s1 = ff.refresh()
        self.assertGreaterEqual(s1["scanned"], 6)
        s2 = ff.refresh()
        self.assertEqual(s2["scanned"], 0)
        self.assertGreaterEqual(s2["reused"], 6)
        touch(os.path.join(self.dl, "sub0", "b.txt"))  # changes sub0's mtime only
        os.utime(os.path.join(self.dl, "sub0"), (time.time() + 5, time.time() + 5))
        self.assertEqual(ff.refresh()["scanned"], 1)
        self.assertTrue(os.path.exists(ff.INDEX_FILE))

    def test_partial_and_hidden_files_are_not_indexed(self):
        touch(os.path.join(self.dl, "x.pdf.crdownload"))
        touch(os.path.join(self.dl, ".hidden.pdf"))
        touch(os.path.join(self.dl, "real.pdf"))
        self.assertEqual([os.path.basename(h["path"]) for h in ff.search(ff.parse("list my pdfs"))], ["real.pdf"])

    def test_run_find_opens_single_and_lists_many(self):
        touch(os.path.join(self.dl, "a.pdf"), age_s=100)
        touch(os.path.join(self.dl, "b.pdf"), age_s=50)
        events = []
        emit = lambda ev, d=None: events.append((ev, d))  # noqa: E731
        with mock.patch.object(ff, "open_path") as op:
            ff.run({"op": "find", "text": "open my last pdf"}, emit, lambda s: True)
            op.assert_called_once()
            self.assertTrue(op.call_args[0][0].endswith("b.pdf"))
            ff.run({"op": "find", "text": "find my pdfs"}, emit, lambda s: True)
            self.assertEqual(op.call_count, 1)  # a list opens nothing
            self.assertEqual(events[-2][1]["type"], "notes")
            self.assertEqual(len(events[-2][1]["items"]), 2)
            ff.run({"op": "nth", "n": 2}, emit, None)
            self.assertTrue(op.call_args[0][0].endswith("a.pdf"))

    def test_run_nothing_found(self):
        events = []
        ff.run({"op": "find", "text": "find the pdf from yesterday"}, lambda ev, d=None: events.append((ev, d)), None)
        self.assertEqual(events[0][1]["title"], "No files found")


class Tidy(Env):
    def make(self):
        old = 90 * 86400
        touch(os.path.join(self.dl, "report.pdf"), b"r", 3600)
        touch(os.path.join(self.dl, "pic.png"), b"p", 3600)
        touch(os.path.join(self.dl, "pic (1).png"), b"p", 3500)         # a duplicate of pic.png
        touch(os.path.join(self.dl, "setup.exe"), b"s", old)          # old installer
        touch(os.path.join(self.dl, "fresh.exe"), b"f2", 3600)        # recent installer: kept, filed
        touch(os.path.join(self.dl, "weird.xyz"), b"w", 3600)         # unknown type: left
        touch(os.path.join(self.dl, "busy.zip"), b"z", 5)            # touched just now: left
        touch(os.path.join(self.dl, "part.mp4.crdownload"), b"c", 3600)
        touch(os.path.join(self.dl, "Documents", "report.pdf"), b"other", 3600)  # name clash in the target
        return ff.plan_tidy(self.dl)

    def test_plan(self):
        plan = self.make()
        moves = {os.path.basename(s): d for s, d in plan["moves"]}
        self.assertEqual(os.path.dirname(moves["pic.png"]), os.path.join(self.dl, "Images"))
        self.assertEqual(os.path.dirname(moves["fresh.exe"]), os.path.join(self.dl, "Installers"))
        self.assertEqual(os.path.basename(moves["report.pdf"]), "report (2).pdf")  # never overwrites
        trashed = {os.path.basename(p): why for p, why in plan["trash"]}
        self.assertEqual(set(trashed), {"pic (1).png", "setup.exe"})
        self.assertIn("same as pic.png", trashed["pic (1).png"])
        self.assertNotIn("weird.xyz", moves)
        self.assertNotIn("busy.zip", moves)
        self.assertEqual(plan["left"], 1)

    def test_plan_changes_nothing(self):
        self.make()
        snap = sorted(os.listdir(self.dl))
        ff.plan_tidy(self.dl)
        self.assertEqual(sorted(os.listdir(self.dl)), snap)
        self.assertTrue(os.path.exists(os.path.join(self.dl, "pic (1).png")))

    def test_declined_changes_nothing(self):
        self.make()
        snap = sorted(os.listdir(self.dl))
        asked = []
        events = []
        ff.run({"op": "tidy", "folder": "Downloads"}, lambda ev, d=None: events.append((ev, d)), lambda s: asked.append(s) or False)
        self.assertEqual(len(asked), 2)  # moves and trash are asked separately
        self.assertEqual(sorted(os.listdir(self.dl)), snap)
        self.assertTrue(os.path.exists(os.path.join(self.dl, "setup.exe")))
        self.assertFalse(os.path.exists(ff.UNDO_FILE))

    def test_moves_yes_trash_no(self):
        self.make()
        answers = iter([True, False])
        ff.run({"op": "tidy", "folder": "Downloads"}, lambda *a: None, lambda s: next(answers))
        self.assertTrue(os.path.exists(os.path.join(self.dl, "Images", "pic.png")))
        self.assertTrue(os.path.exists(os.path.join(self.dl, "setup.exe")))     # still there
        self.assertTrue(os.path.exists(os.path.join(self.dl, "pic (1).png")))

    def test_confirmed_run_and_undo(self):
        self.make()
        ff.run({"op": "tidy", "folder": "Downloads"}, lambda *a: None, lambda s: True)
        self.assertTrue(os.path.exists(os.path.join(self.dl, "Images", "pic.png")))
        self.assertTrue(os.path.exists(os.path.join(self.dl, "Documents", "report (2).pdf")))
        self.assertFalse(os.path.exists(os.path.join(self.dl, "setup.exe")))
        trash = os.path.join(self.home, "trash")
        self.assertTrue(os.path.exists(os.path.join(trash, "files", "setup.exe")))   # trashed, not deleted
        self.assertTrue(os.path.exists(os.path.join(trash, "info", "setup.exe.trashinfo")))
        self.assertTrue(os.path.exists(os.path.join(self.dl, "weird.xyz")))
        ff.run({"op": "undo"}, lambda *a: None, None)
        self.assertTrue(os.path.exists(os.path.join(self.dl, "pic.png")))
        self.assertTrue(os.path.exists(os.path.join(self.dl, "setup.exe")))
        self.assertTrue(os.path.exists(os.path.join(self.dl, "pic (1).png")))
        self.assertFalse(os.path.exists(os.path.join(self.dl, "Images")))             # emptied folder removed
        self.assertTrue(os.path.exists(os.path.join(self.dl, "Documents", "report.pdf")))  # the user's own file untouched

    def test_already_tidy(self):
        events = []
        ff.run({"op": "tidy", "folder": "Downloads"}, lambda ev, d=None: events.append((ev, d)), lambda s: self.fail("asked"))
        self.assertEqual(events[0][1]["title"], "Nothing to tidy")

    def test_nothing_to_undo(self):
        with self.assertRaises(RuntimeError):
            ff.undo_last()


class Wiring(unittest.TestCase):
    def test_fast_path_routes_files(self):
        import nimbusd
        bridge = mock.Mock(up=False)
        say, acts = nimbusd.fast_path("find the pdf I downloaded yesterday", bridge)
        self.assertEqual(acts[0]["do"], "files")
        say, acts = nimbusd.fast_path("clean up my downloads", bridge)
        self.assertEqual(acts[0], {"do": "files", "op": "tidy", "folder": "Downloads"})
        # older instant commands still win where they should
        got = nimbusd.fast_path("open my downloads folder", bridge)
        self.assertTrue(got is None or got[1][0]["do"] != "files")


if __name__ == "__main__":
    unittest.main()
