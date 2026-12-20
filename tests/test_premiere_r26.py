"""Real-laptop findings on Premiere 27.0.1 (r26): connect routing, speed on the selected clip only and read back, an undo that
undoes exactly one Nimbus op and survives a daemon restart, refusals that exit as not done, and snapshot cleanup."""
import copy
import json
import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import premiere  # noqa: E402
import quick  # noqa: E402
import truth  # noqa: E402
from editing import core, snapshot, speed, undo  # noqa: E402
from editing.core import HISTORY, SkillError, match, run_command  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


class Routing(unittest.TestCase):
    def test_connect_to_an_app_is_not_bluetooth(self):
        for t in ("connect to premiere", "connect to premiere pro", "connect to after effects", "connect to obs", "connect to the spotify"):
            got = quick.match(t)
            self.assertFalse(got and got[1].get("do") == "bluetooth", t)
        got = quick.match("connect to my airpods")
        self.assertEqual(got[1]["do"], "bluetooth")

    def test_connect_to_premiere_goes_to_the_install_and_health_flow(self):
        self.assertEqual(premiere.match_quick("connect to premiere"), ("connect", "premiere"))
        self.assertEqual(premiere.match_quick("connect to Premiere Pro."), ("connect", "premiere"))
        self.assertEqual(premiere.match_quick("connect to after effects"), ("connect", "after effects"))
        import nimbusd
        fp = nimbusd.fast_path("connect to premiere", Mock(up=False))
        self.assertEqual(fp[1][0], {"do": "premiere_quick", "what": "connect", "arg": "premiere"})

    def test_connect_installs_then_reports_health(self):
        with patch.object(premiere, "app_path", return_value="C:/Premiere"), patch.object(premiere, "is_remote", return_value=False), \
                patch.object(premiere, "install", return_value="current"), \
                patch.object(premiere, "readiness", return_value={"status": "ready", "version": "27.0.1", "project": "P", "sequence": "S",
                                                                  "playhead_seconds": 1.0}):
            self.assertIn("Premiere 27.0.1", premiere.quick("connect", "premiere"))
        with patch.object(premiere, "app_path", return_value="C:/Premiere"), patch.object(premiere, "is_remote", return_value=False), \
                patch.object(premiere, "install", return_value="installed"), patch.object(premiere, "premiere_running", return_value=True):
            self.assertIn("restart Premiere", premiere.quick("connect", "premiere"))
        with patch.object(premiere, "app_path", return_value=""), patch.object(premiere, "is_remote", return_value=False):
            self.assertIn("not installed", premiere.quick("connect", "premiere"))


class Refusals(unittest.TestCase):
    def test_a_refusal_the_model_saw_cannot_end_as_done(self):
        h = truth.Honesty()
        h.turn("I told the user", ["PREMIERE: the playhead is not in a gap; put it in the empty space first (or say: next gap)"])
        outcome, why = h.verdict("done", "The playhead is not in a gap.")
        self.assertEqual(outcome, "failed")
        self.assertIn("not in a gap", why)
        h.turn("", ["ok: done"])
        self.assertEqual(h.verdict("done", "ok")[0], "done")


