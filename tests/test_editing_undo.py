"""editing/undo.py: planning, safety refusals, verified undo/redo, and command routing (no Premiere needed)."""
import copy
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import undo as U  # noqa: E402
from editing.core import HISTORY, SkillError, run_command  # noqa: E402
from editing.testing import FakePremiere as _FakePremiere, make_timeline  # noqa: E402


class FakePremiere(_FakePremiere):
    safety = True       # this module tests the group safety net (snapshots, fingerprints, repeat memory), so keep it on


def tl_a():
    return make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], audio=[[("A", 0, 5)]])


def tl_b():   # same sequence after an edit: B trimmed and a third clip added
    return make_timeline(video=[[("A", 0, 5), ("B", 5, 8), ("C", 8, 10)]], audio=[[("A", 0, 5)]])


class Sim:
    """A fake Premiere with an undo stack of timelines: nimbusUndoRun steps back/forward through it."""

    def __init__(self, states, at=None):
        self.states, self.at = states, len(states) - 1 if at is None else at
        self.fake = FakePremiere(timeline=copy.deepcopy(states[self.at]))
        self.fake.on("nimbusUndoRun", self.run)
        self.stop_after = None

    def run(self, a):
        before = copy.deepcopy(self.fake.timeline)
        n, done, why = a["count"], 0, ""
        for _ in range(n):
            if self.stop_after is not None and done >= self.stop_after:
                why = "nothing left to undo"
                break
            nxt = self.at - 1 if a["direction"] == "undo" else self.at + 1
            if not 0 <= nxt < len(self.states):
                why = "end of history"
                break
            self.at = nxt
            done += 1
        self.fake.timeline = copy.deepcopy(self.states[self.at])
        return {"direction": a["direction"], "requested": n, "done": done, "stoppedBecause": why, "before": before,
                "after": copy.deepcopy(self.fake.timeline), "project": "/p/x.prproj"}


class Base(unittest.TestCase):
    def setUp(self):
        U.reset()
        HISTORY.items = []

    def push(self, label, steps, age=0.0):
        HISTORY.items.append((label, steps, time.time() - age))


class PureLogic(unittest.TestCase):
    ITEMS = [("old", 1, 100.0), ("a", 2, 200.0), ("b", 1, 210.0), ("c", 3, 215.0)]

    def test_plan_scopes(self):
        self.assertEqual([e[0] for e in U.plan_undo(self.ITEMS, "last")], ["c"])
        self.assertEqual([e[0] for e in U.plan_undo(self.ITEMS, "count", 2)], ["c", "b"])
        self.assertEqual([e[0] for e in U.plan_undo(self.ITEMS, "recent")], ["c", "b", "a"])   # 'old' is a different burst
        self.assertEqual(U.plan_undo([], "recent"), [])
        with self.assertRaises(ValueError):
            U.plan_undo(self.ITEMS, "everything")

    def test_split_progress(self):
        ents = [("c", 3, 3.0), ("b", 1, 2.0), ("a", 2, 1.0)]
        self.assertEqual(U.split_progress(ents, 6), (ents, None, 0))
        full, part, d = U.split_progress(ents, 5)
        self.assertEqual([e[0] for e in full], ["c", "b"])
        self.assertEqual((part, d), (("a", 1, 1.0), 1))
        self.assertEqual(U.split_progress(ents, 0), ([], None, 0))

    def test_fingerprint_ignores_playhead_and_selection(self):
        a, b = tl_a(), tl_a()
        b["playhead"] = 3.3
        b["tracks"]["video"][0]["clips"][0]["selected"] = True
        self.assertEqual(U.fingerprint(a), U.fingerprint(b))
        self.assertNotEqual(U.fingerprint(a), U.fingerprint(tl_b()))
        c = tl_a()
        c["tracks"]["video"][0]["clips"][1]["enabled"] = False
        self.assertNotEqual(U.fingerprint(a), U.fingerprint(c))

    def test_describe_and_history_text(self):
        self.assertIn("2 clips", U.describe_change(tl_a(), tl_b()).replace("1 clip changed", "2 clips"))
        self.assertEqual(U.describe_change(tl_a(), tl_a()), "no clip changes")
        txt = U.history_text([("Fade out", 2, 90.0), ("Cut", 1, 99.0)], redo_n=1, now=100.0)
        self.assertIn("1. Cut (1 step, just now)", txt)
        self.assertIn("2. Fade out (2 steps, 10 s ago)", txt)
        self.assertIn("1 undone change can be redone", txt)
        self.assertIn("nothing of mine to undo", U.history_text([]))
        self.assertEqual(U.ago(200), "3 min ago")


