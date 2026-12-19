"""Ripple delete skill: planning is pure Python; the handler runs against FakePremiere."""
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import ripple as R  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def clip(name, s, e, media=None, **kw):
    return dict({"name": name, "start": float(s), "end": float(e), "inPoint": 0.0, "outPoint": float(e - s),
                 "mediaPath": media if media is not None else f"/m/{name}.mp4"}, **kw)


def five(selected=(), playhead=0.0, **kw):
    """V1 and A1 carry the same five clips (linked pairs); C2 is 4-7."""
    spec = [("C1", 0, 4), ("C2", 4, 7), ("C3", 7, 12), ("C4", 12, 15), ("C5", 15, 20)]
    v = [clip(n, s, e, selected=n in selected) for n, s, e in spec]
    a = [clip(n, s, e, selected=n in selected) for n, s, e in spec]
    return make_timeline(video=[v], audio=[a], fps=30, playhead=playhead, **kw)


def fake_with_ripple(tl, method="move", lie=False, verified=True, extra=None):
    """FakePremiere whose nimbusRippleDelete really edits the timeline the way the plan says."""
    f = FakePremiere(tl)

    def apply(a):
        plan = json.loads(a["planJson"])
        gone = {(i["type"], i["index"], i["clip"]) for i in plan["items"]}
        spans = R._merge([(i_["start"], i_["end"]) for i_ in
                          [f.timeline["tracks"][t][k]["clips"][c] for t, k, c in gone]])
        for kind in ("video", "audio"):
            for tr in f.timeline["tracks"][kind]:
                keep = []
                for c in tr["clips"]:
                    if (kind, tr["index"], c["index"]) in gone:
                        continue
                    shift = sum(e - s for s, e in spans if c["start"] >= e - 1e-3)
                    if not lie:
                        c["start"] -= shift
                        c["end"] -= shift
                    keep.append(c)
                for n, c in enumerate(keep):
                    c["index"] = n
                tr["clips"] = keep
        out = {"method": method, "removed": len(gone), "moved": 0 if method == "remove_ripple" else 6, "shifted": 6,
               "verified": verified, "undoSteps": 2 if method == "remove_ripple" else 8, "warnings": [], "rungsFailed": []}
        out.update(extra or {})
        return out
    f.on("nimbusRippleDelete", apply)
    return f