class Sim:
    """A stateful Premiere: a timeline the speed, marker, razor and undo calls really change. `mode` bends the host."""

    def __init__(self, mode="good"):
        self.tl = make_timeline(video=[[("clip0", 0, 5), ("clip1", 5, 10), ("clip2", 10, 15)]],
                                audio=[[("clip0", 0, 5), ("clip1", 5, 10), ("clip2", 10, 15)]], fps=25, selected=("clip1",))
        for kind in ("video", "audio"):
            for c in self.tl["tracks"][kind][0]["clips"]:
                c["selected"] = c["name"] == "clip1"
        self.mode, self.markers, self.calls, self.undo_calls = mode, [], [], 0

    def clips(self, kind="video"):
        return self.tl["tracks"][kind][0]["clips"]

    def dur(self, name, kind="video"):
        c = next(c for c in self.clips(kind) if c["name"] == name)
        return round(c["end"] - c["start"], 3)

    def set_speed(self, kind, idx, sp, ripple=True):
        clips = self.clips(kind)
        c = clips[idx]
        old = c["end"] - c["start"]
        new = (c["outPoint"] - c["inPoint"]) / sp
        c["speed"] = sp
        if self.mode == "stuck":
            return old, old                       # the speed took, the length did not
        c["end"] = c["start"] + new
        if ripple:
            for o in clips[idx + 1:]:
                o["start"] += new - old
                o["end"] += new - old
        return old, new

    def __call__(self, fn, args=None, timeout=30.0):
        args = dict(args or {})
        self.calls.append((fn, args))
        return getattr(self, "h_" + fn)(args)

    def h_nimbusTimeline(self, a):
        return copy.deepcopy(self.tl)

    def h_getPlayheadPosition(self, a):
        return {"seconds": self.tl["playhead"]}

    def h_nimbusSpeedApply(self, a):
        rows, mut = [], 0
        specs = json.loads(a["itemsJson"])
        hit = [(s["trackType"], s["clipIndex"]) for s in specs]
        if a.get("linked"):
            hit += [("audio" if k == "video" else "video", i) for k, i in list(hit)]
        if self.mode == "stray":
            hit.append(("video", 2))              # the bug: a clip nobody selected is changed too
        for kind, idx in dict.fromkeys(hit):
            c = self.clips(kind)[idx]
            before = {"duration": c["end"] - c["start"], "speed": c["speed"], "reversed": False}
            old, new = self.set_speed(kind, idx, a["speed"], a.get("ripple", True))
            claimed = (c["outPoint"] - c["inPoint"]) / a["speed"] if self.mode != "good" else new
            rows.append({"name": c["name"], "trackType": kind, "trackIndex": 0, "clipIndex": idx, "ok": True, "verified": True,
                         "changed": True, "before": before, "after": {"duration": claimed}, "speed": a["speed"], "reversed": False,
                         "mutations": 1, "warnings": []})
            mut += 1
        return {"results": rows, "mutations": mut}

    def h_nimbusMarkersAdd(self, a):
        return {"results": [{"ok": True}], "verified": True, "created": 1}

    def h_addSequenceMarker(self, a):
        self.markers.append({"index": len(self.markers), "start": a["time"], "name": a.get("name", "")})
        return {"time": a["time"], "verified": True}

    def h_nimbusMarkersList(self, a):
        return {"fps": 25, "count": len(self.markers), "markers": copy.deepcopy(self.markers)}

    def h_nimbusMarkersEdit(self, a):
        gone = {t["index"] for t in a["targets"]}
        self.markers = [dict(m, index=i) for i, m in enumerate(m for m in self.markers if m["index"] not in gone)]
        return {"removed": len(gone), "verified": True}

    def h_razorAllTracks(self, a):
        return {"tracksRazored": 2, "time": a["time"]}

    def h_undo(self, a):
        self.undo_calls += 1
        return {"status": "undo_performed"}

    def h_nimbusUndoRun(self, a):
        self.undo_calls += int(a["count"])
        return {"done": int(a["count"]), "before": self.tl, "after": self.tl, "stoppedBecause": ""}

    def h_nimbusSnapshotTake(self, a):
        return {"id": "snap1", "name": "SNAP 1", "label": a["label"], "origName": "Sequence 01"}

    def h_nimbusSnapshotDelete(self, a):
        return {"deleted": json.loads(a["idsJson"]), "skipped": []}


class SpeedTruth(unittest.TestCase):
    def setUp(self):
        HISTORY.items = []
        undo.reset()
        self.sim = Sim()

    def run_cmd(self, text, sim=None, safety=False):
        sim = sim or self.sim
        ctx = core.Context(call=sim, safety=safety)
        return run_command(*match(text), ctx=ctx)

    def test_one_selected_clip_changes_one_clip_and_the_reply_is_true(self):
        out = self.run_cmd("make the selected clip 50 percent speed")
        self.assertEqual(self.sim.dur("clip1"), 10.0)
        self.assertEqual(self.sim.dur("clip0"), 5.0)
        self.assertEqual(self.sim.dur("clip2"), 5.0)
        self.assertEqual(self.sim.clips()[2]["start"], 15.0)          # rippled
        self.assertIn("5 s -> 10 s", out)
        self.assertNotIn("2 clips", out)
        apply = self.sim.calls[[c[0] for c in self.sim.calls].index("nimbusSpeedApply")][1]
        self.assertEqual([s["clipIndex"] for s in json.loads(apply["itemsJson"]) if s["trackType"] == "video"], [1])

    def test_a_stray_change_is_taken_back_and_said_plainly(self):
        sim = Sim("stray")
        with self.assertRaises(SkillError) as e:
            self.run_cmd("make the selected clip 50 percent speed", sim)
        self.assertIn("did not apply that properly", str(e.exception))
        self.assertIn("clip2", str(e.exception))
        self.assertIn("put the clips back", str(e.exception))
        for kind in ("video", "audio"):
            self.assertEqual([c["speed"] for c in sim.clips(kind)], [1.0, 1.0, 1.0], kind)
        self.assertEqual(sim.dur("clip2"), 5.0)
        self.assertEqual(len(HISTORY.items), 0, "a refused change leaves nothing on the undo record")

    def test_a_length_that_did_not_stick_is_never_reported(self):
        sim = Sim("stuck")
        with self.assertRaises(SkillError) as e:
            self.run_cmd("make the selected clip 50 percent speed", sim)
        self.assertIn("is 5 s on the timeline, not the 10 s", str(e.exception))
        self.assertEqual([c["speed"] for c in sim.clips()], [1.0, 1.0, 1.0])

    def test_the_op_carries_its_own_inverse_and_it_is_saved(self):
        self.run_cmd("make the selected clip 50 percent speed")
        e = HISTORY.items[-1]
        self.assertEqual(e.inverse["kind"], "speed")
        self.assertEqual({c["trackType"] for c in e.inverse["clips"]}, {"video", "audio"})
        self.assertEqual(e.inverse["clips"][0]["speed"], 1.0)
        with open(core.history_path(), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved[-1]["inverse"]["kind"], "speed")

    def test_undo_that_restores_the_speed_and_survives_a_daemon_restart(self):
        self.run_cmd("make the selected clip 50 percent speed")
        # the daemon restarts: nothing in memory, the record comes back from disk
        HISTORY._items, HISTORY._loaded = [], False
        undo.reset()
        self.assertEqual(len(HISTORY.items), 1)
        with patch.object(premiere, "call", self.sim):
            said = premiere.quick("undo")
        self.assertIn("put the speed", said)
        self.assertEqual(self.sim.dur("clip1"), 5.0)
        self.assertEqual([c["speed"] for c in self.sim.clips()], [1.0, 1.0, 1.0])
        self.assertEqual(self.sim.clips()[2]["start"], 10.0)
        self.assertEqual(self.sim.undo_calls, 0, "Premiere's own undo is not used for a speed change")
        self.assertEqual(len(HISTORY.items), 0)

    def test_snapshot_is_removed_after_success(self):
        ctx = core.Context(call=self.sim, safety=True)
        run_command(*match("make the selected clip 50 percent speed"), ctx=ctx)
        self.assertEqual([a for f, a in self.sim.calls if f == "nimbusSnapshotDelete"][0]["idsJson"], '["snap1"]')
        self.assertIsNone(HISTORY.items[-1].snapshot_id)

    def test_snapshot_is_kept_when_the_op_fails(self):
        sim = Sim("stray")
        ctx = core.Context(call=sim, safety=True)
        with self.assertRaises(SkillError):
            run_command(*match("make the selected clip 50 percent speed"), ctx=ctx)
        self.assertFalse([1 for f, _ in sim.calls if f == "nimbusSnapshotDelete"])


