import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import grants
from tests.winpaths import assert_mode, make_symlink  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.docs = self.home / "Documents"
        self.cfg = self.tmp / "cfg"
        for d in (self.docs, self.home / "secret", self.cfg):
            d.mkdir(parents=True)
        for p in (mock.patch.object(grants, "HOME", str(self.home)), mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}),
                  mock.patch.object(grants, "_user_dir", lambda name, fb: os.path.join(str(self.home), fb))):
            p.start()
            self.addCleanup(p.stop)
        t = mock.patch.object(grants, "_temp_roots", return_value=[])  # the tests live in /tmp themselves
        t.start()
        self.addCleanup(t.stop)
        (self.cfg / "grants.json").write_text(json.dumps({"folders": [str(self.docs)]}), encoding="utf-8")
        self.g = grants.Grants(dir=str(self.cfg))


class PathNormalisation(Base):
    def test_dotdot_cannot_climb_out(self):
        self.assertTrue(grants.inside(str(self.docs / "a" / ".." / "b.txt"), str(self.docs)))
        self.assertFalse(grants.inside(str(self.docs / ".." / "secret" / "k"), str(self.docs)))
        self.assertFalse(self.g.check(str(self.docs / ".." / "secret" / "k")).allow)

    def test_symlink_out_of_a_folder_is_outside(self):
        link = self.docs / "link"
        make_symlink(self.home / "secret", link)
        self.assertEqual(os.path.normcase(grants.norm(str(link / "k"))), os.path.normcase(str(self.home / "secret" / "k")))
        d = self.g.check(str(link / "k"), "write")
        self.assertFalse(d.allow)
        self.assertTrue(d.ask)

    def test_symlink_into_a_folder_is_inside(self):
        (self.docs / "real").mkdir()
        link = self.home / "shortcut"
        make_symlink(self.docs / "real", link)
        self.assertTrue(self.g.check(str(link / "f.txt")).allow)

    def test_sibling_with_same_prefix_is_outside(self):
        self.assertFalse(grants.inside(str(self.home / "Documents-old" / "x"), str(self.docs)))
        self.assertTrue(grants.inside(str(self.docs), str(self.docs)))

    def test_tilde_and_variables_and_relative(self):
        self.assertEqual(os.path.normcase(grants.norm("~/Documents/x")), os.path.normcase(str(self.docs / "x")))
        with mock.patch.dict(os.environ, {"WHERE": str(self.docs)}):
            self.assertEqual(os.path.normcase(grants.norm("$WHERE/y")), os.path.normcase(str(self.docs / "y")))
        self.assertEqual(os.path.normcase(grants.norm("z", base=str(self.docs))), os.path.normcase(str(self.docs / "z")))
        self.assertEqual(os.path.normcase(grants.norm("/a/b/../c")), os.path.normcase(os.path.realpath("/a/c")))

    def test_nonexistent_file_resolves_through_existing_parent_link(self):
        link = self.docs / "l2"
        make_symlink(self.home / "secret", link)
        self.assertEqual(os.path.normcase(grants.norm(str(link / "new" / "file"))), os.path.normcase(str(self.home / "secret" / "new" / "file")))