class UndoFlow(Base):
    def test_empty_history_refuses(self):
        sim = Sim([tl_a()])
        with self.assertRaises(SkillError) as e:
            U.undo_ops(sim.fake.context(), "last")
        self.assertIn("Nothing to undo", str(e.exception))
        self.assertEqual(sim.fake.called("nimbusUndoRun"), [])

    def test_undo_last_verified_in_two_round_trips(self):
        self.push("Fade out", 2)
        sim = Sim([tl_a(), tl_a(), tl_b()])
        msg = U.undo_ops(sim.fake.context(), "last")
        self.assertIn("Undid 'Fade out'", msg)
        self.assertIn("Checked:", msg)
        self.assertEqual(sim.fake.called("nimbusUndoRun")[0]["count"], 2)
        self.assertEqual(len(sim.fake.calls), 2)          # nimbusTimeline + nimbusUndoRun
        self.assertEqual(HISTORY.items, [])
        self.assertEqual(sim.at, 0)
        self.assertIn("2 steps in Premiere", msg)

    def test_undo_recent_burst_sums_steps(self):
        self.push("old", 1, age=500)
        self.push("Cut", 1, age=10)
        self.push("Fade", 3, age=5)
        sim = Sim([tl_a(), tl_b(), tl_a(), tl_b(), tl_a()], at=4)
        msg = U.undo_ops(sim.fake.context(), "recent")
        self.assertEqual(sim.fake.called("nimbusUndoRun")[0]["count"], 4)
        self.assertIn("'Fade', 'Cut'", msg)
        self.assertEqual([e[0] for e in HISTORY.items], ["old"])

    def test_partial_undo_reports_and_keeps_remainder(self):
        self.push("Big edit", 3)
        sim = Sim([tl_a(), tl_b(), tl_a(), tl_b()])
        sim.stop_after = 2
        msg = U.undo_ops(sim.fake.context(), "last")
        self.assertIn("only stepped back 2 of 3", msg)
        self.assertEqual([(e[0], e[1]) for e in HISTORY.items], [("Big edit", 1)])

    def test_unchanged_timeline_is_not_claimed(self):
        self.push("Marker", 1)
        sim = Sim([tl_a(), tl_a()])
        msg = U.undo_ops(sim.fake.context(), "last")
        self.assertIn("could not confirm", msg)
        self.assertNotIn("Checked:", msg)

    def test_premiere_refuses_to_undo(self):
        self.push("Cut", 1)
        sim = Sim([tl_a()])           # nothing before the only state
        with self.assertRaises(SkillError):
            U.undo_ops(sim.fake.context(), "last")
        self.assertEqual(len(HISTORY.items), 1)           # history untouched

    def test_large_undo_never_asks(self):
        self.push("Huge", 60)
        sim = Sim([tl_a(), tl_b()])
        sim.states = [tl_a()] * 1 + [tl_b()] * 1
        msg = U.undo_ops(sim.fake.context(), "last")      # no approval step: Premiere reports what it could do
        self.assertEqual(sim.fake.called("nimbusUndoRun")[0]["count"], 60)
        self.assertIn("only stepped back 1 of 60", msg)


class Safety(Base):
    def _after_undo_state(self):
        """Do one undo so the module knows how the timeline was left."""
        self.push("Cut", 1)
        sim = Sim([tl_a(), tl_b(), tl_a()], at=1)
        U.undo_ops(sim.fake.context(), "last")
        return sim

    def test_outside_edit_refuses_without_snapshot_and_never_asks(self):
        sim = self._after_undo_state()
        self.push("Fade", 1, age=-0)    # a newer Nimbus op would skip the check, so use a fresh sequence of events
        HISTORY.items = [("Fade", 1, U._STATE["ts"] - 1)]   # an older entry: no newer Nimbus work since our state
        sim.fake.timeline = tl_b()                           # the user edited by hand
        with self.assertRaises(SkillError) as e:
            U.undo_ops(sim.fake.context(), "last")
        self.assertIn("outside Nimbus", str(e.exception))
        self.assertEqual(len(sim.fake.called("nimbusUndoRun")), 1)   # only the first undo ran
        # explicitly approved by the caller: goes ahead
        sim.states, sim.at = [tl_a(), tl_b()], 1
        msg = U.undo_ops(sim.fake.context(approved=True), "last")
        self.assertIn("Undid 'Fade'", msg)

    def test_other_sequence_refuses(self):
        sim = self._after_undo_state()
        HISTORY.items = [("Fade", 1, time.time())]
        other = tl_b()
        other["id"], other["name"] = "seq-2", "Other cut"
        sim.fake.timeline = other
        with self.assertRaises(SkillError) as e:
            U.undo_ops(sim.fake.context(), "last")
        self.assertIn("Other cut", str(e.exception))
        self.assertEqual(len(sim.fake.called("nimbusUndoRun")), 1)

    def test_new_nimbus_work_after_state_skips_fingerprint_check(self):
        sim = self._after_undo_state()
        self.push("Newer op", 1, age=-0.1)                   # newer than our recorded state (Windows clocks tick ~15 ms)
        sim.fake.timeline = tl_b()
        sim.states, sim.at = [tl_a(), tl_b()], 1
        self.assertIn("Undid 'Newer op'", U.undo_ops(sim.fake.context(), "last"))

    def test_expected_project_and_sequence_are_passed_to_jsx(self):
        sim = self._after_undo_state()
        HISTORY.items = [("Fade", 1, time.time() + 0.1)]
        sim.states, sim.at = [tl_a(), tl_b()], 1
        sim.fake.timeline = tl_b()
        U.undo_ops(sim.fake.context(), "last")
        a = sim.fake.called("nimbusUndoRun")[-1]
        self.assertEqual((a["expectProject"], a["expectSeq"]), ("/p/x.prproj", "seq-1"))