class Planning(unittest.TestCase):
    def targets(self, tl, names):
        rows = R._rows(tl)
        return [dict(c, kind="video", track=0) for c in rows[("video", 0)]["clips"] if c["name"] in names]

    def test_linked_audio_goes_along_and_everything_shifts(self):
        tl = five()
        built = R.build_plan(tl, self.targets(tl, ["C2"]))
        self.assertEqual(sorted((i["type"], i["name"]) for i in built["plan"]["items"]), [("audio", "C2"), ("video", "C2")])
        self.assertEqual(built["length"], 3.0)
        self.assertEqual([(s["name"], s["want"]) for s in built["expect"][("video", 0)]],
                         [("C1", 0.0), ("C3", 4.0), ("C4", 9.0), ("C5", 12.0)])
        self.assertEqual(built["expect"][("audio", 0)][1]["want"], 4.0)
        self.assertEqual(built["tracks"], ["V1", "A1"])
        self.assertTrue(built["plan"]["syncLocked"])

    def test_unlinked_option_only_takes_the_clip_so_audio_blocks_it(self):
        tl = five()
        with self.assertRaises(SkillError) as cm:
            R.build_plan(tl, self.targets(tl, ["C2"]), linked=False)
        self.assertIn("C2 on A1 overlaps", str(cm.exception))

    def test_two_clips_shift_cumulatively(self):
        tl = five()
        built = R.build_plan(tl, self.targets(tl, ["C2", "C4"]))
        self.assertEqual([(s["name"], s["want"]) for s in built["expect"][("video", 0)]],
                         [("C1", 0.0), ("C3", 4.0), ("C5", 9.0)])
        self.assertEqual(built["length"], 6.0)

    def test_adjacent_clips_merge_into_one_removal(self):
        tl = five()
        built = R.build_plan(tl, self.targets(tl, ["C2", "C3"]))
        self.assertEqual(built["removed"], [(4.0, 12.0)])
        self.assertEqual([s["want"] for s in built["expect"][("video", 0)]], [0.0, 4.0, 7.0])    # C1, C4 12 -> 4, C5 15 -> 7

    def test_locked_track_with_later_clips_refuses_with_reason(self):
        tl = five()
        tl["tracks"]["audio"][0]["locked"] = True
        with self.assertRaises(SkillError) as cm:
            R.build_plan(tl, self.targets(tl, ["C2"]))
        self.assertIn("A1 is locked", str(cm.exception))

    def test_locked_track_before_the_cut_is_fine(self):
        tl = five()
        tl["tracks"]["audio"].append({"index": 1, "name": "A2", "locked": True, "muted": False, "targeted": False,
                                      "clips": [dict(clip("Music", 0, 3), index=0, selected=False, enabled=True, speed=1.0, nodeId="m")]})
        built = R.build_plan(tl, self.targets(tl, ["C2"]))
        self.assertEqual(built["expect"][("audio", 1)][0]["want"], 0.0)

    def test_item_on_locked_track_refuses(self):
        tl = five()
        tl["tracks"]["video"][0]["locked"] = True
        with self.assertRaises(SkillError) as cm:
            R.build_plan(tl, self.targets(tl, ["C2"]))
        self.assertIn("V1 is locked", str(cm.exception))

    def test_other_track_clip_in_the_removed_part_refuses(self):
        tl = five()
        tl["tracks"]["audio"].append({"index": 1, "name": "A2", "locked": False, "muted": False, "targeted": False,
                                      "clips": [dict(clip("Music", 3, 9), index=0, selected=False, enabled=True, speed=1.0, nodeId="m")]})
        with self.assertRaises(SkillError) as cm:
            R.build_plan(tl, self.targets(tl, ["C2"]))
        self.assertIn("Music on A2 overlaps", str(cm.exception))

    def test_sync_off_only_moves_the_clips_own_tracks(self):
        tl = five()
        tl["tracks"]["audio"].append({"index": 1, "name": "A2", "locked": False, "muted": False, "targeted": False,
                                      "clips": [dict(clip("Music", 3, 20), index=0, selected=False, enabled=True, speed=1.0, nodeId="m")]})
        built = R.build_plan(tl, self.targets(tl, ["C2"]), sync=False)
        self.assertNotIn(("audio", 1), built["expect"])
        self.assertFalse(built["plan"]["syncLocked"])

    def test_clips_without_media_are_not_linked(self):
        tl = five()
        for t in tl["tracks"]["audio"]:
            for c in t["clips"]:
                c["mediaPath"] = ""
        with self.assertRaises(SkillError) as cm:         # no media path = cannot prove the link: the audio blocks it
            R.build_plan(tl, self.targets(tl, ["C2"]))
        self.assertIn("select it too", str(cm.exception))


class Routing(unittest.TestCase):
    def test_phrases_route_here(self):
        for ex in ["delete this and close the gap", "ripple delete this", "ripple delete selected",
                   "remove this clip and pull everything up", "delete it and close the gap"]:
            got = match(ex)
            self.assertIsNotNone(got, ex)
            self.assertEqual(got[0].module, "editing.ripple", ex)

    def test_cuts_phrases_stay_with_cuts(self):
        for ex in ["delete this clip", "ripple delete", "ripple delete the selection", "delete this clip and close the gap",
                   "remove this clip without rippling"]:
            self.assertNotEqual(match(ex)[0].module, "editing.ripple", ex)

    def test_tool_registered(self):
        self.assertIn("ripple_delete", editing.TOOLS)
        self.assertIn("ripple_delete", [h["name"] for h in editing.find_tools("ripple delete clips and close the gap")])


