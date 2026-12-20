import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yt_meta
from tests.winpaths import assert_mode  # noqa: E402

TOPICS = [
    "welcome everyone today we build a garden irrigation system with a small pump and timer",
    "first the pump: choose a submersible pump, check the pump flow rate, wire the pump to a relay",
    "next the soil sensors: moisture sensors sit in the soil, calibrate the sensors in dry soil and wet soil",
    "then the code: the microcontroller reads the sensors, the code opens the relay when soil is dry",
    "finally the enclosure: print the enclosure, seal the enclosure against rain, mount it on the fence",
]


def stub_words(per_topic=40.0):
    """Five topics, ~40 s each, 2.5 words a second, a pause between topics."""
    words, t = [], 0.0
    for text in TOPICS:
        toks = (text + ". ") * 4
        toks = toks.split()
        step = per_topic / len(toks)
        for tok in toks:
            words.append({"w": tok, "s": round(t, 3), "e": round(t + step * 0.9, 3)})
            t += step
        t += 1.5
    return words


class Format(unittest.TestCase):
    def test_timestamps(self):
        self.assertEqual(yt_meta.fmt_ts(0), "0:00")
        self.assertEqual(yt_meta.fmt_ts(75), "1:15")
        self.assertEqual(yt_meta.fmt_ts(3725), "1:02:05")
        self.assertEqual(yt_meta.fmt_ts(65, long=True), "0:01:05")


class Chapters(unittest.TestCase):
    def setUp(self):
        self.words = stub_words()

    def test_youtube_rules(self):
        ch = yt_meta.find_chapters(self.words, count=5)
        self.assertGreaterEqual(len(ch), 3)
        self.assertEqual(ch[0]["t"], 0)
        self.assertEqual(ch[0]["title"], "Intro")
        times = [c["t"] for c in ch]
        self.assertEqual(times, sorted(times))
        self.assertTrue(all(b - a >= 10 for a, b in zip(times, times[1:])))
        block = yt_meta.chapters_block(ch)
        lines = block.split("\n")
        self.assertTrue(lines[0].startswith("0:00 "))
        self.assertTrue(all(re.match(r"^\d+:\d\d(?::\d\d)? \S", l) for l in lines))

    def test_boundaries_follow_topic_shifts(self):
        ch = yt_meta.find_chapters(self.words, count=5)
        starts = [c["t"] for c in ch]
        expected = [0, 41.5, 83, 124.5, 166]  # where each topic really begins
        for e in expected[1:]:
            self.assertTrue(any(abs(s - e) < 12 for s in starts), (e, starts))

    def test_llm_titles_used_and_bad_reply_ignored(self):
        good = mock.Mock(return_value='["Intro","Pump","Sensors","Code","Enclosure"]')
        ch = yt_meta.find_chapters(self.words, count=5, llm=good)
        self.assertEqual(len(ch), 5)
        self.assertEqual([c["title"] for c in ch], ["Intro", "Pump", "Sensors", "Code", "Enclosure"])
        bad = mock.Mock(return_value="sorry, no")
        ch = yt_meta.find_chapters(self.words, count=5, llm=bad)
        self.assertTrue(all(c["title"] for c in ch))
        boom = mock.Mock(side_effect=RuntimeError("down"))
        self.assertTrue(yt_meta.find_chapters(self.words, count=5, llm=boom))

    def test_too_short(self):
        with self.assertRaises(yt_meta.MetaError):
            yt_meta.find_chapters([{"w": "hi", "s": 0, "e": 1}, {"w": "there", "s": 1, "e": 2}])

    def test_block_needs_three_and_zero(self):
        with self.assertRaises(yt_meta.MetaError):
            yt_meta.chapters_block([{"t": 0, "title": "a"}, {"t": 30, "title": "b"}])
        with self.assertRaises(yt_meta.MetaError):
            yt_meta.chapters_block([{"t": 5, "title": "a"}, {"t": 30, "title": "b"}, {"t": 60, "title": "c"}])

    def test_hour_format(self):
        ch = [{"t": 0, "title": "Intro"}, {"t": 600, "title": "B"}, {"t": 3700, "title": "C"}]
        self.assertEqual(yt_meta.chapters_block(ch).split("\n")[1], "0:10:00 B")


class Description(unittest.TestCase):
    def test_parts(self):
        words = stub_words()
        words += [{"w": "see", "s": 300, "e": 300.2}, {"w": "github.com/nick/garden", "s": 300.3, "e": 301}]
        ch = yt_meta.find_chapters(words, count=5)
        d = yt_meta.make_description(words, ch, links=["https://example.com/shop"])
        self.assertIn("https://example.com/shop", d)
        self.assertIn("https://github.com/nick/garden", d)
        self.assertIn("Chapters:\n0:00 Intro", d)
        self.assertRegex(d, r"#\w+")
        tags = yt_meta.make_tags(words)
        self.assertIn("pump", " ".join(tags))
        self.assertLessEqual(len(",".join(tags)), 500)
        c = yt_meta.pinned_comment(ch, ["https://example.com/shop"])
        self.assertIn(yt_meta.fmt_ts(ch[1]["t"]), c)


