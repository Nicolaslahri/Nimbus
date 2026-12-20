"""Describe-only fast route (vision_answer.py): classification, sentence streaming, picture shrinking, timings.
Offscreen, no model, no real windows: brains are mocks, the API test talks to a throw-away local server."""
import base64
import io
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import tmp_profile  # noqa: E402
tmp_profile.install()   # usage.jsonl must not land in the real profile
from PIL import Image  # noqa: E402

import vision_answer as va  # noqa: E402


def jpeg_b64(w=1568, h=441, color=(30, 60, 90)):
    im = Image.new("RGB", (w, h), color)
    for x in range(0, w, 40):  # something to compress
        im.paste((255 - x % 255, x % 255, 128), (x, 0, x + 20, h))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode()


class Classify(unittest.TestCase):
    YES = ["what's on my screen", "What is on my screen?", "what's on the screen", "what am I looking at",
           "what does this page say", "what's this error", "what is this error?", "describe my screen",
           "summarize this page", "summarise this email", "read this message", "what app is this",
           "hey nimbus what's on my screen", "can you see my screen", "what do you see", "read this out",
           "screen pe kya hai", "yeh kya hai", "what does this error mean", "what kind of page is this",
           "please describe this window", "tell me about this page", "what is this page about"]
    NO = ["open firefox", "what's the weather", "what time is it", "set volume to 30 percent",
          "what's my volume", "summarize this page and send it to mom", "show me where the clock is",
          "click the first result", "what's on my screen then close it", "describe this page and copy it",
          "which one is cheaper", "translate this page", "what is the capital of France", "",
          "what's on my screen and also open youtube and play something nice for me please now"]

    def test_yes(self):
        for t in self.YES:
            with self.subTest(t):
                self.assertTrue(va.describe_only(t), t)

    def test_no(self):
        for t in self.NO:
            with self.subTest(t):
                self.assertFalse(va.describe_only(t), t)

    def test_scope(self):
        self.assertTrue(va.window_scope("what does this page say"))
        self.assertTrue(va.window_scope("summarize this email"))
        self.assertFalse(va.window_scope("what's on my screen"))
        self.assertFalse(va.window_scope("describe the screen"))

    def test_classify_is_fast(self):
        t0 = time.perf_counter()
        for _ in range(200):
            for t in self.YES + self.NO:
                va.describe_only(t)
        per = (time.perf_counter() - t0) / (200 * (len(self.YES) + len(self.NO)))
        self.assertLess(per, 0.0005)  # far under the 10 ms budget of the fast path


class Streaming(unittest.TestCase):
    def run_stream(self, text, step):
        s, got = va.SayStream(), []
        for i in range(0, len(text), step):
            r = s.feed(text[i:i + step])
            if r:
                got.append(r)
        return s, got

    def test_first_sentence_before_the_end(self):
        reply = '{"say": "You are in Firefox on GitHub. The pull request page is open. Two checks failed."}'
        for step in (1, 3, 7):
            s, got = self.run_stream(reply, step)
            self.assertEqual(got[0], "You are in Firefox on GitHub.", step)
            self.assertEqual(got[-1], "You are in Firefox on GitHub. The pull request page is open. Two checks failed.")
            self.assertTrue(s.closed)

    def test_nothing_until_a_sentence_is_complete(self):
        s = va.SayStream()
        self.assertIsNone(s.feed('{"say": "Firefox is open on'))
        self.assertIsNone(s.feed(" GitHub."))        # the full stop may be a decimal point: wait for the space
        self.assertEqual(s.feed(" The"), "Firefox is open on GitHub.")

    def test_escapes_and_unicode_cut_in_half(self):
        s, got = self.run_stream('{"say": "He said \\"hi\\".\\nOk \\u00e9\\u4e2d done."}', 1)
        self.assertEqual(s.text, 'He said "hi".\nOk é中 done.')
        self.assertTrue(s.closed)

    def test_key_after_other_fields_and_answer_alias(self):
        s, got = self.run_stream('{"act": false, "answer": "It is a terminal. Nothing else."}', 4)
        self.assertEqual(got[0], "It is a terminal.")

    def test_no_say_yet(self):
        s = va.SayStream()
        self.assertIsNone(s.feed('{"act": true, "say": ""}'))
        self.assertEqual(s.text, "")