class UndoIsExactlyOne(unittest.TestCase):
    def setUp(self):
        HISTORY.items = []
        undo.reset()
        self.sim = Sim()

    def test_undo_after_a_marker_leaves_the_earlier_cut(self):
        with patch.object(premiere, "call", self.sim):
            premiere.quick("cut")
            premiere.quick("marker", "here")
            self.assertEqual(len(self.sim.markers), 1)
            said = premiere.quick("undo")
            self.assertEqual(self.sim.markers, [])
            self.assertEqual(self.sim.undo_calls, 0, "the marker undoes itself; Premiere's undo (which would also hit the cut) is not used")
            self.assertIn("marker", said.lower())
            self.assertEqual([e[0] for e in HISTORY.items], ["Cut all tracks"])
            premiere.quick("undo")                                    # now the cut: one Premiere step per track it razored
            self.assertEqual(self.sim.undo_calls, 2)
            self.assertEqual(len(HISTORY.items), 0)

    def test_with_nothing_of_ours_to_undo_it_steps_once_and_says_so(self):
        with patch.object(premiere, "call", self.sim):
            said = premiere.quick("undo")
        self.assertEqual(self.sim.undo_calls, 1)
        self.assertIn("one action", said)

    def test_an_older_step_op_is_not_counted_back_past_an_inverse_op(self):
        HISTORY.push("Cut", 2)
        HISTORY.push("Add marker", 0, inverse={"kind": "markers", "items": [{"time": 1.0, "name": "a"}]})
        self.sim.markers = [{"index": 0, "start": 1.0, "name": "a"}]
        ctx = core.Context(call=self.sim, safety=False)
        out = undo.undo_ops(ctx, "recent")
        self.assertEqual(self.sim.markers, [])
        self.assertEqual(self.sim.undo_calls, 0)
        self.assertIn("undo again", out)
        self.assertEqual([e[0] for e in HISTORY.items], ["Cut"])

    def test_a_speed_inverse_makes_older_step_counts_unsafe_so_they_are_forgotten(self):
        HISTORY.push("Cut", 2)
        sim = self.sim
        sim_tl = sim.tl
        HISTORY.push("Speed", 1, inverse={"kind": "speed", "sequence": sim_tl.get("id"), "clips": []})
        e_cut = [e for e in HISTORY.items if e[0] == "Cut"][0]
        undo._forget_older_steps(HISTORY.items[-1])
        self.assertEqual([e[0] for e in HISTORY.items], ["Speed"], e_cut)

    def test_step_entries_do_not_survive_a_restart_but_inverse_ones_do(self):
        HISTORY.push("Cut", 2)
        HISTORY.push("Marker", 0, inverse={"kind": "markers", "items": []})
        HISTORY._loaded = False
        self.assertEqual([e[0] for e in HISTORY.items], ["Marker"])


class SnapshotDiscard(unittest.TestCase):
    def test_discard_deletes_the_copy_and_forgets_it(self):
        sim = Sim()
        ctx = core.Context(call=sim, safety=False)
        self.assertTrue(snapshot.discard(ctx, "snap1"))
        args = [a for f, a in sim.calls if f == "nimbusSnapshotDelete"][0]
        self.assertTrue(args["dropEmptyBin"])


if __name__ == "__main__":
    unittest.main()
