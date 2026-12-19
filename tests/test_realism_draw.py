"""Realism pass: draw anchors fed the way the model and the screen really give them (labels like "Send button",
real window classes, Hinglish, a 1920x1080 screenshot of a 1440x810 layout = scale 1.333)."""
import unittest

from drawing import resolve_a11y, resolve_dom, resolve_ocr, resolve_win
from drawing.anchors import Unresolved, compose, resolve
from drawing.geometry import Box, ShotMap

# 1920x1080 panel at fractional scale 1.333: layout is 1440x810, the screenshot is full resolution
SHOT = ShotMap.plain("eDP-1", 0, 0, 1440, 810, 1920, 1080)

TSV_HEAD = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def tsv(*rows):
    return TSV_HEAD + "".join(f"5\t1\t1\t1\t1\t{i}\t{x}\t{y}\t{w}\t{h}\t{c}\t{t}\n" for i, (t, x, y, w, h, c) in enumerate(rows, 1))


GMAIL = tsv(("Compose", 40, 180, 110, 24, 96), ("Inbox", 40, 260, 60, 20, 95), ("Sent", 40, 300, 60, 20, 94),
            ("Send", 1180, 900, 70, 24, 93), ("Reply", 700, 760, 60, 20, 95), ("Forward", 780, 760, 90, 20, 94))


def src_for(tsv_text, **kw):
    words = resolve_ocr.words_from_tsv(tsv_text, SHOT)
    return compose(SHOT, ocr=resolve_ocr.OcrResolver(lambda: words), **kw)


class ModelLabels(unittest.TestCase):
    """The model writes anchor text like a button label, not like the page's own word."""

    def test_scale_1333(self):
        w = resolve_ocr.words_from_tsv(GMAIL, SHOT)
        send = next(x for x in w if x.text == "Send")
        self.assertAlmostEqual(send.box.x, 1180 / 1.3333, delta=0.1)
        self.assertAlmostEqual(send.box.w, 70 / 1.3333, delta=0.1)

    def test_describing_words_do_not_hide_the_word(self):
        src = src_for(GMAIL)
        want = resolve({"text": "Send"}, src).box
        for q in ("Send button", "the Send button", "Click Reply button", "blue Send icon", "Send."):
            if q.endswith("."):
                pass
            r = resolve({"text": q}, src)
            ref = resolve({"text": q.replace("Click ", "").replace("the ", "").replace("blue ", "").replace(" button", "").replace(" icon", "").rstrip(".")}, src)
            self.assertEqual((r.box.x, r.box.y), (ref.box.x, ref.box.y), q)
        self.assertEqual(resolve({"text": "Send button"}, src).box.x, want.x)

    def test_send_is_not_sent_folder(self):
        src = src_for(GMAIL)
        b = resolve({"text": "Send button"}, src).box
        self.assertGreater(b.x, 800)           # the toolbar button, not the "Sent" folder on the left

    def test_dom_named_with_button_suffix(self):
        page = {"viewport": [1000, 500], "chrome": [0, 0], "elements": [
            {"n": 1, "name": "Send", "role": "button", "box": [100, 50, 80, 30]},
            {"n": 2, "name": "Send feedback", "role": "link", "box": [300, 50, 80, 30]}]}
        win = {"lat": [0, 0], "lsize": [1000, 500]}
        d = resolve_dom.DomResolver(page, win, "eDP-1")
        src = compose(SHOT, dom=d)
        self.assertEqual(resolve({"text": "Send button"}, src).box.w, 80)
        self.assertEqual(resolve({"text": "Send button"}, src).box.x, 100)

    def test_a11y_named_with_button_suffix(self):
        tree = {"role": "frame", "name": "Inbox", "box": [0, 0, 800, 600], "children": [
            {"role": "push button", "name": "Send", "box": [10, 20, 60, 24]},
            {"role": "push button", "name": "Reply", "box": [90, 20, 60, 24]}]}
        r = resolve_a11y.A11yResolver(resolve_a11y.flatten(tree, (0, 0)))
        src = compose(SHOT, a11y=r)
        self.assertEqual(resolve({"text": "Reply button"}, src).box.x, 90)
        self.assertEqual(resolve({"text": "Click Send button"}, src).box.x, 10)


class RealWindows(unittest.TestCase):
    CLIENTS = [
        {"address": "0x55a1", "class": "google-chrome", "title": "Inbox (3) - nicolas@example.com - Gmail - Google Chrome",
         "at": [0, 36], "size": [1440, 774], "mapped": True, "focusHistoryID": 0},
        {"address": "0x55b2", "class": "com.mitchellh.ghostty", "title": "~ : nimbusd", "at": [900, 100], "size": [500, 400],
         "mapped": True, "focusHistoryID": 1},
        {"address": "0x55c3", "class": "Adobe Premiere Pro 2025", "title": "Adobe Premiere Pro 2025 - D:\\edits\\reel.prproj *",
         "at": [0, 0], "size": [1440, 810], "mapped": True, "focusHistoryID": 2},
    ]

    def test_find_by_app_word(self):
        w = resolve_win.WinResolver(self.CLIENTS, active="0x55a1", screen="eDP-1")
        self.assertEqual(w.find("chrome")["address"], "0x55a1")
        self.assertEqual(w.find("Gmail")["address"], "0x55a1")
        self.assertEqual(w.find("premiere")["address"], "0x55c3")
        self.assertEqual(w.find("ghostty")["address"], "0x55b2")

    def test_find_model_phrases(self):
        w = resolve_win.WinResolver(self.CLIENTS, active="0x55a1", screen="eDP-1")
        for phrase, addr in (("Chrome window", "0x55a1"), ("Premiere Pro", "0x55c3"),
                             ("Google Chrome", "0x55a1"), ("the Gmail window", "0x55a1")):
            c = w.find(phrase)
            self.assertIsNotNone(c, phrase)
            self.assertEqual(c["address"], addr, phrase)


class Hinglish(unittest.TestCase):
    def test_hinglish_label_matches_word(self):
        ws = resolve_ocr.words_from_tsv(tsv(("Bhejo", 100, 100, 70, 20, 90), ("Cancel", 300, 100, 70, 20, 95)), SHOT)
        self.assertIsNotNone(resolve_ocr.match_words("bhejo", ws))
        src = compose(SHOT, ocr=resolve_ocr.OcrResolver(lambda: ws))
        self.assertEqual(resolve({"text": "Bhejo button"}, src).box.x, ws[0].box.x)


if __name__ == "__main__":
    unittest.main()