class Picture(unittest.TestCase):
    def test_shrinks_to_edge(self):
        out, size, cropped = va.shrink(jpeg_b64(2776, 783), None, 1024)
        self.assertEqual(max(size), 1024)
        self.assertFalse(cropped)
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(out))).size, size)

    def test_small_picture_untouched(self):
        d = jpeg_b64(800, 400)
        self.assertEqual(va.shrink(d, None, 1024)[0], d)

    def test_crop_to_window(self):
        out, size, cropped = va.shrink(jpeg_b64(1568, 800), [100, 100, 600, 500], 1024)
        self.assertTrue(cropped)
        self.assertEqual(size, (616, 516))

    def test_crop_ignored_when_tiny_or_whole_screen(self):
        d = jpeg_b64(1568, 800)
        self.assertIsNone(va.crop_box([10, 10, 100, 100], 1568, 800))
        self.assertIsNone(va.crop_box([0, 0, 1568, 800], 1568, 800))
        self.assertFalse(va.shrink(d, [0, 0, 1568, 800], 1568)[2])

    def test_smaller_and_fast(self):
        big = jpeg_b64(1568, 441)
        t0 = time.perf_counter()
        for _ in range(5):
            out = va.shrink(big, None, 1024)[0]
        ms = (time.perf_counter() - t0) / 5 * 1000
        self.assertLess(len(out), len(big))
        print(f"\n  shrink 1568x441 -> 1024: {ms:.1f} ms, {len(big) // 1024} KB -> {len(out) // 1024} KB")
        self.assertLess(ms, 100)


class MockBrain:
    """Streams a reply in pieces with a delay, like a model writing."""

    def __init__(self, pieces, delay=0.15):
        self.pieces, self.delay, self.closed, self._on_partial = pieces, delay, False, None
        self.content = None

    def alive(self):
        return not self.closed

    def close(self):
        self.closed = True

    def ask(self, content, on_action=None):
        self.content = content
        for p in self.pieces:
            time.sleep(self.delay)
            if self._on_partial:
                self._on_partial(p)
        return json.loads("".join(self.pieces))


def make_task(brain, windows=None, text="what's on my screen", cfg=None):
    events = []
    host = SimpleNamespace(emit=lambda ev, data: events.append((time.perf_counter(), ev, data)),
                           make_brain=lambda c, m, s, system=None: brain, log_error=lambda *_: None)
    host.made = []
    shot = jpeg_b64(1568, 441)
    task = SimpleNamespace(
        text=text, said="", stopped=False, brain=None,
        d=SimpleNamespace(cfg=cfg if cfg is not None else {}),
        screen=SimpleNamespace(shot=lambda: shot),
        windows=lambda: windows if windows is not None else [
            {"id": "0x1", "app": "firefox", "title": "GitHub", "box": [100, 60, 900, 320], "workspace": "1", "focused": True}])
    return task, host, events


