"""Selection skill: pure planning, command routing, and handlers against FakePremiere (no Premiere needed)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import selection as S  # noqa: E402
from editing.core import SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def tl(**kw):
    return make_timeline(video=[[("Intro", 0, 5), ("Drone 1", 5, 9), ("Drone 2", 9, 12)], [("Title", 2, 6)]],
                         audio=[[("Intro", 0, 5), ("Drone 1", 5, 9)], [("Music", 0, 12)]], playhead=6.0, **kw)


class FakeSelection:
    """A FakePremiere whose nimbusSelectionApply behaves like selection.jsx on the fake timeline."""

    def __init__(self, timeline, link_video_audio=False, labels=None, fail_keys=()):
        self.fake = FakePremiere(timeline)
        self.link, self.labels, self.fail = link_video_audio, labels or {}, set(fail_keys)
        self.fake.on("nimbusSelectionApply", self.apply)
        self.fake.on("nimbusSelectionState", self.state)

    def rows(self, timeline=None):
        out = []
        for kind in ("video", "audio"):
            for t in self.fake.timeline["tracks"][kind]:
                for c in t["clips"]:
                    if c["selected"]:
                        out.append({"kind": kind, "track": t["index"], "index": c["index"], "name": c["name"],
                                    "start": c["start"], "end": c["end"], "label": self.labels.get((kind, t["index"], c["index"]), -1)})
        return out

    def state(self, a):
        return {"playhead": 0, "count": len(self.rows()), "selected": self.rows()}

    def apply(self, a):
        spec = json.loads(a["specJson"])
        T = self.fake.timeline["tracks"]
        if spec.get("clear"):
            for k in T:
                for t in T[k]:
                    for c in t["clips"]:
                        c["selected"] = False
        want = {(c["kind"], c["track"], c["index"]) for c in spec["clips"]}
        lab = spec.get("label")
        if lab:
            want |= {key for key, v in self.labels.items() if v in lab["indices"]
                     and (not lab["kind"] or lab["kind"] == key[0]) and (lab["track"] < 0 or lab["track"] == key[1])}
        for key in want - self.fail:
            T[key[0]][key[1]]["clips"][key[2]]["selected"] = True
            if self.link and key[0] == "video":    # linked selection drags the matching audio clip along
                nm = T[key[0]][key[1]]["clips"][key[2]]["name"]
                for c in T["audio"][0]["clips"]:
                    if c["name"] == nm:
                        c["selected"] = True
        rows = self.rows()
        matched = sum(1 for r in rows if (r["kind"], r["track"], r["index"]) in want)
        return {"requested": len(want), "matched": matched, "failed": [], "labelsSupported": True,
                "count": len(rows), "selected": rows, "verified": matched == len(want)}


class Pure(unittest.TestCase):
    def test_under_prefers_top_video(self):
        rows, _ = S.plan_under(tl(), 3.0)
        self.assertEqual([(r["kind"], r["track"], r["name"]) for r in rows], [("video", 1, "Title")])

    def test_under_on_track_and_edges(self):
        self.assertEqual(S.plan_under(tl(), 5.0, "video", 0)[0][0]["name"], "Drone 1")   # a cut belongs to the next clip
        self.assertEqual(S.plan_under(tl(), 5.0, "video", 1)[0], [{"kind": "video", "track": 1, "index": 0, "name": "Title", "start": 2.0, "end": 6.0}])
        self.assertEqual(S.plan_under(tl(), 13.0)[0], [])

    def test_under_falls_back_to_audio_and_every_track(self):
        t = make_timeline(video=[[]], audio=[[("M", 0, 4)]])
        self.assertEqual(S.plan_under(t, 1.0)[0][0]["kind"], "audio")
        self.assertEqual(len(S.plan_under(tl(), 3.0, every_track=True)[0]), 4)

    def test_after_includes_clip_under_playhead(self):
        names = [r["name"] for r in S.plan_after(tl(), 6.0, "video", 0)[0]]
        self.assertEqual(names, ["Drone 1", "Drone 2"])
        self.assertEqual(len(S.plan_after(tl(), 6.0)[0]), 2 + 0 + 1 + 1)   # V1 x2, V2 title ends at 6 (no), A1 Drone 1, A2 Music
        self.assertEqual(S.plan_after(tl(), 12.0)[0], [])

    def test_before(self):
        self.assertEqual([r["name"] for r in S.plan_before(tl(), 5.0, "video", 0)[0]], ["Intro"])

    def test_locked_tracks_are_skipped_and_counted(self):
        t = tl()
        t["tracks"]["video"][1]["locked"] = True
        rows, skipped = S.plan_all(t)
        self.assertEqual(skipped, 1)
        self.assertNotIn("Title", [r["name"] for r in rows])

    def test_range_overlap(self):
        names = [r["name"] for r in S.plan_range(tl(), 5.5, 9.5, "video", 0)[0]]
        self.assertEqual(names, ["Drone 1", "Drone 2"])

    def test_invert(self):
        t = make_timeline(video=[[("A", 0, 1), ("B", 1, 2)]], selected=("A",))
        self.assertEqual([r["name"] for r in S.plan_invert(t)[0]], ["B"])

    def test_name_exact_beats_partial(self):
        rows, _, how = S.plan_name(tl(), "intro")
        self.assertEqual((how, len(rows)), ("exactly", 2))
        rows, _, how = S.plan_name(tl(), "drone")
        self.assertEqual((how, len(rows)), ("containing", 3))   # video x2 + audio Drone 1
        with self.assertRaises(SkillError):
            S.plan_name(tl(), "  ")

    def test_name_matches_file_name(self):
        t = make_timeline(video=[[{"name": "Clip A", "start": 0, "end": 2, "mediaPath": "/m/Beach_Day.mp4"}]])
        self.assertEqual(len(S.plan_name(t, "beach")[0]), 1)

    def test_labels(self):
        self.assertEqual(S.label_index("Green"), 13)
        self.assertEqual(S.label_index("red"), 6)
        self.assertEqual(S.label_index("light blue"), 4)
        self.assertIsNone(S.label_index("chartreuse"))

    def test_summarize(self):
        self.assertEqual(S.summarize([]), "Nothing is selected")
        one = S.summarize([{"kind": "video", "track": 1, "index": 0, "name": "Title", "start": 2.0, "end": 6.0}])
        self.assertEqual(one, "1 clip selected: 1 on V2, 2.0s to 6.0s (Title)")
        many = [{"kind": "video", "track": 0, "index": i, "name": f"C{i}", "start": i * 10.0, "end": i * 10.0 + 5} for i in range(6)]
        many.append({"kind": "audio", "track": 0, "index": 0, "name": "C0", "start": 0.0, "end": 5.0})
        s = S.summarize(many)
        self.assertIn("7 clips selected: 6 on V1, 1 on A1", s)
        self.assertIn("and 2 more", s)

    def test_fmt_time(self):
        self.assertEqual(S.fmt_time(65.25), "1:05.2")
        self.assertEqual(S.fmt_time(3725.0), "1:02:05.0")


class Routing(unittest.TestCase):
    def test_phrases(self):
        cases = {
            "select the clip under the playhead on v2": ("selection_under_playhead", {"trk": "v2"}),
            "select all on a1": ("selection_all", {"trk": "a1"}),
            "select all video clips": ("selection_all", {"kind2": "video"}),
            "select everything after the playhead on video": ("selection_after_playhead", {"kind": "video"}),
            "track select forward on v1": ("selection_after_playhead", {"trk": "v1"}),
            "deselect all": ("selection_clear", {}),
            "select clips named interview": ("selection_named", {"name": "interview"}),
            "select all green label clips": ("selection_by_label", {"color": "green"}),
            "what's selected": ("selection_info", {}),
            "invert selection": ("selection_invert", {}),
        }
        for text, (name, slots) in cases.items():
            got = match(text)
            self.assertIsNotNone(got, text)
            self.assertEqual((got[0].name, got[1]), (name, slots), text)

    def test_registered(self):
        self.assertIn("selection_select", editing.TOOLS)
        self.assertIn("selection_info", editing.TOOLS)
        self.assertEqual([c.name for c in editing.COMMANDS if not c.examples], [])


class Handlers(unittest.TestCase):
    def go(self, text, fs):
        c, slots = match(text)
        return run_command(c, slots, ctx=fs.fake.context())

    def test_under_playhead_selects_and_verifies(self):
        fs = FakeSelection(tl())
        fs.fake.timeline["playhead"] = 3.0
        msg = self.go("select the clip under the playhead", fs)
        self.assertEqual(msg, "Selected Title on V2")
        self.assertEqual([(r["kind"], r["name"]) for r in fs.rows()], [("video", "Title")])

    def test_one_apply_call_and_two_round_trips(self):
        fs = FakeSelection(tl())
        self.go("select all on v1", fs)
        self.assertEqual(len(fs.fake.calls), 2)   # timeline + apply
        self.assertEqual(len(fs.fake.called("nimbusSelectionApply")), 1)

    def test_under_playhead_on_empty_track(self):
        fs = FakeSelection(tl())
        with self.assertRaisesRegex(SkillError, "no clip under the playhead on V2"):
            t = fs.fake.timeline
            t["playhead"] = 8.0
            self.go("select the clip under the playhead on v2", fs)

    def test_linked_audio_is_reported_not_hidden(self):
        fs = FakeSelection(tl(), link_video_audio=True)
        msg = self.go("select the clip on v1", fs)
        self.assertEqual(msg, "Selected Drone 1 on V1 (plus 1 linked)")

    def test_all_on_track_counts(self):
        fs = FakeSelection(tl())
        self.assertEqual(self.go("select all on v1", fs), "Selected 3 clips on V1")

    def test_missing_track(self):
        fs = FakeSelection(tl())
        with self.assertRaisesRegex(SkillError, "no V5"):
            self.go("select all on v5", fs)

    def test_after_playhead(self):
        fs = FakeSelection(tl())
        msg = self.go("track select forward", fs)
        self.assertTrue(msg.startswith("Selected 4 clips from the playhead (6.0s) onward"), msg)

    def test_nothing_after(self):
        fs = FakeSelection(tl())
        fs.fake.timeline["playhead"] = 20.0
        with self.assertRaisesRegex(SkillError, "no clips after the playhead"):
            self.go("track select forward", fs)

    def test_not_verified_is_not_claimed(self):
        fs = FakeSelection(tl(), fail_keys={("video", 0, 1)})
        msg = self.go("select all on v1", fs)
        self.assertTrue(msg.startswith("Only 2 of 3 clips"), msg)
        self.assertNotIn("Selected 3", msg)

    def test_locked_skipped_in_report(self):
        t = tl()
        t["tracks"]["video"][1]["locked"] = True
        fs = FakeSelection(t)
        self.assertIn("skipped 1 clip on locked tracks", self.go("select all video clips", fs))

    def test_deselect(self):
        fs = FakeSelection(tl(selected=("Intro",)))
        self.assertEqual(self.go("deselect all", fs), "Deselected 2 clips")
        self.assertEqual(fs.rows(), [])
        self.assertEqual(self.go("deselect all", fs), "Nothing was selected")

    def test_deselect_failure_is_reported(self):
        fs = FakeSelection(tl(selected=("Intro",)))
        fs.fake.on("nimbusSelectionApply", lambda a: {"requested": 0, "matched": 0, "count": 2, "selected": [], "verified": True})
        self.assertIn("still show as selected", self.go("deselect all", fs))

    def test_name(self):
        fs = FakeSelection(tl())
        msg = self.go("select clips named drone", fs)
        self.assertEqual(msg, 'Selected 3 clips named containing "drone"')
        with self.assertRaisesRegex(SkillError, "no clip is named like"):
            self.go("select clips named zebra", fs)

    def test_label(self):
        fs = FakeSelection(tl(), labels={("video", 0, 0): 13, ("video", 0, 2): 13, ("video", 1, 0): 6})
        self.assertEqual(self.go("select all green label clips", fs), "Selected 2 clips with the Green label")
        self.assertEqual(self.go("select clips labeled rose on v2", fs), "Selected 1 clip with the Rose label on V2")
        with self.assertRaisesRegex(SkillError, "no clips on the timeline have the Mango"):
            self.go("select clips labeled mango", fs)

    def test_label_unsupported(self):
        fs = FakeSelection(tl())
        fs.fake.on("nimbusSelectionApply", lambda a: {"requested": 0, "matched": 0, "count": 0, "selected": [], "labelsSupported": False, "verified": True})
        with self.assertRaisesRegex(SkillError, "does not tell me clip label"):
            self.go("select clips labeled green", fs)

    def test_range_uses_in_out(self):
        t = tl()
        t["inPoint"], t["outPoint"] = 5.0, 9.0
        fs = FakeSelection(t)
        self.assertIn("Selected 4 clips between 5.0s and 9.0s", self.go("select clips between in and out", fs))

    def test_invert(self):
        fs = FakeSelection(make_timeline(video=[[("A", 0, 1), ("B", 1, 2), ("C", 2, 3)]], selected=("A",)))
        self.assertIn("Selected 2 clips", self.go("invert the selection", fs))
        self.assertEqual([r["name"] for r in fs.rows()], ["B", "C"])

    def test_info(self):
        fs = FakeSelection(tl(selected=("Intro", "Music")), labels={("video", 0, 0): 13})
        msg = self.go("what is selected", fs)
        self.assertIn("3 clips selected: 1 on V1, 1 on A1, 1 on A2", msg)
        self.assertIn("Labels: 1 Green", msg)
        fs2 = FakeSelection(tl())
        self.assertEqual(self.go("what is selected", fs2), "Nothing is selected")

    def test_changes_leave_no_undo_history(self):
        before = len(editing.HISTORY.items)
        fs = FakeSelection(tl())
        self.go("select all on v1", fs)
        self.assertEqual(len(editing.HISTORY.items), before)


class Tool(unittest.TestCase):
    def test_tool_modes(self):
        fs = FakeSelection(tl())
        ctx = fs.fake.context()
        self.assertIn("Selected 2 clips", run_tool("selection_select", {"mode": "after_playhead", "track": "v1"}, ctx=ctx))
        self.assertIn("Selected 2 clips", run_tool("selection_select", {"mode": "name", "name": "Intro"}, ctx=fs.fake.context()))
        self.assertIn("Selected 7 clips", run_tool("selection_select", {"mode": "range", "start": 4, "end": 10}, ctx=fs.fake.context()))
        self.assertIn("clip", run_tool("selection_info", {}, ctx=fs.fake.context()))
        with self.assertRaises(SkillError):
            run_tool("selection_select", {"mode": "bogus"}, ctx=fs.fake.context())
        with self.assertRaises(SkillError):
            run_tool("selection_select", {"mode": "name"}, ctx=fs.fake.context())


if __name__ == "__main__":
    unittest.main()