# ---------------------------------------------------------------- group = unit of safety (snapshot + fingerprints)

class FakeSnapshots:
    """Stands in for editing.snapshot (P10): ensure() copies the timeline, restore() puts a copy back."""

    def __init__(self, fake):
        self.fake, self.saved, self.restored, self.n = fake, {}, [], 0

    def ensure(self, ctx, label, bulk=False):
        self.n += 1
        sid = f"snap-{self.n}"
        self.saved[sid] = copy.deepcopy(self.fake.timeline)
        return sid

    def restore(self, ctx, snapshot_id=None):
        self.restored.append(snapshot_id)
        self.fake.timeline = copy.deepcopy(self.saved[snapshot_id])
        return f"restored {snapshot_id}"


class GroupSafety(Base):
    def setUp(self):
        super().setUp()
        self.fake = FakePremiere(timeline=tl_a())
        self.snaps = FakeSnapshots(self.fake)
        self._saved_mod = sys.modules.get("editing.snapshot")
        sys.modules["editing.snapshot"] = self.snaps
        editing.snapshot = self.snaps
        self.measured = 2

        def edit(a):
            clips = self.fake.timeline["tracks"]["video"][0]["clips"]
            end = clips[-1]["end"]
            clips.append(dict(clips[0], name=a["name"], start=end, end=end + 2, index=len(clips)))
            return {"undoSteps": self.measured}
        self.fake.on("edit", edit)
        self.fake.on("nimbusUndoRun", lambda a: self.fail("stepped undo must not run in this scenario"))

    def tearDown(self):
        if self._saved_mod is None:
            sys.modules.pop("editing.snapshot", None)
            if hasattr(editing, "snapshot"):
                del editing.snapshot
        else:
            sys.modules["editing.snapshot"] = self._saved_mod
            editing.snapshot = self._saved_mod

    def do_group(self, label, estimate, name="N"):
        ctx = self.fake.context()
        with ctx.group(label):
            ctx.change("edit", {"name": name}, undo_steps=estimate)
        return ctx

    def user_edit(self):
        clips = self.fake.timeline["tracks"]["video"][0]["clips"]
        clips[0]["end"] += 0.5          # a hand trim

    def test_off_by_one_estimate_restores_snapshot_not_ctrl_z(self):
        before = copy.deepcopy(self.fake.timeline)
        self.do_group("Add title", estimate=1)          # host measured 2: estimate was off by one
        e = HISTORY.items[-1]
        self.assertEqual(e[1], 2)                       # measured wins
        self.assertTrue(e.inexact)
        msg = U.undo_ops(self.fake.context(), "last")
        self.assertIn("Restored the snapshot", msg)
        self.assertEqual(U.fingerprint(self.fake.timeline), U.fingerprint(before))
        self.assertEqual(self.snaps.restored, ["snap-1"])
        self.assertEqual(self.fake.called("nimbusUndoRun"), [])
        self.assertEqual(HISTORY.items, [])

    def test_interleaved_user_edit_is_not_eaten(self):
        self.measured = 1
        self.do_group("Add title", estimate=1)          # exact group
        self.assertFalse(HISTORY.items[-1].inexact)
        self.user_edit()                                # the user trims a clip afterwards
        msg = U.undo_ops(self.fake.context(), "last")
        self.assertEqual(self.fake.called("nimbusUndoRun"), [])      # no Ctrl+Z was counted
        self.assertIn("Restored the snapshot", msg)
        self.assertIn("edited since", msg)
        self.assertEqual(len(self.snaps.restored), 1)

    def test_exact_untouched_group_still_steps_undo(self):
        self.measured = 1
        self.do_group("Add title", estimate=1)
        sim = Sim([tl_a(), copy.deepcopy(self.fake.timeline)])
        sim.fake.timeline = copy.deepcopy(self.fake.timeline)
        msg = U.undo_ops(sim.fake.context(), "last")
        self.assertIn("Undid 'Add title'", msg)
        self.assertEqual(self.snaps.restored, [])

    def test_user_edit_without_snapshot_refuses_and_touches_nothing(self):
        sys.modules["editing.snapshot"] = None       # import fails: module not present
        del editing.snapshot
        self.measured = 1
        self.do_group("Add title", estimate=1)
        self.assertIsNone(HISTORY.items[-1].snapshot_id)
        self.user_edit()
        with self.assertRaises(SkillError) as e:
            U.undo_ops(self.fake.context(), "last")
        self.assertIn("did not undo anything", str(e.exception))
        self.assertEqual(self.fake.called("nimbusUndoRun"), [])

    def test_undo_everything_restores_oldest_snapshot_of_burst(self):
        original = copy.deepcopy(self.fake.timeline)
        self.measured = 1
        self.do_group("One", 1, "N1")
        self.do_group("Two", 1, "N2")
        self.user_edit()
        U.undo_ops(self.fake.context(), "recent")
        self.assertEqual(self.snaps.restored, ["snap-1"])
        self.assertEqual(U.fingerprint(self.fake.timeline), U.fingerprint(original))

    def test_redo_after_snapshot_undo_comes_back(self):
        self.do_group("Add title", estimate=1)          # inexact
        edited = copy.deepcopy(self.fake.timeline)
        U.undo_ops(self.fake.context(), "last")
        self.assertIn("1 undone change can be redone", U.history_ops())
        msg = U.redo_ops(self.fake.context())
        self.assertIn("Redid 'Add title'", msg)
        self.assertEqual(U.fingerprint(self.fake.timeline), U.fingerprint(edited))
        self.assertEqual([e[0] for e in HISTORY.items], ["Add title"])

    def test_go_back_to_before_label(self):
        self.measured = 1
        self.do_group("Fade out", 1, "N1")
        self.do_group("Zoom in", 1, "N2")
        self.do_group("Add captions", 1, "N3")
        self.user_edit()
        msg = run_command(*editing.match("go back to before the zoom"), ctx=self.fake.context())
        self.assertIn("'Add captions', 'Zoom in'", msg)
        self.assertEqual([e[0] for e in HISTORY.items], ["Fade out"])
        self.assertEqual(self.snaps.restored, ["snap-2"])        # state from before Zoom in

    def test_go_back_unknown_label(self):
        self.push("Fade out", 1)
        with self.assertRaises(SkillError) as e:
            U.undo_to(self.fake.context(), "banana smoothie")
        self.assertIn("could not find", str(e.exception))

    def test_match_label_fuzzy_newest_wins(self):
        items = [("Fade out", 1, 1.0), ("Zoom in", 1, 2.0), ("Fade out", 1, 3.0)]
        self.assertEqual(U.match_label(items, "the fade"), 2)
        self.assertEqual(U.match_label(items, "zoom"), 1)
        self.assertEqual(U.match_label(items, "fading out"), 2)
        self.assertIsNone(U.match_label(items, "xylophone"))

    def test_old_three_tuples_still_undo(self):
        self.push("Cut", 1)                             # plain 3-tuple in HISTORY
        sim = Sim([tl_a(), tl_b()])
        self.assertIn("Undid 'Cut'", U.undo_ops(sim.fake.context(), "last"))

    def test_tool_scope_to(self):
        self.measured = 1
        self.do_group("Fade out", 1)
        self.user_edit()
        out = editing.run_tool("undo_revert", {"scope": "to", "label": "fade"}, ctx=self.fake.context())
        self.assertIn("Restored the snapshot from before 'Fade out'", out)