class DescribeRoute(unittest.TestCase):
    def setUp(self):
        va._spare.clear()

    def test_one_exit_marks_the_run_finished(self):
        """r29b: describe sent its own exit but left task.finished False, so the task wrapper added a second,
        failed exit ("Something went wrong") 6 ms later."""
        brain = MockBrain(['{"say": "You are on GitHub."', "}"], delay=0)
        task, host, ev = make_task(brain)
        task.finished = False
        self.assertTrue(va.describe(task, "claude-sonnet-5-5", time.time(), host))
        self.assertEqual([d["ok"] for e, d in ((e, d) for _, e, d in ev) if e == "exit"], [True])
        self.assertTrue(task.finished)

    def test_wrapper_does_not_close_a_run_that_already_exited(self):
        """The task thread's last step must not call finish() when an instant answer already sent the exit."""
        import inspect
        import nimbusd
        src = inspect.getsource(nimbusd.Daemon.start)
        self.assertRegex(src, r"if not t\.finished and not reliability\.exit_was_sent\(\):\s*#?[^\n]*\n\s*t\.finish\(\"stopped\" if t\.stopped else \"failed\"")

    def test_streams_first_sentence_early(self):
        pieces = ['{"say": "You are on GitHub in Firefox.', ' A pull request is open.', ' Two checks failed."', "}"]
        brain = MockBrain(pieces, delay=0.2)
        task, host, ev = make_task(brain)
        t0 = time.time()
        ts = time.perf_counter()
        self.assertTrue(va.describe(task, "claude-sonnet-5-5", t0, host))
        says = [(t, d) for t, e, d in ev if e == "say"]
        exit_t = next(t for t, e, d in ev if e == "exit")
        self.assertGreaterEqual(len(says), 2)
        self.assertEqual(says[0][1], "You are on GitHub in Firefox.")
        self.assertEqual(says[-1][1], "You are on GitHub in Firefox. A pull request is open. Two checks failed.")
        # the first sentence was spoken before the model finished writing (two more pieces, 0.4 s, still to come)
        self.assertGreater(exit_t - says[0][0], 0.3)
        print(f"\n  first say at {1000 * (says[0][0] - ts):.0f} ms, exit at {1000 * (exit_t - ts):.0f} ms (mock model 800 ms)")
        self.assertEqual(task.said, says[-1][1])
        self.assertTrue(brain.closed)
        self.assertIsNone(brain._on_partial)
        self.assertEqual(sum(1 for _, e, _ in ev if e == "screenshot"), 1)  # one screenshot, no more

    def test_one_picture_small_and_short_note(self):
        brain = MockBrain(['{"say": "A terminal."}'], delay=0)
        task, host, ev = make_task(brain)
        va.describe(task, "m", time.time(), host)
        imgs = [c for c in brain.content if c["type"] == "image"]
        self.assertEqual(len(imgs), 1)
        w, h = Image.open(io.BytesIO(base64.b64decode(imgs[0]["source"]["data"]))).size
        self.assertLessEqual(max(w, h), 1024)
        note = json.loads(next(c for c in brain.content if c["type"] == "text")["text"])
        self.assertEqual(note["window_in_front"], "firefox: GitHub")
        self.assertNotIn("view", note)

    def test_this_page_crops_to_the_window(self):
        brain = MockBrain(['{"say": "A page."}'], delay=0)
        task, host, ev = make_task(brain, text="what does this page say")
        va.describe(task, "m", time.time(), host)
        img = next(c for c in brain.content if c["type"] == "image")["source"]["data"]
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(img))).size, (916, 336))
        note = json.loads(next(c for c in brain.content if c["type"] == "text")["text"])
        self.assertIn("cropped", note["view"])

    def test_wants_action_falls_back(self):
        brain = MockBrain(['{"say": "", "act": true}'], delay=0)
        task, host, ev = make_task(brain)
        self.assertFalse(va.describe(task, "m", time.time(), host))
        self.assertFalse(any(e in ("exit", "say") for _, e, _ in ev))

    def test_brain_error_falls_back(self):
        class Boom(MockBrain):
            def ask(self, *a, **k):
                raise RuntimeError("down")
        task, host, ev = make_task(Boom([]))
        self.assertFalse(va.describe(task, "m", time.time(), host))

    def test_fast_model_used_when_set(self):
        self.assertEqual(va.pick_model({"fast_model": "claude-haiku-5-5"}, "sonnet"), "claude-haiku-5-5")
        self.assertEqual(va.pick_model({"fast_model": "claude-haiku-5-5", "routing": False}, "sonnet"), "sonnet")
        self.assertEqual(va.pick_model({}, "sonnet"), "sonnet")


class ApiStream(unittest.TestCase):
    """ApiBrain hands each streamed piece to _on_partial before the reply is complete."""

    def test_api_brain_partials(self):
        import nimbusd

        words = ['{"say": "It is a', ' terminal.', ' Nothing else', ' is open."}']

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for w in words:
                    self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {"content": w}}]}) + "\n\n").encode())
                    self.wfile.flush()
                    time.sleep(0.1)
                self.wfile.write(b"data: [DONE]\n\n")

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            prov = {"id": "t", "model": "t", "url": f"http://127.0.0.1:{srv.server_port}/v1", "think": True}
            b = nimbusd.ApiBrain(prov, None, va.DESCRIBE_PROMPT)
            stream, times = va.SayStream(), []
            t0 = time.perf_counter()

            def partial(p):
                r = stream.feed(p)
                if r:
                    times.append((time.perf_counter() - t0, r))
            b._on_partial = partial
            r = b.ask([{"type": "text", "text": "q"}])
            total = time.perf_counter() - t0
            self.assertEqual(r["say"], "It is a terminal. Nothing else is open.")
            self.assertEqual(times[0][1], "It is a terminal.")
            self.assertLess(times[0][0], total - 0.15)  # said while the model was still writing
        finally:
            srv.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
