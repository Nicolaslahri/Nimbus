import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PIL import Image, ImageDraw

import screen_text as st


def op(text):
    m = st.match(text)
    return (m[1].get("op"), m[1].get("target"), m[1].get("lang")) if m else None


class MatchTests(unittest.TestCase):
    def test_ocr_phrases(self):
        self.assertEqual(op("copy the text in this image"), ("ocr", "window", None))
        self.assertEqual(op("Copy the text on the screen"), ("ocr", "screen", None))
        self.assertEqual(op("grab the text from this window."), ("ocr", "window", None))
        self.assertEqual(op("extract text from a region"), ("ocr", "region", None))
        self.assertEqual(op("OCR this"), ("ocr", "window", None))
        self.assertEqual(op("ocr the selection"), ("ocr", "region", None))
        self.assertEqual(op("please copy the text on my screen"), ("ocr", "screen", None))

    def test_translate(self):
        self.assertEqual(op("translate what's on screen"), ("translate", "screen", "English"))
        self.assertEqual(op("translate this window to French"), ("translate", "window", "French"))
        self.assertEqual(op("translate what is on the screen into spanish"), ("translate", "screen", "Spanish"))
        self.assertEqual(op("translate the text in this image to german"), ("translate", "window", "German"))

    def test_summarize_and_table(self):
        self.assertEqual(op("summarize this window"), ("summarize", "window", None))
        self.assertEqual(op("summarise what's on my screen"), ("summarize", "screen", None))
        self.assertEqual(op("extract the table to CSV"), ("table", "window", None))
        self.assertEqual(op("turn this table into a spreadsheet"), ("table", "window", None))
        self.assertEqual(op("export the table on screen as csv"), ("table", "screen", None))

    def test_install(self):
        self.assertEqual(op("install tesseract"), ("install", None, None))

    def test_left_alone(self):
        for t in ("translate hello to french", "summarize what i copied", "copy this file", "what time is it",
                  "summarize this article please and then email it to my boss when you are done with the long list",
                  "copy the text I selected", "open the table of contents", "play some music", "read me the news"):
            self.assertIsNone(st.match(t), t)


class TextTests(unittest.TestCase):
    def test_garbled(self):
        self.assertTrue(st.garbled(""))
        self.assertTrue(st.garbled("~~ .. ^^ ,, ;; ``"))
        self.assertFalse(st.garbled("Hello world, this is fine 42"))

    def test_csv_from_columns(self):
        out = st.text_to_csv("Name    Qty   Price\nApple   3     1.20\nPear, red   4   2.00\n-----")
        self.assertEqual(out.splitlines(), ["Name,Qty,Price", "Apple,3,1.20", '"Pear, red",4,2.00'])

    def test_csv_from_pipes(self):
        self.assertEqual(st.text_to_csv("| a | b |\n|---|---|\n| 1 | 2 |"), "a,b\n1,2")

    def test_tidy(self):
        self.assertEqual(st.tidy("a  \n\n\n\nb\x0c\n"), "a\n\nb")

    def test_prepare_inverts_dark(self):
        dark = Image.new("RGB", (1500, 300), (10, 10, 10))
        ImageDraw.Draw(dark).rectangle((10, 10, 100, 40), fill=(240, 240, 240))
        g = st.prepare(dark)
        self.assertGreater(g.getpixel((1400, 250)), 200)  # background became light
        small = st.prepare(Image.new("RGB", (200, 100), "white"))
        self.assertEqual(small.size, (400, 200))


def fake_tesseract(tmp, body):
    exe = os.path.join(tmp, "tesseract")
    with open(exe, "w") as f:
        f.write("#!/bin/sh\n" + body)
    os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
    return exe


