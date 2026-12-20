import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import unittest

import turn_note as tn


def win(i, focused=False, title="A title"):
    return {"id": f"0x{i}", "app": "kitty", "title": title, "box": [1, 2, 3, 4], "workspace": "1", "focused": focused}


def build(state, turn, wins, **kw):
    return tn.build(state, turn=turn, text="do it", windows=wins, pointer=(1, 2), **kw)


class Compact(unittest.TestCase):
    def test_window_line(self):
        self.assertEqual(tn.window_line(win(1, True)), "0x1 kitty: A title [1,2,3,4] ws1 [focused]")
        self.assertLessEqual(len(tn.cap("x" * 500, 60)), 60)

    def test_windows_unchanged_then_refresh(self):
        st, w = tn.NoteState(), [win(1, True), win(2)]
        first = build(st, 0, w)["windows"]
        self.assertIsInstance(first, list)
        for turn in range(1, tn.REFRESH):
            self.assertIsInstance(build(st, turn, w)["windows"], str)
        self.assertIsInstance(build(st, tn.REFRESH, w)["windows"], list)   # full copy again
        w2 = [win(1, True), win(3)]
        self.assertIsInstance(build(st, tn.REFRESH + 1, w2)["windows"], list)  # a change is always sent

    def test_page_elements(self):
        els = [{"n": 1, "role": "button", "name": "Go " * 100, "value": "v" * 200, "focused": True}]
        st = {"url": "https://x.test/", "tabs": [{"id": 1, "active": True, "title": "T"}] * 20,
              "page": {"elements": els, "scrollY": 0, "height": 10}}
        view = tn.page_view(st, {"id": "0xb"})
        self.assertEqual(len(view["tabs"]), tn.MAX_TABS)
        self.assertTrue(view["elements"][0].startswith("1 button Go Go"))
        self.assertLess(len(view["elements"][0]), 200)
        state = tn.NoteState()
        self.assertIsInstance(build(state, 0, [win(1, True)], web=view)["browser"]["elements"], list)
        self.assertIsInstance(build(state, 1, [win(1, True)], web=view)["browser"]["elements"], str)
        other = {**view, "url": "https://y.test/"}
        self.assertIsInstance(build(state, 2, [win(1, True)], web=other)["browser"]["elements"], list)

    def test_app_notes_once_per_task(self):
        st = tn.NoteState()
        get = lambda app: ["use ctrl+k"]
        self.assertIn("app_notes", build(st, 0, [win(1, True)], notes_for_app=get, focused_app="kitty"))
        self.assertNotIn("app_notes", build(st, 1, [win(1, True)], notes_for_app=get, focused_app="kitty"))
        self.assertIn("app_notes", build(st, 2, [win(1, True)], notes_for_app=get, focused_app="firefox"))

    def test_turn_zero_vs_later(self):
        st = tn.NoteState()
        n0 = build(st, 0, [win(1, True)], history=[{"request": "r" * 900, "said": "s", "result": "x"}],
                   memory={"facts": ["f"]}, dry=True)
        self.assertEqual(n0["task"], "do it")
        self.assertLessEqual(len(n0["recent_conversation"][0]["user"]), tn.MAX_HISTORY)
        self.assertIn("mode", n0)
        n1 = build(st, 1, [win(1, True)], last_results=["Click ok", "y" * 2000])
        self.assertNotIn("task", n1)
        self.assertLessEqual(len(n1["last_actions"][1]), tn.MAX_RESULT)

    def test_dumps_compact_and_squeeze(self):
        self.assertEqual(tn.dumps({"a": [1, 2], "b": "é"}), '{"a":[1,2],"b":"é"}')
        self.assertEqual(json.loads(tn.dumps({"k": "v"})), {"k": "v"})
        self.assertEqual(tn.squeeze("a      b   \n  c  "), "a  b\n  c")

    def test_media_and_skills_views(self):
        self.assertEqual(tn.media_view([{"path": "/a/b.mp4", "name": "b.mp4", "mb": 1.5, "age_min": 3}]),
                         ["/a/b.mp4 (1.5 MB, 3 min ago)"])
        sk = tn.skills_view([{"name": "n", "does": "d " * 300, "args": {"x": 1}}])
        self.assertLessEqual(len(sk[0]["does"]), tn.MAX_SKILL_DOC)


class Integration(unittest.TestCase):
    def test_system_prompt_formats_with_machine_notes(self):
        import nimbusd
        out = nimbusd.SYSTEM.format(os="X", iw=1, ih=1, layout="l")
        self.assertIn("This machine:", out)


if __name__ == "__main__":
    unittest.main()