class RedoFlow(Base):
    def test_nothing_to_redo(self):
        with self.assertRaises(SkillError):
            U.redo_ops(Sim([tl_a()]).fake.context())

    def test_undo_then_redo_restores_history(self):
        self.push("Cut", 1, age=3)
        self.push("Fade", 2, age=2)
        sim = Sim([tl_a(), tl_b(), tl_a(), tl_b()])
        U.undo_ops(sim.fake.context(), "recent")
        self.assertEqual(HISTORY.items, [])
        self.assertIn("2 undone changes can be redone", U.history_ops())
        msg = U.redo_ops(sim.fake.context())
        self.assertIn("Redid 'Cut', 'Fade'", msg)
        self.assertEqual([(e[0], e[1]) for e in HISTORY.items], [("Cut", 1), ("Fade", 2)])
        self.assertEqual(sim.fake.called("nimbusUndoRun")[-1]["direction"], "redo")
        with self.assertRaises(SkillError):               # second redo: nothing left
            U.redo_ops(sim.fake.context())

    def test_two_undos_two_redos_not_invalidated_by_redo_itself(self):
        self.push("One", 1, age=100)
        self.push("Two", 1, age=1)
        sim = Sim([tl_a(), tl_b(), tl_a()])
        U.undo_ops(sim.fake.context(), "last")
        U.undo_ops(sim.fake.context(), "last")
        self.assertIn("Redid 'One'", U.redo_ops(sim.fake.context()))
        self.assertIn("Redid 'Two'", U.redo_ops(sim.fake.context()))

    def test_new_nimbus_change_kills_redo(self):
        self.push("Cut", 1)
        sim = Sim([tl_a(), tl_b()])
        U.undo_ops(sim.fake.context(), "last")
        time.sleep(0.01)
        self.push("Something new", 1)
        with self.assertRaises(SkillError) as e:
            U.redo_ops(sim.fake.context())
        self.assertIn("newer change", str(e.exception))
        self.assertEqual(U._REDO, [])

    def test_outside_edit_kills_redo(self):
        self.push("Cut", 1)
        sim = Sim([tl_a(), tl_b()])
        U.undo_ops(sim.fake.context(), "last")
        sim.fake.timeline = make_timeline(video=[[("Z", 0, 3)]])
        with self.assertRaises(SkillError) as e:
            U.redo_ops(sim.fake.context())
        self.assertIn("edited after my undo", str(e.exception))


