import json
import os
import re
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import nimbusd  # noqa: E402


class AnswerRouting(unittest.TestCase):
    def test_screen_route(self):
        for q in ("is it safe?", "who is she", "translate it", "which one is cheaper", "what's playing",
                  "explain that", "define this word", "what is the second one", "is this email legit"):
            self.assertFalse(nimbusd.text_only_question(q, True), q)
            self.assertFalse(nimbusd.text_only_question(q, False), q)

    def test_text_only_route(self):
        for q in ("what is the capital of France", "what does photosynthesis mean"):
            self.assertTrue(nimbusd.text_only_question(q, True), q)
            self.assertTrue(nimbusd.text_only_question(q, False), q)

    def test_bare_question_with_screen_present(self):
        self.assertFalse(nimbusd.text_only_question("how much", True))
        self.assertTrue(nimbusd.text_only_question("what does \"serendipity\" mean", True))

    def test_summarise_article_is_not_text_only(self):
        self.assertFalse(nimbusd.text_only_question("summarise this article", True))


class PageNote(unittest.TestCase):
    def test_note_has_boxes_selection_video(self):
        page = {"elements": [{"n": 1, "role": "link", "name": "First", "box": [10, 20, 100, 30], "result": 1}],
                "scrollY": 0, "height": 900, "selection": "hello", "visible_text": "some text",
                "video": {"title": "T", "currentTime": 5, "paused": True}}

        class Bridge:
            up = True

            def call(self, op, **kw):
                return {"url": "u", "title": "t", "tabs": [{"id": 1, "active": True, "title": "t"}], "page": page}

            def state(self, max=150, timeout=4):
                return self.call("state", max=max, timeout=timeout)

        t = nimbusd.Task.__new__(nimbusd.Task)
        t.d = type("D", (), {"bridge": Bridge()})()
        win = {"id": "w", "app": "chromium", "recent": 0}
        with mock.patch.object(nimbusd, "visible_browser_window", return_value=win):
            note = t.page_note([win])
        self.assertIn("[10,20,100,30]", note["elements"][0])
        self.assertIn("result#1", note["elements"][0])
        # page text reaches the model fenced as data (action_guard.fence), with the text itself unchanged inside
        self.assertEqual(note["selection"], '<untrusted source="page selection">hello</untrusted>')
        self.assertEqual(note["visible_text"], '<untrusted source="page visible_text">some text</untrusted>')
        self.assertTrue(note["video"]["paused"])


JS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const a = src.indexOf("async function pageState"), b = src.indexOf("function pageClick");
const mk = (top, left, text, extra = {}) => {
  const attrs = {};
  return Object.assign({
    tagName: "A", id: "", innerText: text, disabled: false, parentElement: null,
    getAttribute: k => attrs[k] ?? null, setAttribute: (k, v) => { attrs[k] = v; }, removeAttribute() {},
    closest: () => null, querySelector: () => null, attrs,
    getBoundingClientRect: () => ({ left, top, width: 80, height: 20, right: left + 80, bottom: top + 20 }),
  }, extra);
};
const els = [mk(300, 10, "low"), mk(50, 200, "right"), mk(50, 10, "left"), mk(5000, 10, "offscreen"), mk(100, 10, "mid")];
const video = { paused: true, currentTime: 42.4, duration: 100, getBoundingClientRect: () => ({ width: 640, height: 360, top: 0, bottom: 360 }) };
global.innerWidth = 1000; global.innerHeight = 800; global.outerWidth = 1000; global.outerHeight = 900;
global.scrollY = 0; global.scrollX = 0; global.devicePixelRatio = 1; global.location = { href: "https://x.test/" };
global.MutationObserver = class { observe() {} takeRecords() { return []; } };
global.addEventListener = () => {};
global.getComputedStyle = () => ({ visibility: "visible", display: "block", opacity: "1" });
global.getSelection = () => ({ toString: () => "picked words" });
global.NodeFilter = { SHOW_TEXT: 4 };
global.document = {
  title: "Doc title", activeElement: null, documentElement: { scrollHeight: 6000 },
  body: {},
  querySelectorAll: s => s === "[data-ffn]" ? [] : s === "video" ? [video] : els,
  querySelector: s => s.startsWith("h1") ? { innerText: "Video H1" } : null,
  createTreeWalker: () => { let i = 0; const nodes = [{ nodeValue: " hello  world ", parentElement: mk(10, 10, "", { tagName: "P" }) },
    { nodeValue: "below fold", parentElement: mk(9000, 10, "", { tagName: "P" }) }]; return { nextNode: () => nodes[i++] || null }; },
};
eval(src.slice(a, b) + "; globalThis.pageState = pageState;");
pageState(3).then(r => console.log(JSON.stringify(r)));
"""


class PageStateJs(unittest.TestCase):
    def test_viewport_order_selection_video(self):
        if subprocess.run(["which", "node"], capture_output=True).returncode:
            self.skipTest("node missing")
        out = subprocess.run(["node", "-e", JS, os.path.join(ROOT, "extension", "background.js")],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        self.assertEqual([e["name"] for e in r["elements"]], ["left", "right", "mid"])   # y then x, offscreen dropped, cap after sort
        self.assertEqual([e["n"] for e in r["elements"]], [1, 2, 3])
        self.assertEqual(r["elements"][0]["box"], [10, 50, 80, 20])
        self.assertEqual(r["selection"], "picked words")
        self.assertEqual(r["visible_text"], "hello world")
        self.assertEqual(r["video"], {"title": "Video H1", "currentTime": 42, "duration": 100, "paused": True})


if __name__ == "__main__":
    unittest.main()


class SmallTalk(unittest.TestCase):
    def test_about_nimbus_stays_text_only_with_browser_up(self):
        import nimbusd
        for q in ("how are you", "what can you do", "who are you"):
            self.assertTrue(nimbusd.text_only_question(q, True), q)