class Decisions(Base):
    def test_defaults_are_documents_downloads_desktop(self):
        names = [os.path.basename(p) for p in grants.default_folders()]
        self.assertEqual(sorted(n.lower() for n in names), ["desktop", "documents", "downloads"])
        fresh = grants.Grants(dir=str(self.tmp / "fresh"))
        self.assertEqual(sorted(os.path.basename(p).lower() for p in fresh.folders), ["desktop", "documents", "downloads"])

    def test_outside_asks_and_inside_passes(self):
        self.assertTrue(self.g.check(str(self.docs / "a.txt")).allow)
        d = self.g.check(str(self.home / "secret" / "a"))
        self.assertTrue(d.ask and not d.allow)

    def test_working_folder_is_allowed_for_that_task(self):
        w = self.home / "proj"
        w.mkdir()
        self.assertFalse(self.g.check(str(w / "a")).allow)
        self.assertTrue(self.g.check(str(w / "a"), working=str(w)).allow)

    @unittest.skipIf(os.name == "nt", "POSIX system paths (/usr/bin)")
    def test_system_files_readable_not_writable(self):
        self.assertTrue(self.g.check("/usr/bin/env", "read").allow)
        self.assertFalse(self.g.check("/usr/bin/env", "write").allow)

    def test_own_config_and_log_cannot_be_written(self):
        d = self.g.check(str(self.cfg / "activity.log"), "write")
        self.assertFalse(d.allow)
        self.assertFalse(d.ask)

    def test_files_switch_off_blocks_everything(self):
        self.g.set_capability("files", False)
        d = self.g.check(str(self.docs / "a"))
        self.assertFalse(d.allow or d.ask)

    def test_always_grant_persists_and_is_private(self):
        self.g.add_folder(str(self.home / "secret"), always=True)
        again = grants.Grants(dir=str(self.cfg))
        self.assertTrue(again.check(str(self.home / "secret" / "k")).allow)
        if os.name != "nt":
            assert_mode(self, self.cfg / "grants.json", 0o600)
        self.assertTrue(again.remove_folder(str(self.home / "secret")))
        self.assertFalse(again.check(str(self.home / "secret" / "k")).allow)

    def test_capability_switches_persist(self):
        self.g.set_capability("shell", False)
        self.assertFalse(grants.Grants(dir=str(self.cfg)).can("shell"))
        self.assertFalse(self.g.set_capability("nonsense", False))


class Commands(Base):
    def test_paths_in_a_command(self):
        got = grants.paths_in("cat ~/Documents/a.txt ../secret/k > /etc/hosts", base=str(self.docs))
        want = [str(self.docs / "a.txt"), str(self.home / "secret" / "k"), os.path.realpath("/etc/hosts")]
        if os.name == "nt":   # no /etc/hosts here, and paths compare case-insensitively
            self.assertEqual([os.path.normcase(p) for p in got[:2]], [os.path.normcase(p) for p in want[:2]])
        else:
            self.assertEqual(got, want)
        self.assertEqual(grants.paths_in("echo hi; ls -la"), [])

    def test_mode(self):
        self.assertEqual(grants.command_mode("cat a"), "read")
        self.assertEqual(grants.command_mode("echo x > a"), "write")
        self.assertEqual(grants.command_mode("mv a b"), "write")
        self.assertEqual(grants.command_mode("Remove-Item a"), "write")

    def test_permanent_delete_detection(self):
        for c in ("rm -rf ~/x", "rm a", "del C:\\x", "Remove-Item x -Recurse", "find . -name '*.o' -delete", "shred f"):
            self.assertTrue(grants.is_permanent_delete(c), c)
        for c in ("gio trash ~/x", "ls", "echo hello", "trash-put a", "git status", "cat farm.txt"):
            self.assertFalse(grants.is_permanent_delete(c), c)

    @unittest.skipIf(os.name == "nt", "freedesktop trash folder; Windows uses the Recycle Bin")
    def test_trash_moves_file_aside(self):
        f = self.home / "gone.txt"
        f.write_text("x", encoding="utf-8")
        with mock.patch.object(grants.shutil, "which", return_value=None), \
             mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.tmp / "share")}):
            dest = grants.trash(str(f))
        self.assertFalse(f.exists())
        self.assertTrue(Path(dest).exists())
        self.assertTrue((self.tmp / "share" / "Trash" / "info" / "gone.txt.trashinfo").exists())
        with self.assertRaises(FileNotFoundError):
            grants.trash(str(f))

    def test_working_folder_from_request(self):
        self.assertEqual(os.path.normcase(grants.working_from_text(f"tidy up {self.docs}")), os.path.normcase(str(self.docs)))
        self.assertEqual(os.path.normcase(grants.working_from_text("tidy up ~/Documents")), os.path.normcase(str(self.docs)))
        self.assertIsNone(grants.working_from_text("open spotify"))

    def test_instant_commands(self):
        self.assertEqual(grants.match("Nimbus, export the activity log")[1], {"do": "grants", "op": "export", "to": ""})
        self.assertEqual(grants.match("export activity log to ~/Documents/a.txt")[1]["to"], "~/Documents/a.txt")
        self.assertEqual(grants.match("show folder access")[1]["op"], "show")
        self.assertIsNone(grants.match("open spotify"))


