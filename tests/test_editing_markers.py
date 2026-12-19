"""Markers skill: pure logic (selection, YouTube text, chapter planning, word mapping) and handlers on FakePremiere."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import markers as M  # noqa: E402
from editing.core import HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

TYPES = {"comment": "comment", "chapter": "chapter", "segmentation": "segmentation", "weblink": "weblink"}


def mk(index, start, name="", color=0, type_="comment", comment="", end=None):
    end = start if end is None else end
    return {"index": index, "name": name, "comment": comment, "start": start, "end": end,
            "duration": max(0, end - start), "color": color, "type": type_}


class FakeMarkers(FakePremiere):
    """A tiny marker store behind nimbusMarkersList/Add/Edit, with the same shapes as markers.jsx."""

    def __init__(self, markers=(), can_type=True, **kw):
        super().__init__(**kw)
        self.markers = [dict(m) for m in markers]
        self.can_type = can_type
        self.on("nimbusMarkersList", self._list).on("nimbusMarkersAdd", self._add).on("nimbusMarkersEdit", self._edit)

    def _sort(self):
        self.markers.sort(key=lambda m: m["start"])
        for i, m in enumerate(self.markers):
            m["index"] = i

    def _list(self, a):
        self._sort()
        return {"fps": self.timeline["fps"], "count": len(self.markers), "markers": [dict(m) for m in self.markers]}

    def _add(self, a):
        before = len(self.markers)
        res = []
        for w in a["markers"]:
            ok_kind = True if w["kind"] == "comment" else (self.can_type or None)
            self.markers.append(mk(0, w["time"], w["name"], w["color"], w["kind"] if self.can_type else "comment",
                                   w["comment"], w["time"] + w["duration"]))
            res.append({"ok": True, "colorOk": True, "kindOk": True if self.can_type or w["kind"] == "comment" else False})
        self._sort()
        return {"before": before, "after": len(self.markers), "created": len(res), "results": res, "verified": True}

    def _edit(self, a):
        p = a
        self._sort()
        res, picked = [], []
        for t in p["targets"]:
            m = self.markers[t["index"]]
            assert abs(m["start"] - t["start"]) < 0.05
            row = {"index": t["index"], "ok": True}
            if p.get("remove"):
                picked.append(m)
            else:
                s = p.get("set", {})
                for k_in, k_out in (("name", "name"), ("comment", "comment"), ("color", "color")):
                    if k_in in s:
                        m[k_out] = s[k_in]
                if "kind" in s:
                    if self.can_type:
                        m["type"] = s["kind"]
                    else:
                        row["kindOk"] = False
            res.append(row)
        before = len(self.markers)
        for m in picked:
            self.markers.remove(m)
        return {"before": before, "after": len(self.markers), "removed": len(picked), "results": res, "verified": True}


def ctx_for(markers=(), playhead=0.0, **kw):
    fake = FakeMarkers(markers, timeline=make_timeline(video=[[("A", 0, 60), ("B", 60, 120)]], audio=[[("A", 0, 120)]],
                                                       playhead=playhead), **kw)
    return fake, fake.context()


class Pure(unittest.TestCase):
    def test_colors_and_kinds(self):
        self.assertEqual(M.parse_color("Red marker"), 1)
        self.assertEqual(M.parse_color(7), 7)
        self.assertEqual(M.parse_color(None), None)
        with self.assertRaises(SkillError):
            M.parse_color("mauve")
        with self.assertRaises(SkillError):
            M.parse_color(9)
        self.assertEqual(M.parse_kind("Chapters"), "chapter")
        self.assertEqual(M.parse_kind("note"), "comment")

    def test_select(self):
        ms = [mk(0, 5, "intro", 6, "chapter"), mk(1, 30, "Fix audio", 1), mk(2, 31, "logo", 1), mk(3, 90, "end", 0)]
        names = lambda r: [m["name"] for m in r]  # noqa: E731
        self.assertEqual(names(M.select_markers(ms, "here", 30.2)), ["Fix audio"])
        self.assertEqual(names(M.select_markers(ms, None, 30.9)), ["logo"])
        self.assertEqual(M.select_markers(ms, "here", 60.0), [])
        self.assertEqual(names(M.select_markers(ms, "red")), ["Fix audio", "logo"])
        self.assertEqual(names(M.select_markers(ms, "red markers")), ["Fix audio", "logo"])
        self.assertEqual(names(M.select_markers(ms, "#3")), ["logo"])
        self.assertEqual(names(M.select_markers(ms, "chapters")), ["intro"])
        self.assertEqual(names(M.select_markers(ms, "audio")), ["Fix audio"])
        self.assertEqual(len(M.select_markers(ms, "all")), 4)
        self.assertEqual(M.select_markers(ms, "#9"), [])

    def test_range_marker_under_playhead(self):
        ms = [mk(0, 10, "span", 0, end=20), mk(1, 18, "near", 0)]
        self.assertEqual(M.select_markers(ms, "here", 15.0)[0]["name"], "span")

    def test_youtube_text(self):
        ms = [mk(0, 0, "Intro", 6, "chapter"), mk(1, 75.4, "Setup", 6, "chapter"), mk(2, 400, "Wrap up", 6, "chapter"),
              mk(3, 12, "note", 1)]
        text, notes = M.youtube_chapters(ms)
        self.assertEqual(text, "00:00 Intro\n01:15 Setup\n06:40 Wrap up")
        self.assertEqual(notes, [])

    def test_youtube_adds_zero_and_hours(self):
        ms = [mk(0, 30, "A", 6, "chapter"), mk(1, 100, "B", 6, "chapter"), mk(2, 3700, "C", 6, "chapter")]
        text, notes = M.youtube_chapters(ms)
        self.assertEqual(text.splitlines()[0], "0:00:00 Intro")
        self.assertEqual(text.splitlines()[-1], "1:01:40 C")
        self.assertTrue(any("00:00" in n for n in notes))

    def test_youtube_short_and_too_few(self):
        ms = [mk(0, 0, "A", 6, "chapter"), mk(1, 5, "B", 6, "chapter")]
        text, notes = M.youtube_chapters(ms)
        self.assertEqual(text, "00:00 A")
        self.assertTrue(any("under 10" in n for n in notes) and any("at least 3" in n for n in notes))

    def test_youtube_falls_back_to_named_markers(self):
        text, notes = M.youtube_chapters([mk(0, 0, "One"), mk(1, 20, ""), mk(2, 40, "Three")])
        self.assertEqual(text, "00:00 One\n00:40 Three")
        self.assertTrue(any("no chapter markers" in n for n in notes))
        with self.assertRaises(SkillError):
            M.youtube_chapters([])

    def test_fallback_note_counts_as_chapter(self):
        self.assertTrue(M.is_chapter(mk(0, 1, "x", comment=M.FALLBACK_NOTE)))

    def test_map_words_uses_in_point_speed_and_dedupes(self):
        tl = make_timeline(video=[[{"name": "V", "start": 10, "end": 20, "inPoint": 4, "outPoint": 24, "speed": 2.0,
                                   "mediaPath": "/m/a.mp4"}]],
                           audio=[[{"name": "V", "start": 10, "end": 20, "inPoint": 4, "outPoint": 24, "speed": 2.0,
                                    "mediaPath": "/m/a.mp4"}]])
        words = [{"w": "early", "s": 1, "e": 2}, {"w": "hello", "s": 6, "e": 7}, {"w": "late", "s": 30, "e": 31}]
        out = M.map_words(tl, {"/m/a.mp4": words})
        self.assertEqual(len(out), 1)                       # video half is not counted again
        self.assertEqual((out[0]["w"], out[0]["s"], out[0]["e"]), ("hello", 11.0, 11.5))

    def test_map_words_skips_muted_and_disabled(self):
        tl = make_timeline(audio=[[{"name": "A", "start": 0, "end": 10, "mediaPath": "/m/a.mp4", "enabled": False}]])
        self.assertEqual(M.map_words(tl, {"/m/a.mp4": [{"w": "x", "s": 1, "e": 2}]}), [])
        tl = make_timeline(audio=[[("A", 0, 10)]])
        tl["tracks"]["audio"][0]["muted"] = True
        self.assertEqual(M.map_words(tl, {"/media/A.mp4": [{"w": "x", "s": 1, "e": 2}]}), [])


def talk(topics, sentences_per_topic=8, words_per_sentence=11):
    """Fake speech: each topic is a run of sentences about one subject; the next topic starts after a longer pause
    with an 'Okay so now' opener. Every word lasts 0.3 s."""
    words, t = [], 0.0
    for ti, vocab in enumerate(topics):
        for si in range(sentences_per_topic):
            toks = ["Okay", "so", "now"] if (si == 0 and ti) else []
            toks += [vocab[(si + k) % len(vocab)] for k in range(words_per_sentence - len(toks))]
            toks[-1] += "."
            for w in toks:
                words.append({"w": w, "s": t, "e": t + 0.3})
                t += 0.3
            t += 1.5 if si == sentences_per_topic - 1 else 0.5
    return words, t


class Chapters(unittest.TestCase):
    TOPICS = [["camera", "lens", "focus", "sensor", "aperture"], ["editing", "timeline", "premiere", "cuts", "clips"],
              ["export", "codec", "bitrate", "render", "upload"], ["audio", "microphone", "noise", "mixing", "levels"]]

    def test_finds_topic_changes(self):
        words, total = talk(self.TOPICS)
        chapters, notes = M.plan_chapters(words, total + 5, count=4)
        self.assertEqual(len(chapters), 4)
        self.assertEqual(chapters[0]["time"], 0.0)
        self.assertEqual(chapters[0]["title"], "Intro")
        # each real change in subject is found within a few seconds (blocks last about total/4)
        block = total / 4
        for i, ch in enumerate(chapters[1:], 1):
            self.assertAlmostEqual(ch["time"], i * block, delta=block * 0.2)
        self.assertTrue(all(chapters[i]["time"] < chapters[i + 1]["time"] for i in range(3)))
        self.assertTrue(any(w in chapters[1]["title"].lower() for w in self.TOPICS[1]), chapters[1]["title"])

    def test_titles_given_by_ai(self):
        words, total = talk(self.TOPICS)
        chapters, _ = M.plan_chapters(words, total + 5, titles=["Camera", "Edit", "Export", "Sound"])
        self.assertEqual([c["title"] for c in chapters], ["Camera", "Edit", "Export", "Sound"])
        self.assertEqual(chapters[0]["time"], 0.0)

    def test_titles_more_than_topic_changes_still_get_times(self):
        words, total = talk(self.TOPICS[:2])
        chapters, notes = M.plan_chapters(words, total + 5, titles=["a", "b", "c", "d"])
        times = [c["time"] for c in chapters]
        self.assertEqual(times, sorted(times))
        self.assertGreaterEqual(len(chapters), 3)

    def test_too_short_or_silent(self):
        with self.assertRaises(SkillError):
            M.plan_chapters([{"w": "hi.", "s": 0, "e": 1}], 20)
        with self.assertRaises(SkillError):
            M.plan_chapters([{"w": "hi.", "s": 0, "e": 1}], 120)

    def test_minimum_spacing(self):
        words, total = talk(self.TOPICS)
        chapters, _ = M.plan_chapters(words, total + 5, count=4)
        gaps = [b["time"] - a["time"] for a, b in zip(chapters, chapters[1:])]
        self.assertGreater(min(gaps), 10)


class Handlers(unittest.TestCase):
    def test_add_colored_marker_at_playhead(self):
        fake, ctx = ctx_for(playhead=12.0)
        cmd, slots = match("add a red marker called fix audio")
        self.assertEqual(cmd.name, "markers_add_colored")
        msg = run_command(cmd, slots, ctx)
        self.assertIn("red marker", msg)
        self.assertIn("fix audio", msg)
        self.assertIn("0:12", msg)
        sent = fake.called("nimbusMarkersAdd")[0]["markers"][0]
        self.assertEqual((sent["time"], sent["color"], sent["name"], sent["kind"]), (12.0, 1, "fix audio", "comment"))
        self.assertEqual(len(fake.markers), 1)

    def test_range_marker(self):
        fake, ctx = ctx_for(playhead=3.0)
        msg = run_command(*match("put a yellow marker for ten seconds"), ctx=ctx)
        self.assertIn("for 10 s", msg)
        self.assertEqual(fake.markers[0]["end"], 13.0)

    def test_chapter_marker_here_is_blue_chapter(self):
        fake, ctx = ctx_for(playhead=20.0)
        msg = run_command(*match("add a chapter marker here called intro"), ctx=ctx)
        self.assertIn("chapter marker", msg)
        self.assertEqual((fake.markers[0]["type"], fake.markers[0]["color"], fake.markers[0]["name"]), ("chapter", 6, "intro"))

    def test_chapter_fallback_when_premiere_cannot_set_type(self):
        fake, ctx = ctx_for(playhead=20.0, can_type=False)
        run_command(*match("add a chapter called pricing"), ctx=ctx)
        self.assertEqual(fake.markers[0]["comment"], M.FALLBACK_NOTE)
        self.assertTrue(M.is_chapter(fake.markers[0]))

    def test_comment_marker(self):
        fake, ctx = ctx_for(playhead=5.0)
        run_command(*match("leave a note here saying fix the audio"), ctx=ctx)
        self.assertEqual(fake.markers[0]["comment"], "fix the audio")

    def test_history_gets_one_group(self):
        HISTORY.items.clear()
        fake, ctx = ctx_for(playhead=1.0)
        run_command(*match("add a blue marker"), ctx=ctx)
        self.assertEqual([(l, n) for l, n, _ in HISTORY.items], [("Add comment marker", 1)])

    def test_list(self):
        fake, ctx = ctx_for([mk(0, 5, "a", 1), mk(1, 65, "b", 6, "chapter")])
        msg = run_command(*match("list my markers"), ctx=ctx)
        self.assertTrue(msg.startswith("2 markers:"))
        self.assertIn("1:05 b [blue, chapter]", msg)
        self.assertIn("1 marker:", run_command(*match("show me the red markers"), ctx=ctx))
        self.assertEqual(run_command(*match("what markers do i have"), ctx=ctx_for()[1]), "No markers on this sequence")

    def test_delete_here_and_by_number(self):
        fake, ctx = ctx_for([mk(0, 5, "a"), mk(1, 40, "b")], playhead=5.2)
        self.assertIn("Deleted marker", run_command(*match("delete the marker here"), ctx=ctx))
        self.assertEqual([m["name"] for m in fake.markers], ["b"])
        fake, ctx = ctx_for([mk(0, 5, "a"), mk(1, 40, "b")])
        run_command(*match("remove marker 2"), ctx=ctx)
        self.assertEqual([m["name"] for m in fake.markers], ["a"])

    def test_delete_nothing_here(self):
        fake, ctx = ctx_for([mk(0, 50, "a")], playhead=1.0)
        with self.assertRaises(SkillError):
            run_command(*match("delete this marker"), ctx=ctx)

    def test_delete_all_needs_approval_then_works(self):
        ms = [mk(i, i * 5, f"m{i}") for i in range(6)]
        fake, ctx = ctx_for(ms)
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("delete all markers"), ctx=ctx)
        self.assertIn("6", e.exception.summary)
        self.assertEqual(len(fake.markers), 6)
        ctx2 = fake.context(approved=True)
        self.assertEqual(run_command(*match("delete all markers"), ctx=ctx2), "Deleted 6 markers")
        self.assertEqual(fake.markers, [])

    def test_delete_by_color_small_set_no_approval(self):
        fake, ctx = ctx_for([mk(0, 1, "a", 1), mk(1, 2, "b", 0), mk(2, 3, "c", 1)])
        self.assertEqual(run_command(*match("delete all the red markers"), ctx=ctx), "Deleted 2 markers")
        self.assertEqual([m["name"] for m in fake.markers], ["b"])

    def test_rename_and_recolor(self):
        fake, ctx = ctx_for([mk(0, 5, "a", 0)], playhead=5.0)
        self.assertIn("renamed to “big reveal”", run_command(*match("rename this marker to big reveal"), ctx=ctx))
        self.assertEqual(fake.markers[0]["name"], "big reveal")
        self.assertIn("now blue", run_command(*match("make this marker blue"), ctx=ctx))
        self.assertEqual(fake.markers[0]["color"], 6)
        run_command(*match("change marker 1 to cyan"), ctx=ctx)
        self.assertEqual(fake.markers[0]["color"], 7)

    def test_rename_many_refused(self):
        fake, ctx = ctx_for([mk(0, 5, "a", 1), mk(1, 9, "b", 1)])
        with self.assertRaises(SkillError):
            run_tool("markers_edit", {"which": "red", "name": "x"}, ctx)

    def test_goto_color(self):
        fake, ctx = ctx_for([mk(0, 5, "a", 1), mk(1, 20, "b", 6), mk(2, 40, "c", 1)], playhead=10.0)
        msg = run_command(*match("go to the next red marker"), ctx=ctx)
        self.assertIn("0:40", msg)
        self.assertEqual(fake.timeline["playhead"], 40.0)
        run_command(*match("jump to the previous red marker"), ctx=fake.context())
        self.assertEqual(fake.timeline["playhead"], 5.0)
        with self.assertRaises(SkillError):
            run_command(*match("jump to the previous red marker"), ctx=fake.context())

    def test_markers_to_chapters(self):
        fake, ctx = ctx_for([mk(0, 5, "a", 6), mk(1, 20, "b", 1)])
        self.assertEqual(run_command(*match("turn my markers into chapters"), ctx=ctx), "Turned 2 markers into chapter markers")
        self.assertEqual([m["type"] for m in fake.markers], ["chapter", "chapter"])

    def test_markers_to_chapters_fallback(self):
        fake, ctx = ctx_for([mk(0, 5, "a", 6)], can_type=False)
        run_command(*match("convert the blue markers to chapters"), ctx=ctx)
        self.assertTrue(M.is_chapter(fake.markers[0]))

    def test_at_cuts_skips_cuts_that_have_markers(self):
        fake = FakeMarkers([mk(0, 60.0, "already")], timeline=make_timeline(video=[[("A", 0, 30), ("B", 30, 60), ("C", 60, 90)]]))
        msg = run_command(*match("add markers at every cut"), ctx=fake.context())
        self.assertEqual(msg, "Added 1 marker, one at every cut")
        self.assertEqual(sorted(m["start"] for m in fake.markers), [30.0, 60.0])

    def test_at_cuts_none_left(self):
        fake, ctx = ctx_for([mk(0, 60.0, "already")])
        with self.assertRaises(SkillError):
            run_command(*match("add markers at every cut"), ctx=ctx)

    def test_add_many_tool(self):
        fake, ctx = ctx_for()
        msg = run_tool("markers_add", {"markers": [{"time": "1:00", "name": "B", "color": "red"},
                                                   {"time": 10, "name": "A", "kind": "chapter"}]}, ctx)
        self.assertIn("Added 2 markers from 0:10 to 1:00", msg)
        self.assertEqual([m["name"] for m in sorted(fake.markers, key=lambda m: m["start"])], ["A", "B"])

    def test_bad_inputs(self):
        fake, ctx = ctx_for()
        for args in ({"color": "mauve"}, {"kind": "wat"}, {"time": "soon"}):
            with self.assertRaises(SkillError):
                run_tool("markers_add", args, ctx)
        self.assertEqual(fake.markers, [])

    def test_failed_readback_is_reported(self):
        fake, ctx = ctx_for()
        fake.on("nimbusMarkersAdd", {"created": 1, "results": [{"ok": False, "error": "Marker start readback mismatch"}], "verified": False})
        with self.assertRaises(SkillError) as e:
            run_tool("markers_add", {"time": 4}, ctx)
        self.assertIn("readback", str(e.exception))

    def test_youtube_export_writes_file(self):
        ms = [mk(0, 0, "Intro", 6, "chapter"), mk(1, 30, "Middle", 6, "chapter"), mk(2, 95, "End", 6, "chapter")]
        fake, ctx = ctx_for(ms)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.txt")
            orig, M._clipboard = M._clipboard, lambda t: True
            try:
                msg = run_tool("markers_youtube", {"path": path}, ctx)
            finally:
                M._clipboard = orig
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), "00:00 Intro\n00:30 Middle\n01:35 End\n")
        self.assertIn("00:00 Intro", msg)
        self.assertIn("Copied to the clipboard", msg)

    def test_chapters_with_explicit_times_replace_old_after_approval(self):
        fake, ctx = ctx_for([mk(0, 5, "old", 6, "chapter"), mk(1, 9, "keep", 1)])
        args = {"chapters": [{"time": "0:00", "title": "Start"}, {"time": 40, "title": "Middle"}, {"time": "1:30", "title": "End"}]}
        with self.assertRaises(NeedsApproval):
            run_tool("markers_chapters", args, ctx)
        self.assertEqual(len(fake.markers), 2)
        msg = run_tool("markers_chapters", args, fake.context(approved=True))
        self.assertIn("Added 3 chapter markers", msg)
        self.assertEqual(sorted(m["name"] for m in fake.markers), ["End", "Middle", "Start", "keep"])
        self.assertEqual(sum(1 for m in fake.markers if m["type"] == "chapter"), 3)

    def test_chapters_from_transcript(self):
        words, total = talk(Chapters.TOPICS)
        a_path = "/media/A.mp4"
        fake = FakeMarkers(timeline=make_timeline(audio=[[{"name": "A", "start": 0, "end": total + 5, "inPoint": 0, "outPoint": total + 5,
                                                          "mediaPath": a_path}]]))
        orig_t, orig_isfile = M._transcribe, os.path.isfile
        M._transcribe = lambda p, progress=None, stopped=None: words
        os.path.isfile = lambda p: True if p == a_path else orig_isfile(p)
        try:
            msg = run_command(*match("add chapter markers from the transcript"), ctx=fake.context())
        finally:
            M._transcribe, os.path.isfile = orig_t, orig_isfile
        self.assertTrue(msg.startswith("Added 4 chapter markers"), msg)
        chapters = [m for m in fake.markers if m["type"] == "chapter"]
        self.assertEqual(len(chapters), 4)
        self.assertEqual(chapters[0]["start"], 0.0)

    def test_transcript_failure_is_reported(self):
        import video
        fake = FakeMarkers(timeline=make_timeline(audio=[[{"name": "A", "start": 0, "end": 100, "inPoint": 0, "outPoint": 100, "mediaPath": "/media/A.mp4"}]]))
        orig_t, orig_isfile = M._transcribe, os.path.isfile

        def boom(p, progress=None, stopped=None):
            raise video.VideoError("this file has no sound to transcribe")
        M._transcribe = boom
        os.path.isfile = lambda p: True
        try:
            with self.assertRaises(SkillError) as e:
                run_tool("markers_chapters", {}, fake.context())
        finally:
            M._transcribe, os.path.isfile = orig_t, orig_isfile
        self.assertIn("nobody speaks", str(e.exception))


class Registry(unittest.TestCase):
    def test_registered_and_routed(self):
        names = {c.name for c in editing.COMMANDS if c.module.endswith("markers")}
        self.assertGreaterEqual(len(names), 14)
        for c in editing.COMMANDS:
            if c.module.endswith("markers"):
                self.assertTrue(2 <= len(c.examples) <= 5, c.name)
                for ex in c.examples:
                    self.assertIs(editing.match(ex)[0], c, ex)
        self.assertTrue({"markers_add", "markers_list", "markers_edit", "markers_chapters", "markers_youtube"} <= set(editing.TOOLS))

    def test_does_not_steal_basic_phrases(self):
        import premiere
        for t in ("add marker", "add a marker called intro", "go to next marker", "marker named x"):
            self.assertTrue(premiere.match_quick(t) or editing.match(t) is None, t)

    def test_discovery(self):
        self.assertEqual(editing.find_tools("add youtube chapters from my markers")[0]["name"].startswith("markers_"), True)


if __name__ == "__main__":
    unittest.main()
