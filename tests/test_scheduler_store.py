"""scheduler.store: persistence, atomicity, corruption recovery, limits, claim, multi-process."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from scheduler import model  # noqa: E402
from scheduler.model import Job, State, Trigger, ValidationError  # noqa: E402
from scheduler.store import JobStore, LimitError, StoreVersionError  # noqa: E402


def _rd(p):
    with open(p) as fh:
        return json.load(fh)


def _wr(p, d):
    with open(p, 'w') as fh:
        json.dump(d, fh)


def mk(i="a1", **kw):
    kw.setdefault("trigger", Trigger(at=2_000_000_000.0))
    return Job(id=i, name=kw.pop("name", "job " + i), request=kw.pop("request", "do " + i), tz="UTC", **kw)


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "jobs.json")
        self.now = 1_800_000_000.0
        self.store = JobStore(self.path, clock=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()


class BasicTests(StoreCase):
    def test_add_get_persist(self):
        self.store.add(mk("a1"))
        self.assertEqual(self.store.get("a1").name, "job a1")
        again = JobStore(self.path, clock=lambda: self.now)
        self.assertEqual([j.id for j in again.all()], ["a1"])

    def test_reads_are_copies(self):
        self.store.add(mk("a1"))
        j = self.store.get("a1")
        j.name = "changed"
        self.assertEqual(self.store.get("a1").name, "job a1")

    def test_duplicate_id(self):
        self.store.add(mk("a1"))
        with self.assertRaises(ValidationError):
            self.store.add(mk("a1"))

    def test_update_bumps_version(self):
        self.store.add(mk("a1"))
        v = self.store.get("a1").version
        j = self.store.update("a1", name="x")
        self.assertEqual((j.name, j.version), ("x", v + 1))
        self.assertIsNone(self.store.update("zz", name="x"))

    def test_update_unknown_field(self):
        self.store.add(mk("a1"))
        with self.assertRaises(AttributeError):
            self.store.update("a1", bogus=1)
        self.assertFalse(hasattr(self.store.get("a1"), "bogus"))

    def test_failed_mutation_rolls_back(self):
        self.store.add(mk("a1"))

        def boom(j):
            j.name = "half"
            raise RuntimeError("x")
        with self.assertRaises(RuntimeError):
            self.store.mutate("a1", boom)
        self.assertEqual(self.store.get("a1").name, "job a1")

    def test_delete(self):
        self.store.add(mk("a1"))
        self.assertTrue(self.store.delete("a1"))
        self.assertFalse(self.store.delete("a1"))
        self.assertEqual(JobStore(self.path).all(), [])

    def test_find(self):
        self.store.add(mk("a1", name="pause music", request="pause the music"))
        self.store.add(mk("b2", name="lock", request="lock the screen"))
        self.assertEqual([j.id for j in self.store.find("music")], ["a1"])
        self.assertEqual([j.id for j in self.store.find("b2")], ["b2"])
        self.assertEqual([j.id for j in self.store.find("the screen lock")], ["b2"])
        self.assertEqual(len(self.store.find("")), 2)

    def test_snapshot_sorted_and_live_only(self):
        self.store.add(mk("a1", next_run=30.0))
        self.store.add(mk("b2", next_run=10.0))
        self.store.add(mk("c3", next_run=None, trigger=Trigger(event={"type": "x"})))
        self.store.add(mk("d4", state=State.DONE, next_run=1.0))
        self.assertEqual([d["id"] for d in self.store.snapshot()], ["b2", "a1", "c3"])

    def test_on_change_fires_after_write(self):
        seen = []
        self.store.on_change(lambda: seen.append(len(self.store.all())))
        self.store.add(mk("a1"))
        self.store.get("a1")
        self.assertEqual(seen, [1])

    def test_bad_listener_ignored(self):
        self.store.on_change(lambda: 1 / 0)
        self.store.add(mk("a1"))
        self.assertEqual(len(self.store.all()), 1)

    def test_new_id_unique(self):
        self.store.add(mk("a1"))
        self.assertNotEqual(self.store.new_id(), "a1")


class LimitTests(StoreCase):
    def test_max_active(self):
        old = model.MAX_ACTIVE
        model.MAX_ACTIVE = 3
        try:
            for i in range(3):
                self.store.add(mk(f"j{i}"))
            with self.assertRaises(LimitError):
                self.store.add(mk("j9"))
            self.store.update("j0", state=State.DONE)
            self.store.add(mk("j9"))  # a finished job frees a slot
        finally:
            model.MAX_ACTIVE = old

    def test_prune_terminal_after_a_week(self):
        j = mk("a1", state=State.DONE, finished_at=self.now - 8 * 86400)
        k = mk("b2", state=State.CANCELLED, finished_at=self.now - 86400)
        self.store.add(j)
        self.store.add(k)
        self.store.update("b2", name="touch")  # any write prunes
        self.assertEqual([x.id for x in self.store.all()], ["b2"])


class DurabilityTests(StoreCase):
    def test_backup_written(self):
        self.store.add(mk("a1"))
        self.store.add(mk("b2"))
        with open(self.path + ".bak") as fh:
            self.assertEqual([j["id"] for j in json.load(fh)["jobs"]], ["a1"])

    def test_no_temp_files_left(self):
        self.store.add(mk("a1"))
        self.assertEqual(sorted(f for f in os.listdir(self.tmp.name) if f.startswith("jobs.json.tmp")), [])

    def test_corrupt_file_restored_from_backup(self):
        self.store.add(mk("a1"))
        self.store.add(mk("b2"))
        with open(self.path, "w") as fh:
            fh.write("{ not json")
        s2 = JobStore(self.path, clock=lambda: self.now)
        self.assertEqual(s2.recovered, "backup")
        self.assertEqual([j.id for j in s2.all()], ["a1"])
        self.assertTrue(any(f.startswith("jobs.corrupt-") for f in os.listdir(self.tmp.name)))
        _rd(self.path)  # a clean file was rewritten

    def test_corrupt_without_backup_starts_empty(self):
        with open(self.path, "w") as fh:
            fh.write("garbage")
        s2 = JobStore(self.path, clock=lambda: self.now)
        self.assertEqual((s2.recovered, s2.all()), ("empty", []))

    def test_newer_version_refused_and_untouched(self):
        with open(self.path, "w") as fh:
            json.dump({"version": 99, "jobs": []}, fh)
        with self.assertRaises(StoreVersionError):
            JobStore(self.path)
        self.assertEqual(_rd(self.path)["version"], 99)
        self.assertFalse(any(f.startswith("jobs.corrupt-") for f in os.listdir(self.tmp.name)))

    def test_bad_record_skipped_others_kept(self):
        self.store.add(mk("a1"))
        data = _rd(self.path)
        data["jobs"].append({"id": "zz", "kind": "bogus"})
        _wr(self.path, data)
        self.assertEqual([j.id for j in JobStore(self.path).all()], ["a1"])

    def test_external_change_is_seen(self):
        other = JobStore(self.path, clock=lambda: self.now)
        other.add(mk("x9"))
        self.assertEqual([j.id for j in self.store.all()], ["x9"])
        self.store.add(mk("y8"))
        self.assertEqual(sorted(j.id for j in other.all()), ["x9", "y8"])


class ClaimTests(StoreCase):
    def test_claim_once(self):
        self.store.add(mk("a1"))
        self.assertTrue(self.store.claim("a1", 100.0))
        self.assertFalse(self.store.claim("a1", 100.0))
        self.assertFalse(self.store.claim("a1", 90.0))
        self.assertTrue(self.store.claim("a1", 200.0))
        self.assertFalse(self.store.claim("nope", 1.0))

    def test_claim_across_stores(self):
        self.store.add(mk("a1"))
        other = JobStore(self.path)
        self.assertTrue(self.store.claim("a1", 5.0))
        self.assertFalse(other.claim("a1", 5.0))

    def test_claim_race_threads(self):
        self.store.add(mk("a1"))
        stores = [JobStore(self.path) for _ in range(8)]
        wins = []
        barrier = threading.Barrier(8)

        def go(s):
            barrier.wait()
            wins.append(s.claim("a1", 42.0))
        ts = [threading.Thread(target=go, args=(s,)) for s in stores]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(wins.count(True), 1)

    def test_claim_race_processes(self):
        self.store.add(mk("a1"))
        code = ("import sys; sys.path.insert(0, %r)\nfrom scheduler.store import JobStore\n"
                "print(JobStore(%r).claim('a1', 77.0))" % (ROOT, self.path))
        procs = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) for _ in range(4)]
        outs = [p.communicate()[0].strip() for p in procs]
        self.assertEqual(outs.count("True"), 1, outs)


class ConcurrencyTests(StoreCase):
    def test_parallel_adds_all_land(self):
        stores = [JobStore(self.path, clock=lambda: self.now) for _ in range(4)]

        def go(n, s):
            for i in range(10):
                s.add(mk(f"t{n}x{i}"))
        ts = [threading.Thread(target=go, args=(n, s)) for n, s in enumerate(stores)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(len(JobStore(self.path).all()), 40)


if __name__ == "__main__":
    unittest.main()