class FakeTask:
    def __init__(self, g, answer=True, always=False, working=None, dry=False):
        self.d = mock.Mock(grants=g)
        self.answer, self.always, self.working, self.dry = answer, always, working, dry
        self.last_always = False
        self.asked = []

    def label(self, a):
        return a.get("do", "")

    def confirm(self, summary, always=None):
        self.asked.append((summary, always))
        self.last_always = bool(self.answer and always and self.always)
        return self.answer


class Enforce(Base):
    def run_cmd(self, task, cmd):
        return grants.enforce(task, {"do": "run", "cmd": cmd})

    def test_inside_goes_ahead_without_asking_and_is_logged(self):
        t = FakeTask(self.g)
        self.assertIsNone(self.run_cmd(t, f"cat {self.docs}/a.txt"))
        self.assertEqual(t.asked, [])
        kinds = [e[1] for e in self.g.log.entries()]
        self.assertEqual(kinds, ["read", "run"])

    def test_out_of_scope_blocked_when_user_says_no(self):
        t = FakeTask(self.g, answer=False)
        r = self.run_cmd(t, f"cat {self.home}/secret/k")
        self.assertTrue(r.startswith("FAILED"))
        self.assertEqual(len(t.asked), 1)
        self.assertEqual(self.g.log.entries()[-1][1], "blocked")
        self.assertFalse(self.g.check(str(self.home / "secret" / "k")).allow)

    def test_allow_once_does_not_grant(self):
        t = FakeTask(self.g, answer=True, always=False)
        self.assertIsNone(self.run_cmd(t, f"cat {self.home}/secret/k"))
        self.assertFalse(self.g.check(str(self.home / "secret" / "k")).allow)
        self.assertIn("grant", [e[1] for e in self.g.log.entries()])

    def test_always_adds_the_folder(self):
        t = FakeTask(self.g, answer=True, always=True)
        self.assertIsNone(self.run_cmd(t, f"cat {self.home}/secret/k"))
        self.assertTrue(self.g.check(str(self.home / "secret" / "k")).allow)
        t2 = FakeTask(self.g)
        self.assertIsNone(self.run_cmd(t2, f"cat {self.home}/secret/k"))
        self.assertEqual(t2.asked, [])

    def test_symlink_trick_is_still_asked(self):
        make_symlink(self.home / "secret", (self.docs / "l"))
        t = FakeTask(self.g, answer=False)
        self.assertTrue(self.run_cmd(t, f"cat {self.docs}/l/k").startswith("FAILED"))

    def test_permanent_delete_asks_even_inside_grants(self):
        t = FakeTask(self.g, answer=False)
        r = self.run_cmd(t, f"rm {self.docs}/a.txt")
        self.assertIn("trash", r)
        self.assertEqual(len(t.asked), 1)
        t = FakeTask(self.g, answer=True)
        self.assertIsNone(self.run_cmd(t, f"rm {self.docs}/a.txt"))
        self.assertIn("delete", [e[1] for e in self.g.log.entries()])

    def test_trash_command_does_not_need_delete_confirmation(self):
        t = FakeTask(self.g)
        self.assertIsNone(self.run_cmd(t, f"gio trash {self.docs}/a.txt"))
        self.assertEqual(t.asked, [])

    def test_switched_off_capability_blocks(self):
        self.g.set_capability("shell", False)
        t = FakeTask(self.g)
        r = self.run_cmd(t, "ls")
        self.assertIn("switched off", r)
        self.assertEqual(t.asked, [])
        self.g.set_capability("browser", False)
        self.assertIn("switched off", grants.enforce(t, {"do": "web_go", "url": "https://x.org"}))

    def test_protected_files_are_refused_not_asked(self):
        t = FakeTask(self.g)
        r = self.run_cmd(t, f"echo x > {self.cfg}/activity.log")
        self.assertIn("off limits", r)
        self.assertEqual(t.asked, [])

    def test_dry_run_neither_asks_nor_logs(self):
        t = FakeTask(self.g, dry=True)
        self.assertIn("would ask", self.run_cmd(t, f"cat {self.home}/secret/k"))
        self.assertIsNone(self.run_cmd(t, f"cat {self.docs}/a"))
        self.assertEqual(t.asked, [])
        self.assertEqual(self.g.log.entries(), [])

    def test_open_file_outside_asks_and_app_actions_are_logged(self):
        t = FakeTask(self.g, answer=False)
        self.assertTrue(grants.enforce(t, {"do": "open", "target": str(self.home / "secret" / "k.txt")}).startswith("FAILED"))
        t = FakeTask(self.g)
        self.assertIsNone(grants.enforce(t, {"do": "open", "target": "spotify"}))
        self.assertEqual(self.g.log.entries()[-1][1], "app")

    def test_no_grants_object_means_no_hook(self):
        self.assertIsNone(grants.enforce(mock.Mock(d=object()), {"do": "run", "cmd": "rm x"}))