class Handler(unittest.TestCase):
    def setUp(self):
        HISTORY.items = []

    def test_ripple_delete_selected(self):
        f = fake_with_ripple(five(selected=("C2",)), method="remove_ripple")
        out = run_command(*match("ripple delete selected"), ctx=f.context())
        self.assertIn("Deleted C2", out)
        self.assertIn("3.0 s", out)
        self.assertIn("V1, A1", out)
        self.assertIn("Premiere's own ripple delete", out)
        self.assertEqual(len(f.called("nimbusRippleDelete")), 1)                 # ONE bridge call
        plan = json.loads(f.called("nimbusRippleDelete")[0]["planJson"])
        self.assertEqual(len(plan["items"]), 2)
        self.assertEqual(HISTORY.items[-1][0], "Ripple delete")
        self.assertEqual(HISTORY.items[-1][1], 2)                                # undo entries from the result
        self.assertEqual([c["name"] for c in f.timeline["tracks"]["video"][0]["clips"]], ["C1", "C3", "C4", "C5"])

    def test_playhead_fallback_and_move_method(self):
        f = fake_with_ripple(five(playhead=5.0), method="move")
        out = run_command(*match("delete this and close the gap"), ctx=f.context())
        self.assertIn("Deleted C2", out)
        self.assertIn("clip moves", out)
        self.assertEqual(HISTORY.items[-1][1], 8)

    def test_rewrite_method_warns(self):
        f = fake_with_ripple(five(selected=("C2",)), method="rewrite", extra={"warnings": ["transition count changed from 2 to 1"]})
        out = run_command(*match("ripple delete this"), ctx=f.context())
        self.assertIn("check the transitions", out)
        self.assertIn("transition count changed", out)

    def test_nothing_under_playhead(self):
        f = fake_with_ripple(five(playhead=25.0))
        with self.assertRaises(SkillError):
            run_command(*match("ripple delete this"), ctx=f.context())
        self.assertEqual(f.called("nimbusRippleDelete"), [])

    def test_no_approval_even_for_many_clips(self):
        f = fake_with_ripple(five(selected=("C1", "C2", "C3", "C4")))
        try:
            run_command(*match("ripple delete selected"), ctx=f.context())
        except NeedsApproval:
            self.fail("timeline edits never ask")

    def test_locked_refuses_before_any_change(self):
        tl = five(selected=("C2",))
        tl["tracks"]["audio"][0]["locked"] = True
        f = fake_with_ripple(tl)
        with self.assertRaises(SkillError) as cm:
            run_command(*match("ripple delete this"), ctx=f.context())
        self.assertIn("locked", str(cm.exception))
        self.assertEqual(f.called("nimbusRippleDelete"), [])

    def test_readback_mismatch_is_reported(self):
        f = fake_with_ripple(five(selected=("C2",)), lie=True)
        with self.assertRaises(SkillError) as cm:
            run_command(*match("ripple delete selected"), ctx=f.context())
        self.assertIn("use undo", str(cm.exception))

    def test_unconfirmed_result_is_an_error(self):
        f = fake_with_ripple(five(selected=("C2",)), verified=False)
        with self.assertRaises(SkillError):
            run_command(*match("ripple delete selected"), ctx=f.context())

    def test_capability_table_hears_what_worked(self):
        calls = []
        fake = types.ModuleType("editing.capabilities")
        fake.report = lambda key, rung, ok: calls.append((key, rung, ok))
        real = sys.modules.get("editing.capabilities")
        sys.modules["editing.capabilities"] = fake
        old_attr = getattr(editing, "capabilities", None)
        editing.capabilities = fake
        try:
            f = fake_with_ripple(five(selected=("C2",)), method="move", extra={"rungsFailed": ["remove_ripple"]})
            run_command(*match("ripple delete selected"), ctx=f.context())
        finally:
            if real is not None:
                sys.modules["editing.capabilities"] = real
            else:
                del sys.modules["editing.capabilities"]
            if old_attr is not None:
                editing.capabilities = old_attr
            else:
                del editing.capabilities
        self.assertEqual(calls, [("ripple_remove", "remove_ripple", False), ("ripple_remove", "move", True)])

    def test_tool_with_clips_and_sync_off(self):
        f = fake_with_ripple(five())
        out = run_tool("ripple_delete", {"clips": [{"track": "v1", "index": 1}, {"track": "a1", "index": 1}], "sync": "false"},
                       ctx=f.context())
        self.assertIn("Deleted C2", out)
        plan = json.loads(f.called("nimbusRippleDelete")[0]["planJson"])
        self.assertFalse(plan["syncLocked"])

    def test_tool_bad_track(self):
        f = fake_with_ripple(five())
        with self.assertRaises(SkillError):
            run_tool("ripple_delete", {"clips": [{"track": "v9", "index": 1}]}, ctx=f.context())