class Titles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        p = mock.patch.object(yt_meta, "LOG_PATH", os.path.join(self.dir.name, "log.json"))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.dir.cleanup)
        self.words = stub_words()

    def test_ten_titles_with_thumbnails(self):
        c = yt_meta.title_ideas(self.words, 10)
        self.assertEqual(len(c), 10)
        self.assertEqual(len({x["title"] for x in c}), 10)
        self.assertTrue(all(x["title"] and x["thumbnail"] for x in c))

    def test_llm_concepts(self):
        reply = json.dumps([{"title": f"Idea {i}", "thumbnail": "big text"} for i in range(10)])
        llm = mock.Mock(return_value="Here you go:\n" + reply)
        c = yt_meta.title_ideas(self.words, 10, llm)
        self.assertEqual(c[0]["title"], "Idea 0")
        self.assertIn("JSON", llm.call_args[0][0])

    def test_log_private_and_pick_updates(self):
        yt_meta.log_pick("How Pumps Work", 4.0)
        yt_meta.log_pick("how pumps work", 6.5)  # same title: updates, no duplicate
        d = json.load(open(yt_meta.LOG_PATH))
        self.assertEqual(len(d["picks"]), 1)
        self.assertEqual(d["picks"][0]["ctr"], 6.5)
        if os.name == "posix":
            assert_mode(self, yt_meta.LOG_PATH, 0o600)

    def test_picks_bias_later_order(self):
        base = [x["title"] for x in yt_meta.title_ideas(self.words, 10)]
        # the creator keeps winning with question titles that include a number
        yt_meta.log_pick("Why Is My 3 Pump Dead?", 9.0)
        yt_meta.log_pick("Can I Fix 2 Relays?", 8.0)
        yt_meta.log_pick("A calm tour of a garden build", 2.0)
        prof = yt_meta.bias_profile()
        self.assertGreater(prof["style"]["question"], 0)
        after = [x["title"] for x in yt_meta.title_ideas(self.words, 10)]
        self.assertNotEqual(base, after)
        score = lambda t: yt_meta.bias_score(t, prof)  # noqa: E731
        self.assertGreaterEqual(score(after[0]), score(after[-1]))
        self.assertTrue(after[0].endswith("?") or "Why" in after[0] or "Can" in after[0] or "Is" in after[0])

    def test_prompt_mentions_winners(self):
        yt_meta.log_pick("Winning Garden Title", 9.0)
        llm = mock.Mock(return_value="[]")
        yt_meta.title_ideas(self.words, 5, llm)
        self.assertIn("Winning Garden Title", llm.call_args[0][0])


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        p = mock.patch.object(yt_meta, "LOG_PATH", os.path.join(self.dir.name, "log.json"))
        p.start()
        self.addCleanup(p.stop)

    def test_run_from_transcript_json_writes_file_and_copies(self):
        src = Path(self.dir.name) / "episode.json"
        src.write_text(json.dumps({"words": stub_words()}), encoding="utf-8")
        with mock.patch.object(yt_meta, "copy_text", return_value=True) as cp:
            res = yt_meta.run(str(src))
        self.assertTrue(res["copied"])
        cp.assert_called_once()
        text = Path(res["file"]).read_text(encoding="utf-8")
        self.assertTrue(res["file"].endswith("episode.youtube.txt"))
        for part in ("CHAPTERS\n0:00 Intro", "DESCRIPTION", "TAGS", "PINNED COMMENT", "TITLE AND THUMBNAIL IDEAS", "10. "):
            self.assertIn(part, text)

    def test_media_file_goes_through_whisper_and_nothing_is_uploaded(self):
        src = Path(self.dir.name) / "export.mp4"
        src.write_bytes(b"x")
        with mock.patch("video.transcribe", return_value=stub_words()) as tr, \
                mock.patch.object(yt_meta, "copy_text", return_value=False), \
                mock.patch("socket.socket", side_effect=AssertionError("network used")):
            res = yt_meta.run(str(src), "chapters", out_dir=os.path.join(self.dir.name, "out"))
        tr.assert_called_once()
        self.assertFalse(res["copied"])
        self.assertTrue(os.path.isfile(res["file"]))
        self.assertNotIn("TITLE AND THUMBNAIL", res["text"])

    def test_srt_and_text_inputs(self):
        srt = Path(self.dir.name) / "a.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:04,000\nhello there friends\n\n2\n00:01:00,000 --> 00:01:02,000\nsecond cue\n", encoding="utf-8")
        w = yt_meta.load_transcript(str(srt))
        self.assertEqual(len(w), 5)
        self.assertAlmostEqual(w[3]["s"], 60.0, places=1)
        txt = Path(self.dir.name) / "a.txt"
        txt.write_text("some words here", encoding="utf-8")
        self.assertEqual(len(yt_meta.load_transcript(str(txt))), 3)
        with self.assertRaises(yt_meta.MetaError):
            yt_meta.load_transcript(str(Path(self.dir.name) / "missing.mp4"))

    def test_copy_text_degrades_without_tools(self):
        with mock.patch.object(yt_meta, "WIN", False), mock.patch("shutil.which", return_value=None):
            self.assertFalse(yt_meta.copy_text("x"))
        with mock.patch.object(yt_meta, "WIN", False), mock.patch("shutil.which", side_effect=lambda n: n if n == "wl-copy" else None), \
                mock.patch("subprocess.run") as run:
            self.assertTrue(yt_meta.copy_text("x"))
            self.assertEqual(run.call_args[0][0], ["wl-copy"])

    def test_quick_rules(self):
        import quick
        label, args = quick.match("give me chapters for ~/Videos/ep1.mp4")
        self.assertEqual((args["do"], args["what"], args["path"]), ("yt_meta", "chapters", "~/Videos/ep1.mp4"))
        self.assertEqual(quick.match("give me 10 title and thumbnail concepts from /tmp/a.mp4")[1]["what"], "titles")
        self.assertEqual(quick.match("i picked title How It Works with 7.5% ctr")[1], {"do": "yt_pick", "title": "How It Works", "ctr": 7.5})


if __name__ == "__main__":
    unittest.main()