class FakeBrain:
    def __init__(self, reply=None, vision=True):
        self.reply, self.calls, self.closed = reply or {"text": "RESULT", "summary": "s"}, [], False
        self.prov = {"vision": vision}

    def ask(self, content):
        self.calls.append(content)
        return self.reply

    def close(self):
        self.closed = True


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.events = []
        self.copied = []
        self.img = Image.new("RGB", (1600, 400), "white")
        st._OFFERED["done"] = False
        st._LANG_CACHE.clear()
        self.patches = [mock.patch.object(st, "copy_text", lambda t: self.copied.append(t) or True)]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.patches])

    def emit(self, ev, data):
        self.events.append((ev, data))

    def go(self, a, brain=None, confirm=lambda s: False, tess=None):
        env = {"PATH": self.tmp if tess else "/nonexistent"}
        if tess:
            fake_tesseract(self.tmp, tess)
        with mock.patch.dict(os.environ, env), mock.patch.object(st.shutil, "which", lambda n: (os.path.join(self.tmp, n) if tess and n == "tesseract" else None)):
            return st.run(a, self.emit, lambda prompt: brain, confirm, capture_fn=lambda t: self.img, save_dir=self.tmp)

    def cards(self):
        return [d for e, d in self.events if e == "card"]

    def test_ocr_with_tesseract_no_model(self):
        r = self.go({"op": "ocr", "target": "window"}, brain=None,
                    tess='case "$1" in --list-langs) echo eng;; *) echo "Hello world from the screen";; esac')
        self.assertEqual(self.copied, ["Hello world from the screen"])
        self.assertIn("Copied 5 words", r)
        self.assertEqual(self.cards()[0]["text"], "Hello world from the screen")

    def test_ocr_model_fallback_sends_image_and_tips(self):
        b = FakeBrain({"text": "Line one\nLine two", "summary": "x"})
        r = self.go({"op": "ocr", "target": "window"}, brain=b)
        self.assertEqual(self.copied, ["Line one\nLine two"])
        self.assertEqual(b.calls[0][0]["type"], "image")
        self.assertIn("install tesseract", r.lower())
        self.assertTrue(b.closed)

    def test_ocr_blind_model_asks_before_installing(self):
        asked = []
        b = FakeBrain(vision=False)
        r = self.go({"op": "ocr", "target": "window"}, brain=b, confirm=lambda s: asked.append(s) or False)
        self.assertEqual(len(asked), 1)
        self.assertIn("Tesseract", asked[0])
        self.assertIn("cannot", r)
        self.assertEqual(self.copied, [])
        self.assertEqual(b.calls, [])

    def test_translate_uses_ocr_text_not_image(self):
        b = FakeBrain({"text": "Bonjour le monde", "summary": ""})
        r = self.go({"op": "translate", "target": "screen", "lang": "French"}, brain=b,
                    tess='case "$1" in --list-langs) echo eng;; *) echo "Hello world";; esac')
        self.assertEqual(self.copied, ["Bonjour le monde"])
        self.assertEqual([c["type"] for c in b.calls[0]], ["text"])
        self.assertIn("Hello world", b.calls[0][0]["text"])
        self.assertIn("French", b.calls[0][0]["text"])
        self.assertIn("Translated to French", r)

    def test_table_saves_csv_and_copies(self):
        b = FakeBrain({"text": "a,b\n1,2\n3,4", "summary": ""})
        r = self.go({"op": "table", "target": "window"}, brain=b,
                    tess='case "$1" in --list-langs) echo eng;; *) printf "a  b\\n1  2\\n3  4\\n";; esac')
        self.assertEqual(self.copied, ["a,b\n1,2\n3,4"])
        files = [f for f in os.listdir(self.tmp) if f.endswith(".csv")]
        self.assertEqual(len(files), 1)
        with open(os.path.join(self.tmp, files[0])) as f:
            self.assertEqual(f.read(), "a,b\n1,2\n3,4\n")
        self.assertIn("3 rows", r)

    def test_table_model_error_falls_back_to_local_csv(self):
        class Boom(FakeBrain):
            def ask(self, content):
                raise ValueError("down")
        r = self.go({"op": "table", "target": "window"}, brain=Boom(),
                    tess='case "$1" in --list-langs) echo eng;; *) printf "a  b\\n1  2\\n";; esac')
        self.assertEqual(self.copied, ["a,b\n1,2"])
        self.assertIn("2 rows", r)

    def test_summarize_speaks_first_part(self):
        b = FakeBrain({"text": "A settings page.\n\n- one\n- two", "summary": ""})
        self.go({"op": "summarize", "target": "window"}, brain=b,
                tess='case "$1" in --list-langs) echo eng;; *) echo "Settings page text here";; esac')
        said = [d for e, d in self.events if e == "say"][0]
        self.assertTrue(said.startswith("A settings page."))

    def test_capture_error_is_said_not_raised(self):
        def boom(_t):
            raise st.ScreenTextError("Cancelled")
        r = st.run({"op": "ocr", "target": "region"}, self.emit, lambda p: None, lambda s: False, capture_fn=boom)
        self.assertEqual(r, "Cancelled")

    def test_install_asks_first(self):
        asked = []
        with mock.patch.object(st, "find_tesseract", lambda: None), \
                mock.patch.object(st, "install_argv", lambda: (["true"], "pacman -S tesseract")), \
                mock.patch.object(st.subprocess, "run") as run:
            msg = st.install(self.emit, lambda s: asked.append(s) or False)
        self.assertEqual(len(asked), 1)
        run.assert_not_called()
        self.assertIn("not installing", msg)


if __name__ == "__main__":
    unittest.main()


class FastPathTests(unittest.TestCase):
    def test_reaches_the_daemon_fast_path(self):
        import nimbusd
        fp = nimbusd.fast_path("translate what's on screen to german", mock.Mock(up=False))
        self.assertEqual(fp[1][0], {"do": "screen_text", "op": "translate", "target": "screen", "lang": "German"})
        fp = nimbusd.fast_path("Nimbus, copy the text in this image", mock.Mock(up=False))
        self.assertEqual(fp[1][0]["op"], "ocr")

    def test_label_and_dry_run(self):
        import nimbusd
        t = nimbusd.Task(mock.Mock(screen=None), "x", True)
        self.assertEqual(t.label({"do": "screen_text", "op": "table"}), "Table to CSV")
        self.assertIn("dry", t.act({"do": "screen_text", "op": "ocr"}, []))