class Commands(Base):
    def route(self, text):
        m = editing.match(text)
        self.assertIsNotNone(m, text)
        return m

    def test_phrases(self):
        for text, name in [("go back to before the fade out", "undo_to"), ("undo what you just did", "undo_last"), ("undo everything you just did", "undo_everything"),
                           ("Nimbus, undo everything", "undo_everything"), ("redo that", "undo_redo"),
                           ("what did you just do?", "undo_history"), ("undo the last 3 things you did", "undo_count"),
                           ("undo your last two changes", "undo_count")]:
            self.assertEqual(self.route(text)[0].name, name, text)
        self.assertEqual(self.route("undo the last 3 things you did")[1], {"n": "3"})
        import premiere
        for text in ("undo", "undo that"):   # raw single undo stays with premiere.match_quick
            self.assertTrue(premiere.match_quick(text))
            self.assertIsNone(editing.match(text))

    def test_command_runs(self):
        self.push("Fade out", 2)
        sim = Sim([tl_a(), tl_a(), tl_b()])
        out = run_command(*self.route("undo what you just did"), ctx=sim.fake.context())
        self.assertIn("Undid 'Fade out'", out)
        out = run_command(*self.route("what did you just do"), ctx=sim.fake.context())
        self.assertIn("nothing of mine to undo", out)
        self.assertIn("1 undone change can be redone", out)
        self.assertIn("Redid 'Fade out'", run_command(*self.route("redo"), ctx=sim.fake.context()))

    def test_count_command_uses_number_words(self):
        for i in range(4):
            self.push(f"op{i}", 1, age=100 * (4 - i))
        sim = Sim([tl_a(), tl_b(), tl_a(), tl_b(), tl_a()])
        run_command(*self.route("undo your last two changes"), ctx=sim.fake.context())
        self.assertEqual(sim.fake.called("nimbusUndoRun")[0]["count"], 2)

    def test_tools_registered(self):
        for n in ("undo_revert", "undo_redo", "undo_history"):
            self.assertIn(n, editing.TOOLS)
        self.push("Cut", 1)
        sim = Sim([tl_a(), tl_b()])
        self.assertIn("Undid", editing.run_tool("undo_revert", {"scope": "last"}, ctx=sim.fake.context()))
        with self.assertRaises(SkillError):
            editing.run_tool("undo_revert", {"scope": "bogus"}, ctx=sim.fake.context())


if __name__ == "__main__":
    unittest.main()
