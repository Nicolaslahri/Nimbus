import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import stat
import tempfile
import time
import unittest
from unittest import mock

import journal
import quick
from tests.winpaths import assert_mode  # noqa: E402


def rd(p):
    with open(p) as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)
        for name, val in (("PATH", os.path.join(self.root, "state", "journal.json")),
                          ("HOME", os.path.join(self.root, "home")),
                          ("STATE", os.path.join(self.root, "state"))):
            p = mock.patch.object(journal, name, val)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(journal, "trash_dir", lambda: os.path.join(self.root, "trash"))
        p.start()
        self.addCleanup(p.stop)
        os.makedirs(journal.HOME)
        self.work = os.path.join(self.root, "work")
        os.makedirs(self.work)

    def make(self, name, text="x"):
        p = os.path.join(self.work, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p


class Files(Base):
    def test_move_and_undo(self):
        a = self.make("a.txt", "hello")
        dst = journal.move(a, os.path.join(self.work, "sub"))  # a missing folder name means a new path, not "into"
        self.assertTrue(os.path.exists(dst) and not os.path.exists(a))
        r = journal.undo_last()
        self.assertTrue(r["ok"], r)
        self.assertEqual(rd(a), "hello")
        self.assertFalse(os.path.exists(dst))

    def test_move_into_folder(self):
        a = self.make("a.txt")
        os.makedirs(os.path.join(self.work, "docs"))
        dst = journal.move(a, os.path.join(self.work, "docs"))
        self.assertEqual(dst, os.path.join(self.work, "docs", "a.txt"))
        self.assertEqual(journal.entries()[-1]["action"], "move")

    def test_rename_and_undo(self):
        a = self.make("old.txt", "data")
        new = journal.rename(a, "new.txt")
        self.assertEqual(journal.entries()[-1]["action"], "rename")
        self.assertTrue(os.path.exists(new))
        self.assertTrue(journal.undo_last()["ok"])
        self.assertTrue(os.path.exists(a) and not os.path.exists(new))

    def test_rename_rejects_paths(self):
        a = self.make("a.txt")
        with self.assertRaises(ValueError):
            journal.rename(a, "../evil.txt")

    def test_move_never_overwrites(self):
        a, b = self.make("a.txt", "A"), self.make("b.txt", "B")
        with self.assertRaises(FileExistsError):
            journal.move(a, b)
        self.assertEqual(rd(b), "B")
        self.assertEqual(journal.entries(), [])

    def test_undo_refuses_when_original_spot_is_taken(self):
        a = self.make("a.txt", "A")
        dst = journal.move(a, os.path.join(self.work, "b.txt"))
        self.make("a.txt", "NEW")
        r = journal.undo_last()
        self.assertFalse(r["ok"])
        self.assertEqual(rd(a), "NEW")
        self.assertTrue(os.path.exists(dst))
        self.assertFalse(journal.entries()[-1]["undone"])

    def test_trash_and_restore(self):
        a = self.make("gone.txt", "precious")
        dest = journal.trash(a)
        self.assertFalse(os.path.exists(a))
        self.assertEqual(rd(dest), "precious")
        self.assertIn("trash", dest)
        r = journal.undo_last()
        self.assertTrue(r["ok"], r)
        self.assertEqual(rd(a), "precious")

    def test_trash_keeps_a_freedesktop_info_file(self):
        if journal.WIN or journal.MAC:
            self.skipTest("freedesktop trash is Linux only")
        a = self.make("my file.txt")
        dest = journal.trash(a)
        info = os.path.join(self.root, "trash", "info", os.path.basename(dest) + ".trashinfo")
        text = rd(info)
        self.assertIn("[Trash Info]", text)
        self.assertIn("my%20file.txt", text)
        journal.undo_last()
        self.assertFalse(os.path.exists(info))

    def test_trash_name_collisions_do_not_overwrite(self):
        a = self.make("d/x.txt", "one")
        d1 = journal.trash(a)
        b = self.make("d/x.txt", "two")
        d2 = journal.trash(b)
        self.assertNotEqual(d1, d2)
        self.assertEqual((rd(d1), rd(d2)), ("one", "two"))

    def test_restore_does_not_clobber_a_new_file(self):
        a = self.make("x.txt", "old")
        journal.trash(a)
        self.make("x.txt", "new")
        r = journal.undo_last()
        self.assertTrue(r["ok"])
        self.assertEqual(rd(a), "new")
        self.assertEqual(rd(os.path.join(self.work, "x (restored).txt")), "old")

    def test_trash_folder(self):
        self.make("proj/a.txt", "1")
        self.make("proj/sub/b.txt", "2")
        p = os.path.join(self.work, "proj")
        journal.trash(p)
        self.assertFalse(os.path.exists(p))
        self.assertTrue(journal.undo_last()["ok"])
        self.assertEqual(rd(os.path.join(p, "sub", "b.txt")), "2")

    def test_trash_refuses_home_and_root(self):
        for p in (journal.HOME, os.sep, self.root):
            with self.assertRaises(PermissionError, msg=p):
                journal.trash(p)

    def test_trash_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            journal.trash(os.path.join(self.work, "nope"))

    def test_undo_when_file_vanished_reports_instead_of_raising(self):
        a = self.make("a.txt")
        dst = journal.move(a, os.path.join(self.work, "b.txt"))
        os.remove(dst)
        r = journal.undo_last()
        self.assertFalse(r["ok"])
        self.assertIn("no longer", r["say"])


class Tasks(Base):
    def test_task_groups_and_undoes_in_reverse(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        with journal.task("tidy up"):
            n1 = journal.rename(a, "a2.txt")
            journal.move(n1, os.path.join(self.work, "a3.txt"))  # the same file moved twice: order matters
            journal.trash(b)
        other = self.make("c.txt")
        journal.rename(other, "c2.txt")  # a different, later task
        ts = journal.tasks()
        self.assertEqual([len(t["entries"]) for t in ts], [1, 3])
        self.assertEqual(ts[1]["label"], "tidy up")
        r = journal.undo_task(ts[1]["id"])
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["done"]), 3)
        self.assertTrue(os.path.exists(a) and os.path.exists(b))
        self.assertTrue(os.path.exists(os.path.join(self.work, "c2.txt")))  # the later task is untouched

    def test_undo_last_task_picks_latest_with_something_left(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        with journal.task("one"):
            journal.rename(a, "a2.txt")
        with journal.task("two"):
            journal.rename(b, "b2.txt")
        self.assertTrue(journal.undo_task()["ok"])
        self.assertTrue(os.path.exists(b))
        self.assertTrue(journal.undo_task()["ok"])  # next call goes to the one before
        self.assertTrue(os.path.exists(a))
        self.assertFalse(journal.undo_task()["ok"])

    def test_undo_that_is_one_change_not_the_task(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        with journal.task("two files"):
            journal.rename(a, "a2.txt")
            journal.rename(b, "b2.txt")
        self.assertTrue(journal.undo_last()["ok"])
        self.assertTrue(os.path.exists(b) and os.path.exists(os.path.join(self.work, "a2.txt")))

    def test_undo_twice_is_harmless(self):
        a = self.make("a.txt")
        journal.rename(a, "z.txt")
        eid = journal.entries()[-1]["id"]
        self.assertTrue(journal.undo_entry(eid)["ok"])
        self.assertFalse(journal.undo_entry(eid)["ok"])
        self.assertTrue(os.path.exists(a))

    def test_nested_task_joins_outer(self):
        with journal.task("outer") as t1:
            with journal.task("inner") as t2:
                self.assertEqual(t1, t2)
        self.assertIsNone(journal.current_task())

    def test_partial_failure_is_reported(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        with journal.task("t"):
            n1 = journal.rename(a, "a2.txt")
            journal.rename(b, "b2.txt")
        os.remove(n1)
        r = journal.undo_task()
        self.assertTrue(r["ok"])
        self.assertEqual((len(r["done"]), len(r["failed"])), (1, 1))
        self.assertIn("could not be undone", r["say"])


class Storage(Base):
    def test_persists_as_json_and_is_private(self):
        journal.record("note", {"x": 1}, "something")
        data = json.loads(rd(journal.PATH))
        self.assertEqual(data["entries"][0]["action"], "note")
        if os.name == "posix":
            assert_mode(self, journal.PATH, 0o600)

    def test_entries_expire_after_14_days(self):
        old = journal.record("move", {"src": "a", "dst": "b"}, "old")
        items = journal._load()
        items[0]["t"] = time.time() - 15 * 86400
        journal._save(items)
        new = journal.record("move", {"src": "c", "dst": "d"}, "new")
        ids = [e["id"] for e in journal.entries()]
        self.assertEqual(ids, [new])
        self.assertNotIn(old, ids)
        self.assertEqual([e["id"] for e in journal._load()], [new])  # gone from disk too

    def test_thirteen_days_still_there(self):
        journal.record("move", {"src": "a", "dst": "b"}, "x")
        items = journal._load()
        items[0]["t"] = time.time() - 13 * 86400
        journal._save(items)
        self.assertEqual(len(journal.entries()), 1)

    def test_corrupt_file_is_ignored(self):
        os.makedirs(os.path.dirname(journal.PATH))
        with open(journal.PATH, "w") as f:
            f.write("{not json")
        self.assertEqual(journal.entries(), [])
        self.assertIsNotNone(journal.record("move", {}, "ok"))

    def test_record_never_raises(self):
        with mock.patch.object(journal, "_save", side_effect=OSError("disk full")):
            self.assertIsNone(journal.record("move", {}, "x"))

    def test_unknown_action_cannot_be_undone(self):
        eid = journal.record("mystery", {}, "?")
        r = journal.undo_entry(eid)
        self.assertFalse(r["ok"])

    def test_custom_undoer(self):
        seen = []
        journal.register("thing", lambda u: seen.append(u) or "reverted thing")
        self.addCleanup(journal.UNDOERS.pop, "thing")
        journal.record("thing", {"k": 1}, "did a thing")
        self.assertEqual(journal.undo_last()["say"], "reverted thing")
        self.assertEqual(seen, [{"k": 1}])


class Settings(Base):
    def test_clipboard_roundtrip(self):
        with mock.patch.object(journal, "clipboard_get", return_value="before text"), \
             mock.patch.object(journal, "clipboard_set", return_value=True) as cs:
            journal.note_clipboard_change()
            self.assertTrue(journal.undo_last()["ok"])
        cs.assert_called_once_with("before text")

    def test_clipboard_without_a_tool_is_not_journaled(self):
        with mock.patch.object(journal, "clipboard_get", return_value=None):
            self.assertIsNone(journal.note_clipboard_change())
        self.assertEqual(journal.entries(), [])

    def test_volume_roundtrip(self):
        with mock.patch.object(journal, "volume_get", return_value=(35, True)), \
             mock.patch.object(journal, "volume_set") as vs:
            journal.note_volume_change()
            r = journal.undo_last()
        self.assertTrue(r["ok"])
        vs.assert_called_once_with(35, True)

    def test_brightness_roundtrip(self):
        with mock.patch.object(journal, "brightness_get", return_value=60), \
             mock.patch.object(journal, "brightness_set") as bs:
            journal.note_brightness_change()
            self.assertTrue(journal.undo_last()["ok"])
        bs.assert_called_once_with(60)

    def test_volume_adapter_parses_wpctl(self):
        with mock.patch.object(journal, "WIN", False), mock.patch.object(journal, "MAC", False), \
             mock.patch.object(journal, "_run", return_value="Volume: 0.45 [MUTED]"):
            self.assertEqual(journal.volume_get(), (45, True))

    def test_brightness_adapter_parses_brightnessctl(self):
        with mock.patch.object(journal, "WIN", False), mock.patch.object(journal, "MAC", False), \
             mock.patch.object(journal, "_have", return_value=True), \
             mock.patch.object(journal, "_run", return_value="intel_backlight,backlight,4800,50%,9600"):
            self.assertEqual(journal.brightness_get(), 50)

    def test_window_move_roundtrip(self):
        state = {"address": "0xabc", "workspace": "2", "fullscreen": 0, "title": "t", "cls": "firefox"}
        with mock.patch.object(journal, "hypr_window", return_value=state), \
             mock.patch.object(journal, "hypr_dispatch") as hd:
            journal.note_window_change("move")
            self.assertTrue(journal.undo_last()["ok"])
        self.assertIn('workspace="2"', hd.call_args[0][0])
        self.assertIn("0xabc", hd.call_args[0][0])

    def test_window_mode_roundtrip(self):
        before = {"address": "0xabc", "workspace": "1", "fullscreen": 0, "title": "t", "cls": "kitty"}
        now = dict(before, fullscreen=2)
        calls = [before]
        with mock.patch.object(journal, "hypr_window", side_effect=lambda a="": calls[0]), \
             mock.patch.object(journal, "hypr_dispatch") as hd:
            journal.note_window_change("mode")
            calls[0] = now
            self.assertTrue(journal.undo_last()["ok"])
        self.assertTrue(any("fullscreen" in c[0][0] for c in hd.call_args_list))

    def test_no_hyprland_means_nothing_recorded(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            self.assertIsNone(journal.note_window_change("move"))


class VoiceAndCard(Base):
    def test_phrases(self):
        a = self.make("a.txt")
        journal.rename(a, "b.txt")
        for phrase, scope in (("undo that", "last"), ("Nimbus, undo", "last"), ("undo the last change", "last"),
                              ("undo the last task", "task"), ("undo everything you just did", "task")):
            m = quick.match(phrase)
            self.assertIsNotNone(m, phrase)
            self.assertEqual(m[1], {"do": "undo", "scope": scope}, phrase)
        self.assertEqual(quick.match("what did you change")[1], {"do": "journal"})

    def test_bare_undo_is_ctrl_z_when_nothing_changed(self):
        self.assertIsNone(quick.match("undo that"))
        self.assertIsNone(quick.match("undo"))
        self.assertEqual(quick.match("undo the last task")[1]["scope"], "task")

    def test_quick_run_undoes_by_voice_and_emits_card(self):
        a = self.make("a.txt")
        with journal.task("t"):
            journal.rename(a, "b.txt")
        out = []
        say = quick.run({"do": "undo", "scope": "task"}, lambda k, v: out.append((k, v)))
        self.assertTrue(os.path.exists(a))
        self.assertIn("Put a.txt back", say)
        card = next(v for k, v in out if k == "card")
        self.assertEqual(card["type"], "journal")
        self.assertTrue(card["items"][0]["undone"])

    def test_quick_run_nothing_to_undo(self):
        out = []
        self.assertEqual(quick.run({"do": "undo", "scope": "last"}, lambda k, v: out.append((k, v))), "Nothing to undo")

    def test_quick_command_changes_are_one_task(self):
        with mock.patch.object(journal, "brightness_get", return_value=70), \
             mock.patch.object(quick, "set_brightness", return_value="Brightness 20%"):
            quick.run({"do": "brightness", "arg": "20%"}, lambda *a: None)
        e = journal.entries()[-1]
        self.assertEqual((e["action"], e["label"]), ("brightness", "Brightness"))

    def test_card_shape_and_buttons(self):
        a, b = self.make("a.txt"), self.make("b.txt")
        with journal.task("tidy"):
            journal.rename(a, "a2.txt")
            journal.rename(b, "b2.txt")
        tid = journal.tasks()[0]["id"]
        c = journal.card(tid)
        self.assertEqual((c["type"], c["title"], c["can_undo_all"]), ("journal", "tidy", True))
        self.assertEqual(len(c["items"]), 2)
        out = []
        self.assertTrue(journal.card_action("journal_undo", c["items"][0]["id"], lambda k, v: out.append((k, v))))
        self.assertEqual(sum(1 for r in out[-1][1]["items"] if r["undone"]), 1)
        self.assertTrue(journal.card_action("journal_undo_task", tid, lambda k, v: out.append((k, v))))
        self.assertTrue(os.path.exists(a) and os.path.exists(b))
        self.assertFalse(journal.card_action("copy", "x", lambda *a: None))

    def test_quick_card_action_routes_to_journal(self):
        a = self.make("a.txt")
        journal.rename(a, "b.txt")
        eid = journal.entries()[-1]["id"]
        quick.card_action("journal_undo", eid, lambda *a: None)
        self.assertTrue(os.path.exists(a))


if __name__ == "__main__":
    unittest.main()
