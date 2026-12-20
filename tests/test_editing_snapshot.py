"""Snapshot skill: dedupe, index persistence, restore, fuzzy labels, phrases, backup paths, node host tests (no Premiere needed)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import snapshot as S  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere as _FakePremiere, make_timeline  # noqa: E402


class FakePremiere(_FakePremiere):
    safety = True       # this module tests the group safety net (snapshots, fingerprints, repeat memory), so keep it on


class FakeProject:
    """Answers the nimbusSnapshot* calls like snapshot.jsx does (recorded response shapes)."""

    def __init__(self, tl=None, fail_take=False):
        self.fp = FakePremiere(tl or make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)]]))
        self.snaps, self.n, self.fail_take, self.deleted = [], 0, fail_take, []
        self.fp.on("nimbusSnapshotTake", self._take).on("nimbusSnapshotList", self._list)
        self.fp.on("nimbusSnapshotRestore", self._restore).on("nimbusSnapshotPrune", self._prune).on("nimbusSnapshotDelete", self._delete)

    def _take(self, a):
        if self.fail_take:
            import premiere
            raise premiere.PremiereError("Premiere refused to clone the sequence")
        self.n += 1
        row = {"id": f"S{self.n}", "name": f"SNAP 10{self.n:04d} {a['label']} | Sequence 01", "label": a["label"], "time": f"10{self.n:04d}",
               "origName": "Sequence 01", "archived": False, "order": self.n, "clips": 3}
        self.snaps.append(row)
        pruned = []
        live = [s for s in self.snaps if not s["archived"]]
        for s in live[:max(0, len(live) - a.get("keep", 0))]:
            s["archived"] = True
            pruned.append(s["id"])
        backup = {"ok": True, "path": "D:\\Edits\\Nimbus Backups\\Show_x.prproj", "error": ""} if a.get("bulk") else None
        return {"id": row["id"], "name": row["name"], "label": a["label"], "origId": "seq-1", "origName": "Sequence 01", "clips": 3, "inBin": True,
                "backup": backup, "pruned": pruned, "problems": [], "projectPath": "D:\\Edits\\Show.prproj", "ms": 40}

    def _list(self, a):
        return {"snapshots": [dict(s) for s in self.snaps], "activeId": "seq-1", "projectPath": "D:\\Edits\\Show.prproj"}

    def _restore(self, a):
        if not any(s["id"] == a["id"] for s in self.snaps):
            import premiere
            raise premiere.PremiereError("Snapshot not found (was it deleted?)")
        return {"id": "R1", "snapshotId": a["id"], "name": "Sequence 01", "previousId": a.get("originalId"),
                "previousName": "Sequence 01 (before restore 101010)", "clips": 3, "verified": True, "problems": []}

    def _prune(self, a):
        live = [s for s in self.snaps if not s["archived"]]
        old = live[:max(0, len(live) - a["keep"])]
        for s in old:
            s["archived"] = True
        return {"moved": [s["id"] for s in old], "count": len(old), "deleted": 0}

    def _delete(self, a):
        ids = json.loads(a["idsJson"])
        self.deleted += ids
        self.snaps = [s for s in self.snaps if s["id"] not in ids]
        return {"deleted": ids, "skipped": []}

    def ctx(self, **kw):
        return self.fp.context(**kw)

    def edit(self):
        """The timeline changes (what an operation does)."""
        self.n_edits = getattr(self, "n_edits", 0) + 1
        self.fp.timeline["tracks"]["audio"][0]["clips"].append({"name": f"e{self.n_edits}", "start": 0, "end": 1, "inPoint": 0, "outPoint": 1})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"HOME": self.tmp.name, "USERPROFILE": self.tmp.name})
        self.env.start()
        S._MEM.update(path=None, mtime=None, entries=[])
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.env.stop)


class Pure(unittest.TestCase):
    def test_backup_path_windows_and_posix(self):
        self.assertEqual(S.backup_path("D:\\Edits\\Show.prproj", "20261220-101500"), "D:\\Edits\\Nimbus Backups\\Show_20261220-101500.prproj")
        self.assertEqual(S.backup_path("/home/n/Show.PRPROJ", "20261220-101500"), "/home/n/Nimbus Backups/Show_20261220-101500.prproj")
        self.assertEqual(S.backup_path("\\\\nas\\share\\proj\\A B.prproj", "s"), "\\\\nas\\share\\proj\\Nimbus Backups\\A B_s.prproj")
        self.assertEqual(S.backup_path("C:/Users/me/My Edit.prproj", "s"), "C:/Users/me/Nimbus Backups/My Edit_s.prproj")
        self.assertEqual(S.backup_path("Show.prproj", "s"), "Nimbus Backups/Show_s.prproj")

    def test_backup_path_native_windows_parts(self):
        if os.name != "nt":
            self.skipTest("Windows only")
        out = S.backup_path("D:\\Edits\\Show.prproj", "20261220-101500")
        self.assertEqual(os.path.basename(out), "Show_20261220-101500.prproj")
        self.assertEqual(os.path.basename(os.path.dirname(out)), "Nimbus Backups")
        self.assertEqual(os.path.splitdrive(out)[0], "D:")
        self.assertEqual(os.path.normpath(os.path.dirname(os.path.dirname(out))), "D:\\Edits")

    def test_clean_label(self):
        self.assertEqual(S.clean_label("  Remove | silence\n now  "), "Remove silence now")
        self.assertEqual(S.clean_label(""), "snapshot")
        self.assertLessEqual(len(S.clean_label("x" * 200)), 60)

    def test_fuzzy_label(self):
        rows = [{"id": "3", "label": "Fade out"}, {"id": "2", "label": "Remove silences"}, {"id": "1", "label": "Rough cut"}]
        self.assertEqual(S.pick_by_label(rows, "the silence cut")["id"], "2")
        self.assertEqual(S.pick_by_label(rows, "rough cut")["id"], "1")
        self.assertEqual(S.pick_by_label(rows, "fading out")["id"], "3")
        self.assertIsNone(S.pick_by_label(rows, "banana smoothie"))


class Ensure(Base):
    def test_dedupe_two_groups_no_change_one_clone(self):
        p = FakeProject()
        ctx = p.ctx()
        with ctx.group("Cut silence"):
            pass
        with ctx.group("Fade"):
            pass
        takes = [c for c in p.fp.calls if c[0] == "nimbusSnapshotTake"]
        self.assertEqual(len(takes), 1)
        self.assertEqual(len(p.snaps), 1)

    def test_changed_timeline_takes_new_snapshot(self):
        p = FakeProject()
        a = S.ensure(p.ctx(), "one")
        p.edit()
        b = S.ensure(p.ctx(), "two")
        self.assertNotEqual(a, b)
        self.assertEqual(len(p.snaps), 2)

    def test_ensure_is_one_bridge_call_and_label_cleaned(self):
        p = FakeProject()
        S.ensure(p.ctx(), "Cut | silence")
        calls = [c[0] for c in p.fp.calls if c[0].startswith("nimbusSnapshot")]
        self.assertEqual(calls, ["nimbusSnapshotTake"])
        self.assertEqual(p.fp.calls[-1][1]["label"], "Cut silence")
        self.assertEqual(p.fp.calls[-1][1]["keep"], 20)

    def test_never_raises_into_caller(self):
        p = FakeProject(fail_take=True)
        self.assertIsNone(S.ensure(p.ctx(), "x"))
        with p.ctx().group("Edit") as g:            # the edit still runs
            g.steps += 1
        bad = FakePremiere()
        bad.timeline = None
        self.assertIsNone(S.ensure(bad.context(), "x"))

    def test_bulk_makes_backup_and_redoes_when_missing(self):
        p = FakeProject()
        ctx = p.ctx()
        a = S.ensure(ctx, "plain")
        b = S.ensure(ctx, "bulk", bulk=True)           # same timeline but no backup yet: takes one with a backup
        self.assertNotEqual(a, b)
        self.assertTrue(p.fp.calls[-1][1]["bulk"])
        c = S.ensure(ctx, "bulk again", bulk=True)     # already backed up: deduped
        self.assertEqual(b, c)

    def test_index_survives_restart(self):
        p = FakeProject()
        a = S.ensure(p.ctx(), "keep me")
        path = S.index_path()
        self.assertTrue(path.startswith(self.tmp.name))
        data = json.load(open(path, encoding='utf-8'))
        e = data["snapshots"][0]
        for k in ("id", "sequence_id", "name", "label", "time", "fingerprint"):
            self.assertIn(k, e)
        S._MEM.update(path=None, mtime=None, entries=[])          # "restart"
        p2 = FakeProject()
        p2.snaps = [dict(s) for s in p.snaps]
        p2.n = p.n
        self.assertEqual(S.ensure(p2.ctx(), "again"), a)          # deduped from the file alone
        self.assertEqual([c for c in p2.fp.calls if c[0] == "nimbusSnapshotTake"], [])
        self.assertEqual(S.list_snapshots(p2.ctx())[0]["fingerprint"], e["fingerprint"])

    def test_corrupt_index_is_ignored(self):
        os.makedirs(os.path.dirname(S.index_path()), exist_ok=True)
        open(S.index_path(), "w").write("{not json")
        p = FakeProject()
        self.assertTrue(S.ensure(p.ctx(), "x"))

    def test_keep_archives_old_ones_in_the_index(self):
        p = FakeProject()
        for i in range(3):
            p.edit()
            S.ensure(p.ctx(), f"s{i}")
        with mock.patch.object(S, "KEEP_DEFAULT", 2):
            p.edit()
            S.ensure(p.ctx(), "s3")
        arch = [e for e in json.load(open(S.index_path(), encoding="utf-8"))["snapshots"] if e.get("archived")]
        self.assertTrue(arch)


class Restore(Base):
    def setUp(self):
        super().setUp()
        self.p = FakeProject()
        for lab in ("Rough cut", "Remove silences", "Fade out"):
            self.p.edit()
            S.ensure(self.p.ctx(), lab)

    def test_restore_newest_by_default(self):
        msg = S.restore(self.p.ctx())
        call = [c for c in self.p.fp.calls if c[0] == "nimbusSnapshotRestore"][0]
        self.assertEqual(call[1]["id"], "S3")
        self.assertEqual(call[1]["originalId"], "seq-1")
        self.assertIn("Fade out", msg)
        self.assertIn("before restore", msg)
        self.assertIn("verified", msg)

    def test_restore_never_deletes(self):
        S.restore(self.p.ctx(), "S1")
        self.assertEqual(len(self.p.snaps), 3)
        self.assertEqual(self.p.deleted, [])
        self.assertFalse([c for c in self.p.fp.calls if c[0] == "nimbusSnapshotDelete"])
        self.assertEqual(len(S.list_snapshots(self.p.ctx())), 3)        # still restorable again

    def test_restore_by_id_label_and_errors(self):
        self.assertIn("Rough cut", S.restore(self.p.ctx(), snapshot_id="S1"))
        self.assertIn("Remove silences", S.restore(self.p.ctx(), label="the silence cut"))
        with self.assertRaises(SkillError):
            S.restore(self.p.ctx(), snapshot_id="S99")
        with self.assertRaises(SkillError) as e:
            S.restore(self.p.ctx(), label="banana smoothie")
        self.assertIn("Fade out", str(e.exception))
        empty = FakeProject()
        with self.assertRaises(SkillError):
            S.restore(empty.ctx())

    def test_list_newest_first_and_prunes_dead_index_entries(self):
        rows = S.list_snapshots(self.p.ctx())
        self.assertEqual([r["label"] for r in rows], ["Fade out", "Remove silences", "Rough cut"])
        self.p.snaps = self.p.snaps[:2]                                  # the user deleted one in Premiere
        self.assertEqual(len(S.list_snapshots(self.p.ctx())), 2)
        self.assertEqual(len(json.load(open(S.index_path(), encoding="utf-8"))["snapshots"]), 2)


class Phrases(Base):
    def setUp(self):
        super().setUp()
        self.p = FakeProject()

    def say(self, text, approved=False):
        got = match(text)
        self.assertIsNotNone(got, text)
        return got[0].name, run_command(got[0], got[1], ctx=self.p.ctx(text=text, approved=approved))

    def test_take_variants(self):
        n, out = self.say("take a snapshot")
        self.assertEqual(n, "snapshot_take")
        self.assertIn("saved", out)
        self.assertEqual(self.p.snaps[0]["label"], "manual")
        n, out = self.say("snapshot this as before color")
        self.assertEqual((n, self.p.snaps[1]["label"]), ("snapshot_take_labelled", "before color"))
        n, out = self.say("take a full snapshot")
        self.assertIn("backed up", out)
        self.assertTrue([c for c in self.p.fp.calls if c[0] == "nimbusSnapshotTake"][-1][1]["bulk"])

    def test_explicit_take_always_clones(self):
        self.say("take a snapshot")
        self.say("take a snapshot")
        self.assertEqual(len(self.p.snaps), 2)

    def test_restore_phrases(self):
        S.ensure(self.p.ctx(), "Remove silences")
        self.p.edit()
        S.ensure(self.p.ctx(), "Fade out")
        for text, want in (("restore the last snapshot", "S2"), ("restore snapshot", "S2"), ("restore the snapshot before the silence cut", "S1"),
                           ("go back to the snapshot called remove silences", "S1"), ("restore snapshot remove silences", "S1")):
            self.p.fp.calls.clear()
            n, out = self.say(text)
            call = [c for c in self.p.fp.calls if c[0] == "nimbusSnapshotRestore"][0]
            self.assertEqual(call[1]["id"], want, text)

    def test_list_and_prune(self):
        self.say("take a snapshot")
        n, out = self.say("list snapshots")
        self.assertEqual(n, "snapshot_list")
        self.assertIn("manual", out)
        n, out = self.say("clean up old snapshots")
        self.assertEqual(n, "snapshot_prune")
        self.assertIn("Nothing to clean up", out)
        self.assertEqual(self.p.deleted, [])

    def test_delete_all_needs_approval(self):
        self.say("take a snapshot")
        with self.assertRaises(NeedsApproval) as e:
            self.say("delete all snapshots")
        self.assertIn("1 snapshot", e.exception.summary)
        self.assertEqual(self.p.deleted, [])
        n, out = self.say("delete all snapshots", approved=True)
        self.assertEqual(self.p.deleted, ["S1"])
        self.assertIn("Deleted 1", out)

    def test_prune_moves_not_deletes(self):
        for i in range(4):
            self.p.edit()
            S.ensure(self.p.ctx(), f"s{i}")
        out = S.prune(self.p.ctx(), 2)
        self.assertIn("Moved 2", out)
        self.assertIn("Nothing was deleted", out)
        self.assertEqual(len(self.p.snaps), 4)


class Tools(Base):
    def test_registered_and_discoverable(self):
        self.assertNotIn("snapshot", editing.LOAD_ERRORS)
        for t in ("snapshot_take", "snapshot_restore", "snapshot_list", "snapshot_prune", "snapshot_delete_all"):
            self.assertIn(t, editing.TOOLS)
        hits = [h["name"] for h in editing.find_tools("restore a snapshot go back")]
        self.assertIn("snapshot_restore", hits)

    def test_tools_run(self):
        p = FakeProject()
        self.assertIn("saved", run_tool("snapshot_take", {"label": "t", "backup": True}, p.ctx()))
        r = run_tool("snapshot_list", {}, p.ctx())
        self.assertEqual(r["snapshots"][0]["label"], "t")
        self.assertIn("Restored", run_tool("snapshot_restore", {"label": "t"}, p.ctx()))

    def test_group_enter_takes_snapshot_via_core(self):
        p = FakeProject()
        with p.ctx().group("Trim"):
            pass
        self.assertEqual(len(p.snaps), 1)
        self.assertEqual(p.snaps[0]["label"], "Trim")


class JsxHost(unittest.TestCase):
    def test_node_host_tests(self):
        import shutil
        if not shutil.which("node"):
            self.skipTest("node not installed")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.run(["node", os.path.join(root, "tests", "editing_snapshot.cjs")], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
