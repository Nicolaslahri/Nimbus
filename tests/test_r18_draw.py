"""r18: a decorative draw with no target is dropped quietly; text search on Linux; quicklink names that are plain words."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nimbusd  # noqa: E402
import quick  # noqa: E402
import sentences  # noqa: E402
import verify  # noqa: E402
from drawing import anchors, commands, geometry, host as dhost, providers  # noqa: E402
from drawing.prompt import DRAW_PROMPT  # noqa: E402
from test_feedback import Harness, FakeBrain, fake_daemon  # noqa: E402


class AsksToDraw(unittest.TestCase):
    def test_explicit_asks(self):
        for t in ("circle the save button", "highlight that", "draw an arrow to it", "underline the price",
                  "point at the logout button", "show me where it is"):
            self.assertTrue(commands.asks_to_draw(t), t)

    def test_plain_questions_are_not_asks(self):
        for t in ("Can you hear me?", "Where is the freefall chart?", "What time is it", ""):
            self.assertFalse(commands.asks_to_draw(t), t)

    def test_prompt_forbids_decorative_draws(self):
        self.assertIn("Never draw to answer", DRAW_PROMPT)
        self.assertIn("needs an \"at\"", DRAW_PROMPT)


class DropDecorativeDraw(Harness):
    def setUp(self):
        super().setUp()
        self.d = fake_daemon(FakeBrain())

    def run_draw(self, text):
        t = nimbusd.Task(self.d, text, False)

        def boom(a, w):
            raise dhost.DrawNoTarget("at: no usable target (n, mark, text, win or px)")
        t.act = boom
        t.observer = SimpleNamespace(window_geo=lambda: None, snap=lambda *a, **k: {})
        lines = []
        with mock.patch.object(verify, "kind_of", lambda a: "exempt"), mock.patch.object(nimbusd, "FLY", 0.0), \
                mock.patch.object(nimbusd, "log_error", lambda *a, **k: lines.append("TRACEBACK")), \
                mock.patch.object(nimbusd, "log_line", lambda s: lines.append(s)):
            res = t._run_actions([{"do": "draw", "shape": "label", "text": "Yes, I can hear you!"}], [])
        return t, res, lines

    def test_plain_answer_drops_the_draw_without_failing(self):
        t, res, lines = self.run_draw("Can you hear me?")
        self.assertEqual(t.hard_fail, "")
        self.assertFalse(any("FAILED" in r for r in res))
        self.assertNotIn("TRACEBACK", lines)
        self.assertTrue(any("draw dropped" in l for l in lines))

    def test_explicit_draw_ask_still_hard_fails(self):
        t, res, lines = self.run_draw("circle the thing")
        self.assertTrue(t.hard_fail)
        self.assertTrue(any("FAILED" in r for r in res))


class TextSearch(unittest.TestCase):
    TSV = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           "5\t1\t1\t1\t1\t1\t200\t100\t100\t20\t95\tFreefall\n"
           "5\t1\t1\t1\t1\t2\t310\t100\t60\t20\t92\tsession\n")

    def shot(self):
        return geometry.ShotMap.plain("DP-1", 1000, 0, 1000, 500)

    def test_tsv_maps_image_px_to_layout_points(self):
        ws = providers.words_from_tsv_layout(self.TSV, self.shot(), 2.0)   # a 2x grab
        self.assertEqual([w.text for w in ws], ["Freefall", "session"])
        self.assertEqual((ws[0].box.x, ws[0].box.y, ws[0].box.w), (1100.0, 50.0, 50.0))

    def test_no_tesseract_means_no_word_source_and_a_plain_message(self):
        with mock.patch.object(providers.shutil, "which", lambda n: None):
            self.assertIsNone(providers.screen_ocr_provider(self.shot()))
        src = anchors.Sources(shot=self.shot())
        with self.assertRaises(anchors.Unresolved) as c:
            anchors.resolve({"text": "Freefall"}, src)
        self.assertIn("text search on the screen is not available", str(c.exception))

    def test_ocr_runs_the_cli_directly(self):
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + (2000).to_bytes(4, "big") + b"\x00" * 20

        def run(cmd, **kw):
            if cmd[0] == "grim":
                self.assertEqual(cmd[2], "1000,0 1000x500")
                return SimpleNamespace(stdout=png)
            return SimpleNamespace(stdout=self.TSV)
        with mock.patch.object(providers.shutil, "which", lambda n: "/usr/bin/" + n):
            get = providers.screen_ocr_provider(self.shot(), run=run)
            ws = get()
        src = anchors.Sources(shot=self.shot(), words=lambda: ws)
        r = anchors.resolve({"text": "Freefall"}, src)
        self.assertEqual(r.box.source, "ocr")


class PlainWordQuicklinks(unittest.TestCase):
    def test_a_sentence_starting_with_a_plain_word_is_not_a_search(self):
        for t in ("Drive mode plus quick shell GUI.", "images of the sea at dusk", "calendar view looks odd today",
                  "arch is the best distro"):
            self.assertIsNone(sentences.match_links(t), t)

    def test_real_quicklinks_still_work(self):
        for t, host in (("yt lo-fi beats", "youtube.com"), ("maps pizza near me", "google.com/maps"),
                        ("search drive for taxes", "drive.google.com"), ("search taxes on drive", "drive.google.com")):
            got = sentences.match_links(t)
            self.assertIsNotNone(got, t)
            self.assertIn(host, got[1]["url"], t)
        self.assertEqual(sentences.match_links("open drive")[1]["url"], "https://drive.google.com/")

    def test_long_bare_sentence_is_not_a_search(self):
        self.assertIsNone(sentences.match_links("yt one two three four five six seven eight"))


if __name__ == "__main__":
    unittest.main()