def _load_smoke():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "smoke_checks", "pr_ripple.py")
    spec = importlib.util.spec_from_file_location("pr_ripple_smoke", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def row(method, ms, ok=True, **kw):
    base = {"method": method, "ms": ms, "ok": ok, "shifted": 6, "removed": 2, "exact": ok, "lastClipShiftedBy": 3.0, "expectedShift": 3.0,
            "moveForm": "delta" if method == "move" else None,
            "transitions": {"before": 2, "after": 2, "expectedLoss": 0, "known": True, "kept": True}}
    base.update(kw)
    if not ok:
        base.update(error="remove failed", exact=False)
    return base


class SmokeScript(unittest.TestCase):
    """The real-app smoke checks, run against recorded-shape responses (the real ones come from the laptop)."""

    def setUp(self):
        self.m = _load_smoke()

    def call_with(self, smoke_rows, caps=None, version="26.0"):
        def call(fn, args=None, timeout=30):
            if fn == "nimbusRippleSmoke":
                want = json.loads(args["optionsJson"])["methods"]
                rows = [r for r in smoke_rows if r["method"] in want or r["method"].startswith("gap:")]
                return {"ok": True, "results": rows, "version": version}
            if fn == "nimbusCapsGet":
                return {"caps": caps}
            if fn == "rippleDeleteAllGaps":
                return {"gapsClosed": 1, "verified": True, "method": "move"}
            if fn == "rippleDeleteEmptySpaces":
                return {"gapsRemoved": 0, "verified": True}
            raise AssertionError(fn)
        return call

    def test_all_checks_declared(self):
        self.assertEqual(self.m.APP, "premiere")
        self.assertEqual(len(self.m.CHECKS), 6)
        for name, fn, meta in self.m.CHECKS:
            self.assertTrue(callable(fn))
            self.assertTrue(meta["mutates"])

    def test_times_every_rung(self):
        call = self.call_with([row("remove_ripple", 120), row("move", 450), row("rewrite", 2100)])
        out = self.m.ripple_each_method(call)
        self.assertIn("remove_ripple 120 ms", out)
        self.assertIn("rewrite 2100 ms", out)
        self.assertIn("fastest remove_ripple", out)

    def test_a_dead_rung_is_information_not_failure(self):
        call = self.call_with([row("remove_ripple", 30, ok=False), row("move", 450), row("rewrite", 2100)])
        self.assertIn("remove_ripple FAILED", self.m.ripple_each_method(call))
        self.assertEqual(self.m.ripple_native_remove(call)[0], "skip")

    def test_no_working_rung_fails(self):
        call = self.call_with([row(x, 10, ok=False) for x in ("remove_ripple", "move", "rewrite")])
        with self.assertRaises(AssertionError):
            self.m.ripple_each_method(call)

    def test_lying_rung_fails(self):
        call = self.call_with([row("remove_ripple", 120, lastClipShiftedBy=0.0), row("move", 450), row("rewrite", 2100)])
        with self.assertRaises(AssertionError):
            self.m.ripple_each_method(call)

    def test_move_check_notes_form_and_transitions(self):
        call = self.call_with([row("move", 400)])
        self.assertIn("delta form", self.m.ripple_native_move(call))
        broken = row("move", 400, transitions={"before": 2, "after": 1, "known": True, "kept": False})
        with self.assertRaises(AssertionError):
            self.m.ripple_native_move(self.call_with([broken]))

    def test_gap_and_capability_and_names(self):
        call = self.call_with([row("move", 400), {"method": "gap:move", "ms": 80, "ok": True, "shifted": 3, "exact": True}],
                              caps={"ripple_remove": "move"})
        self.assertIn("gap closed with move", self.m.ripple_close_gap(call))
        self.assertIn("confirmed", self.m.ripple_capability_agrees(call))
        self.assertIn("closed 1", self.m.ripple_names_redeclared(call))
        self.assertEqual(self.m.ripple_capability_agrees(self.call_with([], caps={}))[0], "skip")
        lying = self.call_with([row("remove_ripple", 30, ok=False)], caps={"ripple_remove": "remove_ripple"})
        with self.assertRaises(AssertionError):
            self.m.ripple_capability_agrees(lying)


if __name__ == "__main__":
    unittest.main()