class Log(Base):
    def test_chain_verifies_and_detects_edit_and_removal(self):
        for i in range(5):
            self.g.log.add("read", f"/f{i}")
        self.assertEqual(self.g.log.verify(), (True, 5, 0))
        path = self.g.log.path
        lines = open(path).read().splitlines()
        edited = lines[:]
        edited[2] = edited[2].replace("/f2", "/zz")
        open(path, "w").write("\n".join(edited) + "\n")
        self.assertEqual(self.g.log.verify(), (False, 2, 3))
        removed = lines[:1] + lines[2:]
        open(path, "w").write("\n".join(removed) + "\n")
        self.assertEqual(self.g.log.verify()[:1], (False,))
        open(path, "w").write("\n".join(lines) + "\n")
        self.assertTrue(self.g.log.verify()[0])

    def test_chain_continues_across_restarts_and_is_private(self):
        self.g.log.add("read", "/a")
        again = grants.ActivityLog(self.g.log.path)
        again.add("write", "/b")
        self.assertEqual(again.verify(), (True, 2, 0))
        if os.name != "nt":
            assert_mode(self, self.g.log.path, 0o600)

    def test_details_cannot_forge_lines(self):
        self.g.log.add("read", "/a\n2026-01-01 00:00:00\tread\t/forged\tdeadbeefdeadbeef")
        self.assertEqual(len(self.g.log.entries()), 1)
        self.assertTrue(self.g.log.verify()[0])

    def test_export_is_readable_and_reports_the_chain(self):
        self.g.log.add("read", str(self.docs / "a"))
        out = self.g.log.export(str(self.tmp / "out" / "log.txt"))
        text = Path(out).read_text(encoding="utf-8")
        self.assertIn("chain intact", text)
        self.assertIn(str(self.docs / "a"), text)
        lines = self.g.log.path
        open(lines, "a").write("2026\tread\t/x\t0000000000000000\n")
        text = Path(self.g.log.export(str(self.tmp / "out"))).read_text(encoding="utf-8")  # a folder: a dated file inside it
        self.assertIn("BROKEN", text)

    def test_export_command_only_inside_allowed_folders(self):
        say, card = grants.run_op(self.g, {"op": "export", "to": str(self.docs / "log.txt")})
        self.assertTrue((self.docs / "log.txt").exists())
        self.assertIn("intact", (self.docs / "log.txt").read_text(encoding="utf-8"))
        say, card = grants.run_op(self.g, {"op": "export", "to": str(self.home / "secret" / "log.txt")})
        self.assertIn("Not exported", say)
        self.assertFalse((self.home / "secret" / "log.txt").exists())

    def test_show_card(self):
        say, card = grants.run_op(self.g, {"op": "show"}, working=str(self.docs))
        self.assertEqual(card["type"], "grants")
        self.assertEqual(card["working"], str(self.docs))
        self.assertTrue(card["log"]["intact"])


class DaemonWiring(unittest.TestCase):
    def test_instant_command_reaches_the_grants_action(self):
        import nimbusd
        got = nimbusd.fast_path("show folder access", mock.Mock(up=False))
        self.assertEqual(got[1][0], {"do": "grants", "op": "show"})


if __name__ == "__main__":
    unittest.main()
