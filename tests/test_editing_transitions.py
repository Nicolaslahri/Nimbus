"""Transitions skill: planning logic (pure) and handlers against FakePremiere."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from editing import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing import transitions as T  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

FPS = 30.0


def ins_track(index, clips, transitions=(), locked=False):
    return {"index": index, "locked": locked, "clips": clips, "transitions": list(transitions)}


def roomy(n):
    return [{"head": 5.0, "tail": 5.0, "speed": 1.0} for _ in range(n)]


def fake(video=None, audio=None, ins_video=None, ins_audio=None, playhead=0.0, selected=(), qe=True):
    f = FakePremiere(make_timeline(video=video, audio=audio, playhead=playhead, selected=selected, fps=FPS))
    inspect = {"fps": FPS, "qe": qe, "tracks": {"video": ins_video or [], "audio": ins_audio or []}}
    f.on("nimbusTransitionsInspect", lambda a: inspect)

    def apply(a):
        import json
        items = json.loads(a["specJson"])["items"]
        res = []
        for i, it in enumerate(items):
            res.append({"id": i, "ok": True, "verified": True, "kind": it["kind"], "track": it["track"], "time": it["time"],
                        "name": it["name"], "frames": it["frames"], "alignment": "center", "edge": it.get("edge", False),
                        "replaced": "Cross Dissolve" if it.get("replace") else None})
        return {"results": res, "applied": len(res), "failed": 0}
    f.on("nimbusTransitionsApply", apply)
    f.on("nimbusTransitionsRemove", lambda a: {"results": [
        {"id": i, "ok": True, "verified": True, "name": "Cross Dissolve"} for i, _ in enumerate(__import__("json").loads(a["specJson"])["items"])],
        "removed": 1, "failed": 0})
    return f


THREE = [[("A", 0, 5), ("B", 5, 9), ("C", 9, 14)]]


class Pure(unittest.TestCase):
    def test_resolve_name(self):
        self.assertEqual(T.resolve_name("cross dissolves"), ("video", "Cross Dissolve"))
        self.assertEqual(T.resolve_name("Dip to Black"), ("video", "Dip to Black"))
        self.assertEqual(T.resolve_name("fade through white"), ("video", "Dip to White"))
        self.assertEqual(T.resolve_name("audio crossfade"), ("audio", "Constant Power"))
        self.assertEqual(T.resolve_name("exponential fade"), ("audio", "Exponential Fade"))
        self.assertEqual(T.resolve_name(None), ("video", "Cross Dissolve"))
        with self.assertRaises(SkillError):
            T.resolve_name("star wipe of doom")

    def test_format(self):
        self.assertEqual(T.fmt_t(12.5), "0:12.5")
        self.assertEqual(T.fmt_t(75), "1:15")
        self.assertEqual(T.fmt_d(1.0), "1 s")
        self.assertEqual(T.fmt_frames(30, 30), "1 s")
        self.assertEqual(T.fmt_frames(5, 30), "5 frames (0.17 s)")

    def js(self, ins=None, video=THREE):
        tl = make_timeline(video=video, fps=FPS)
        return T.find_junctions(tl["tracks"]["video"][0], ins, "video", FPS)

    def test_junctions_skip_gaps(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9), ("C", 10, 14)]], fps=FPS)
        js = T.find_junctions(tl["tracks"]["video"][0], None, "video", FPS)
        self.assertEqual([j["time"] for j in js], [5.0])
        edges = T.find_edges(tl["tracks"]["video"][0], "video", FPS)
        self.assertEqual(sorted((e["name"], e["side"]) for e in edges), [("A", "start"), ("B", "end"), ("C", "end"), ("C", "start")])

    def test_cap_uses_smallest_limit(self):
        ins = ins_track(0, [{"head": 9, "tail": 0.25}, {"head": 3, "tail": 9}, {"head": 9, "tail": 9}])
        j = self.js(ins)[0]
        cap, which, half = T.cap_frames(j, FPS, {}, set())
        self.assertEqual((cap, which), (15, "tail"))          # 0.25 s each side = 0.5 s = 15 frames
        j2 = self.js(ins_track(0, [{"head": 9, "tail": 9}, {"head": 0.1, "tail": 9}, {}]))[0]
        self.assertEqual(T.cap_frames(j2, FPS, {}, set())[1], "head")

    def test_cap_unknown_media_is_not_a_limit(self):
        j = self.js(ins_track(0, [{"head": 9, "tail": None}, {"head": 9, "tail": None}, {}]))[0]
        cap, which, _ = T.cap_frames(j, FPS, {}, set())       # unknown media is no limit: clip B (4 s) decides
        self.assertEqual((cap, which), (240, "rlen"))

    def test_cap_shared_clip_between_two_cuts(self):
        js = self.js(ins_track(0, roomy(3)))
        jmap = {(j["kind"], j["track"], j["left"]): j for j in js}
        planned = {("video", 0, 0), ("video", 0, 1)}
        cap, which, _ = T.cap_frames(js[0], FPS, jmap, planned)
        # clip B is 4 s and shared by two centred transitions: each may use 2 s of it, so 4 s long at most (120 frames)
        # but clip A (5 s) allows 10 s: B decides
        self.assertEqual((cap, which), (120, "rlen"))
        alone, _, _ = T.cap_frames(js[0], FPS, jmap, {("video", 0, 0)})
        self.assertEqual(alone, 240)                             # B alone: 4 s -> 8 s transition

    def test_cap_respects_existing_neighbour_transition(self):
        ins = ins_track(0, roomy(3), [{"index": 0, "name": "Cross Dissolve", "start": 8.0, "end": 10.0}])
        js = self.js(ins)
        jmap = {(j["kind"], j["track"], j["left"]): j for j in js}
        cap, which, _ = T.cap_frames(js[0], FPS, jmap, {("video", 0, 0)})
        self.assertEqual(which, "rlen")
        self.assertEqual(cap, int((4 - 1.0) * 2 * FPS))           # B loses 1 s to the transition on its far end

    def test_plan_shrink_strict_and_skips(self):
        ins = ins_track(0, [{"head": 9, "tail": 0.25}, {"head": 9, "tail": 0.0}, {"head": 9, "tail": 9}])
        js = self.js(ins)
        p = T.plan_apply(js, js, 30, FPS, "shrink", False, "Cross Dissolve")
        self.assertEqual([i["frames"] for i in p["items"]], [15])           # first cut shrinks to 0.5 s
        self.assertEqual(len(p["skipped"]), 1)                              # second cut has no tail at all
        self.assertIn("'B' has only 0.00 s", p["skipped"][0][1])
        self.assertEqual(len(p["shrunk"]), 1)
        strict = T.plan_apply(js, js, 30, FPS, "strict", False, "Cross Dissolve")
        self.assertEqual(strict["items"], [])
        self.assertEqual(len(strict["skipped"]), 2)

    def test_plan_existing_locked(self):
        ins = ins_track(0, roomy(3), [{"index": 0, "name": "Film Dissolve", "start": 4.5, "end": 5.5}], locked=False)
        js = self.js(ins)
        p = T.plan_apply(js, js, 30, FPS)
        self.assertEqual(len(p["items"]), 1)
        self.assertIn("already has Film Dissolve", p["skipped"][0][1])
        p2 = T.plan_apply(js, js, 30, FPS, replace=True, name="Dip to Black")
        self.assertEqual(len(p2["items"]), 2)
        self.assertTrue(p2["items"][0]["replace"] and not p2["items"][1]["replace"])
        locked = self.js(ins_track(0, roomy(3), locked=True))
        self.assertEqual(T.plan_apply(locked, locked, 30, FPS)["items"], [])

    def test_plan_edges(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 5.5)]], fps=FPS)
        edges = [e for e in T.find_edges(tl["tracks"]["video"][0], "video", FPS) if e["side"] == "end"]
        p = T.plan_edges(edges, 30, FPS, "Dip to Black")
        self.assertEqual(p["items"][0]["frames"], 15)          # B is only 0.5 s long
        self.assertTrue(p["items"][0]["edge"])

    def test_pick_cuts(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9), ("C", 9, 14)], [("D", 0, 5), ("E", 5, 9)]], fps=FPS, selected=("B", "C"))
        js = []
        for t in tl["tracks"]["video"]:
            js += T.find_junctions(t, None, "video", FPS)
        self.assertEqual(len(T.pick_cuts(js, "playhead", 5.2)), 1)           # selection wins over the track above
        self.assertEqual(T.pick_cuts(js, "playhead", 5.2)[0]["track"], 0)
        self.assertEqual([j["time"] for j in T.pick_cuts(js, "selection", 0)], [9.0])
        self.assertEqual(T.pick_cuts(js, "playhead", 30), [])
        self.assertEqual(len(T.pick_cuts(js, "sequence", 0)), 3)
        self.assertEqual(len(T.pick_cuts(js, "track", 0, 1)), 1)
        with self.assertRaises(SkillError):
            T.pick_cuts(js, "nonsense", 0)

    def test_pick_transitions(self):
        rows = {("video", 0): {"rows": [{"name": "X", "start": 4.5, "end": 5.5}, {"name": "Y", "start": 8.5, "end": 9.5}], "targeted": True}}
        self.assertEqual([r["name"] for r in T.pick_transitions(rows, "playhead", 5.0, [], FPS)], ["X"])
        self.assertEqual([r["name"] for r in T.pick_transitions(rows, "playhead", 8.0, [], FPS)], ["Y"])
        self.assertEqual(len(T.pick_transitions(rows, "sequence", 0, [], FPS)), 2)
        sel = [{"kind": "video", "track": 0, "start": 5.0, "end": 9.0}]
        self.assertEqual(len(T.pick_transitions(rows, "selection", 0, sel, FPS)), 2)
        self.assertEqual(T.pick_transitions(rows, "playhead", 60, [], FPS), [])


class Handlers(unittest.TestCase):
    def test_add_at_playhead_two_round_trips(self):
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))], playhead=5.1)
        HISTORY.items.clear()
        msg = run_command(*match("add a cross dissolve transition"), ctx=f.context())
        self.assertIn("Added Cross Dissolve (1 s) at 0:05 on V1", msg)
        # two bridge round trips: one batch (timeline + handles), one change
        self.assertEqual([c[0] for c in f.calls], ["nimbusBatch", "nimbusTimeline", "nimbusTransitionsInspect", "nimbusTransitionsApply"])
        item = f.called("nimbusTransitionsApply")[0]
        import json
        it = json.loads(item["specJson"])["items"][0]
        self.assertEqual((it["time"], it["start"], it["frames"], it["side"], it["clipName"]), (5.0, 0.0, 30, "end", "A"))
        self.assertEqual(HISTORY.items[-1][:2], ("Cross Dissolve", 1))

    def test_duration_phrases(self):
        import json
        for text, frames in [("add a dip to white here over half a second", 15), ("put a film dissolve here for 12 frames", 12),
                             ("add a 2 second cross dissolve", 60)]:
            f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))], playhead=5.0)
            run_command(*match(text), ctx=f.context())
            it = json.loads(f.called("nimbusTransitionsApply")[0]["specJson"])["items"][0]
            self.assertEqual(it["frames"], frames, text)

    def test_shortens_when_handles_are_short(self):
        ins = ins_track(0, [{"head": 5, "tail": 0.2}, {"head": 5, "tail": 5}, {"head": 5, "tail": 5}])
        f = fake(video=THREE, ins_video=[ins], playhead=5.0)
        msg = run_command(*match("add a cross dissolve transition"), ctx=f.context())
        self.assertIn("Shortened 1 to fit", msg)
        self.assertIn("'A' has only 0.20 s of media after its out point", msg)
        self.assertIn("Added Cross Dissolve (12 frames (0.4 s))", msg)

    def test_refuses_when_nothing_fits(self):
        ins = ins_track(0, [{"head": 5, "tail": 0.0}, {"head": 5, "tail": 5}, {"head": 5, "tail": 5}])
        f = fake(video=THREE, ins_video=[ins], playhead=5.0)
        with self.assertRaises(SkillError) as e:
            run_command(*match("add a cross dissolve transition"), ctx=f.context())
        self.assertIn("nothing added", str(e.exception))
        self.assertIn("'A' has only 0.00 s", str(e.exception))
        self.assertFalse(f.called("nimbusTransitionsApply"))

    def test_strict_skips_instead_of_shrinking(self):
        ins = ins_track(0, [{"head": 5, "tail": 0.2}, {"head": 5, "tail": 5}, {"head": 5, "tail": 5}])
        f = fake(video=THREE, ins_video=[ins], playhead=5.0)
        with self.assertRaises(SkillError):
            run_tool("transitions_apply", {"name": "Cross Dissolve", "fit": "strict"}, f.context())

    def test_no_cut_near_playhead(self):
        f = fake(video=[[("A", 0, 5), ("B", 5, 20)]], ins_video=[ins_track(0, roomy(2))], playhead=9.0)
        with self.assertRaises(SkillError) as e:
            run_command(*match("add a cross dissolve transition"), ctx=f.context())
        self.assertIn("nearest is at 0:05", str(e.exception))

    def test_all_cuts_and_approval(self):
        clips = [[(f"c{i}", i * 2, i * 2 + 2) for i in range(14)]]
        f = fake(video=clips, ins_video=[ins_track(0, roomy(14))])
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("add a cross dissolve to every cut"), ctx=f.context())
        self.assertIn("13 cuts", e.exception.summary)
        self.assertFalse(f.called("nimbusTransitionsApply"))
        ctx = f.context(approved=True)
        msg = run_command(*match("add a cross dissolve to every cut"), ctx=ctx)
        self.assertIn("Added 13 transitions", msg)
        import json
        items = json.loads(f.called("nimbusTransitionsApply")[0]["specJson"])["items"]
        # clips are 2 s: each is shared by two cuts, so a 1 s transition (0.5 s per side) fits unchanged
        self.assertEqual({i["frames"] for i in items}, {30})

    def test_all_cuts_small_set_on_track(self):
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))])
        msg = run_command(*match("dissolve all cuts on v1"), ctx=f.context())
        self.assertIn("Added 2 transitions", msg)

    def test_selected_and_skip_existing(self):
        ins = ins_track(0, roomy(3), [{"index": 0, "name": "Cross Dissolve", "start": 4.5, "end": 5.5}])
        f = fake(video=THREE, ins_video=[ins], selected=("A", "B", "C"))
        msg = run_command(*match("dip to white on the selected cuts for 1 second"), ctx=f.context())
        self.assertIn("Added Dip to White", msg)
        self.assertIn("Skipped 1", msg)
        self.assertIn("already has Cross Dissolve", msg)

    def test_audio_crossfade(self):
        f = fake(audio=THREE, ins_audio=[ins_track(0, roomy(3))], playhead=9.0)
        msg = run_command(*match("add a constant power transition"), ctx=f.context())
        self.assertIn("Added Constant Power", msg)
        self.assertIn("on A1", msg)

    def test_both_kinds(self):
        f = fake(video=THREE, audio=THREE, ins_video=[ins_track(0, roomy(3))], ins_audio=[ins_track(0, roomy(3))], playhead=5.0)
        msg = run_tool("transitions_apply", {"name": "Cross Dissolve", "kind": "both"}, f.context())
        self.assertIn("Cross Dissolve", msg)
        self.assertIn("Constant Power", msg)
        self.assertIn("V1", msg)
        self.assertIn("A1", msg)

    def test_wrong_kind_is_explained(self):
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))], playhead=5.0)
        with self.assertRaises(SkillError):
            run_tool("transitions_apply", {"name": "Constant Power", "kind": "video"}, f.context())

    def test_edge_dip_from_black(self):
        f = fake(video=[[("A", 0, 5), ("B", 5, 9)]], ins_video=[ins_track(0, roomy(2))], playhead=1.0)
        msg = run_tool("transitions_apply", {"name": "Dip to Black", "at": "start", "seconds": 0.5}, f.context())
        self.assertIn("Added Dip to Black (0.5 s)", msg)
        import json
        it = json.loads(f.called("nimbusTransitionsApply")[0]["specJson"])["items"][0]
        self.assertEqual((it["side"], it["time"], it["edge"], it["frames"]), ("start", 0.0, True, 15))

    def test_qe_missing(self):
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))], playhead=5.0, qe=False)
        with self.assertRaises(SkillError) as e:
            run_command(*match("add a cross dissolve transition"), ctx=f.context())
        self.assertIn("QE", str(e.exception))

    def test_premiere_failure_is_reported_not_claimed(self):
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))], playhead=5.0)
        f.on("nimbusTransitionsApply", {"results": [{"id": 0, "ok": False, "error": "Premiere rejected the transition"}], "applied": 0, "failed": 1})
        HISTORY.items.clear()
        with self.assertRaises(SkillError) as e:
            run_command(*match("add a cross dissolve transition"), ctx=f.context())
        self.assertIn("Premiere rejected", str(e.exception))
        self.assertEqual(HISTORY.items, [])

    def test_remove_here_and_all(self):
        rows = [{"index": 0, "name": "Cross Dissolve", "start": 4.5, "end": 5.5}, {"index": 1, "name": "Film Dissolve", "start": 8.5, "end": 9.5}]
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3), rows)], playhead=5.0)
        msg = run_command(*match("remove the transition"), ctx=f.context())
        self.assertIn("Removed Cross Dissolve at 0:04.5 on V1", msg)
        f2 = fake(video=THREE, ins_video=[ins_track(0, roomy(3), rows)])
        msg = run_command(*match("remove all transitions"), ctx=f2.context())
        self.assertIn("Removed 2 transitions", msg)

    def test_remove_many_needs_approval(self):
        rows = [{"index": i, "name": "Cross Dissolve", "start": i * 2 + 1.5, "end": i * 2 + 2.5} for i in range(5)]
        f = fake(video=[[(f"c{i}", i * 2, i * 2 + 2) for i in range(6)]], ins_video=[ins_track(0, roomy(6), rows)])
        with self.assertRaises(NeedsApproval):
            run_command(*match("remove all transitions"), ctx=f.context())

    def test_remove_none(self):
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3))], playhead=5.0)
        with self.assertRaises(SkillError):
            run_command(*match("remove the transition"), ctx=f.context())

    def test_list_used_and_installed(self):
        rows = [{"index": 0, "name": "Cross Dissolve", "start": 4.5, "end": 5.5}]
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3), rows)])
        msg = run_command(*match("list the transitions"), ctx=f.context())
        self.assertIn("1 transition: 1 Cross Dissolve", msg)
        self.assertIn("V1 0:04.5: Cross Dissolve 1 s", msg)
        f.on("nimbusTransitionsInstalled", {"video": ["Cross Dissolve", "Wipe"], "audio": ["Constant Power"]})
        msg = run_command(*match("list installed transitions"), ctx=f.context())
        self.assertIn("2 video and 1 audio", msg)
        self.assertIn("Missing: Dip to Black", msg)

    def test_check_handles(self):
        ins = ins_track(0, [{"head": 5, "tail": 0.2}, {"head": 5, "tail": 5}, {"head": 5, "tail": 5}])
        f = fake(video=THREE, ins_video=[ins], playhead=5.0)
        msg = run_command(*match("check the handles"), ctx=f.context())
        self.assertIn("0 cuts fit, 1 cannot", msg)
        self.assertIn("only 12 frames (0.4 s) fits", msg)
        self.assertFalse(f.called("nimbusTransitionsApply"))
        msg = run_tool("transitions_check", {"scope": "sequence", "seconds": 0.2}, f.context())
        self.assertIn("2 cuts fit", msg)

    def test_retime_keeps_transition_kind(self):
        import json
        rows = [{"index": 0, "name": "Film Dissolve", "start": 4.5, "end": 5.5}]
        f = fake(video=THREE, ins_video=[ins_track(0, roomy(3), rows)], playhead=5.0)
        HISTORY.items.clear()
        run_command(*match("make the transition 2 seconds"), ctx=f.context())
        it = json.loads(f.called("nimbusTransitionsApply")[0]["specJson"])["items"][0]
        self.assertEqual((it["name"], it["frames"], it["replace"]), ("Film Dissolve", 60, True))
        self.assertEqual(HISTORY.items[-1][1], 2)       # remove + add = two Premiere undo steps


if __name__ == "__main__":
    unittest.main()
