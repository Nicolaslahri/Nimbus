import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import a11y  # noqa: E402


def n(role, name="", box=(0, 0, 10, 10), kids=(), **kw):
    return {"role": role, "name": name, "box": list(box), "children": list(kids), **kw}


TREE = n("frame", "Editor", (0, 0, 800, 600), [
    n("tool bar", "", (0, 0, 800, 40), [
        n("push button", "Save", (10, 5, 60, 30)),
        n("push button", "Hidden", (80, 5, 60, 30), showing=False),
        n("push button", "", (150, 5, 60, 30)),                       # unnamed: dropped
        n("push button", "Far away", (5000, 5, 60, 30)),              # offscreen: dropped
        n("push button", "Flat", (200, 5, 0, 30)),                    # zero width: dropped
    ]),
    n("panel", "", (0, 40, 800, 560), [
        n("text", "Search", (10, 50, 300, 24), value="abc", focused=True),
        n("check box", "", (10, 90, 20, 20)),
        n("label", "Just a label", (10, 120, 100, 20)),               # not actionable
        n("page tab", "Tab 1", (10, 150, 80, 20), enabled=False),
        n("list item", "Row", (10, 180, 100, 20)),
        n("menu item", "Open", (10, 210, 100, 20)),
        n("link", "Docs", (10, 240, 100, 20)),
    ]),
])


class Flatten(unittest.TestCase):
    def test_roles_kept_and_dropped(self):
        els = a11y.flatten(TREE, clip=(0, 0, 800, 600))
        names = [e["name"] for e in els]
        self.assertEqual(names, ["Save", "Search", "", "Tab 1", "Row", "Open", "Docs"])
        self.assertEqual([e["role"] for e in els],
                         ["button", "text field", "checkbox", "tab", "list item", "menu item", "link"])
        self.assertNotIn("Hidden", names)
        self.assertNotIn("Far away", names)
        self.assertNotIn("Just a label", names)

    def test_numbering_stable(self):
        a = a11y.flatten(TREE, clip=(0, 0, 800, 600))
        b = a11y.flatten(TREE, clip=(0, 0, 800, 600))
        self.assertEqual(a, b)
        self.assertEqual([e["n"] for e in a], list(range(1, len(a) + 1)))

    def test_cap(self):
        many = n("frame", "x", (0, 0, 100, 100), [n("push button", f"b{i}", (0, 0, 5, 5)) for i in range(500)])
        els = a11y.flatten(many, max_elems=120)
        self.assertEqual(len(els), 120)
        self.assertEqual(els[-1]["n"], 120)

    def test_origin_offsets_window_relative_boxes(self):
        els = a11y.flatten(n("frame", "", kids=[n("push button", "Ok", (10, 20, 40, 20))]), origin=(100, 200))
        self.assertEqual(els[0]["box"], [110, 220, 40, 20])
        self.assertEqual(a11y.click_point(els[0]), (130, 230))

    def test_state_flags(self):
        els = a11y.flatten(TREE, clip=(0, 0, 800, 600))
        search = next(e for e in els if e["name"] == "Search")
        self.assertTrue(search["focused"])
        self.assertEqual(search["value"], "abc")
        self.assertFalse(next(e for e in els if e["name"] == "Tab 1")["enabled"])

    def test_empty_and_none(self):
        self.assertEqual(a11y.flatten(None), [])
        self.assertEqual(a11y.flatten({}), [])

    def test_format_lines(self):
        snap = {"elements": a11y.flatten(TREE, clip=(0, 0, 800, 600))}
        lines = a11y.format_lines(snap)
        self.assertEqual(lines[0], '1 button “Save”')
        self.assertIn("(focused)", lines[1])
        self.assertEqual(a11y.format_lines(None), [])


class Snapshot(unittest.TestCase):
    def setUp(self):
        a11y._cache.update(key=None, at=0.0, snap=None)

    def test_none_when_backend_import_fails(self):
        with mock.patch.object(a11y, "_import_atspi", side_effect=ImportError("no gi")), \
                mock.patch.object(a11y.sys, "platform", "linux"):
            self.assertIsNone(a11y.snapshot({"id": "1", "title": "t", "app": "a"}))

    def test_none_when_backend_raises(self):
        with mock.patch.object(a11y, "_backend_snapshot", side_effect=RuntimeError("boom")):
            self.assertIsNone(a11y.snapshot(force=True))

    def test_none_when_tree_has_no_elements(self):
        with mock.patch.object(a11y, "_read_atspi", return_value=(n("frame", "w"), (0, 0), None)), \
                mock.patch.object(a11y.sys, "platform", "linux"):
            self.assertIsNone(a11y.snapshot({"id": "x", "title": "w", "app": "a"}, force=True))

    def test_cache_300ms(self):
        win = {"id": "w1", "title": "T", "app": "app", "lat": [100, 50], "lsize": [800, 600]}
        calls = []

        def reader(w):
            calls.append(1)
            return TREE, (100, 50), (100, 50, 800, 600)

        with mock.patch.object(a11y, "_read_atspi", side_effect=reader), mock.patch.object(a11y.sys, "platform", "linux"):
            s1 = a11y.snapshot(win)
            s2 = a11y.snapshot(win)
            self.assertEqual(len(calls), 1)
            self.assertIs(s1, s2)
            a11y.snapshot(win, force=True)
            self.assertEqual(len(calls), 2)
        self.assertEqual(s1["app"], "app")
        self.assertEqual(s1["elements"][0]["box"], [110, 55, 60, 30])  # window origin added


class TaskActs(unittest.TestCase):
    def make_task(self):
        import nimbusd
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.ask_deletes, t.dry, t.page, t.win = False, False, None, None
        t.hands = mock.Mock()
        t.d = mock.Mock()
        t.ui_win = {"id": "w", "app": "gedit", "title": "doc"}
        t.ui = {"app": "gedit", "title": "doc", "elements": [
            {"n": 1, "role": "button", "name": "Save", "value": "", "box": [10, 20, 100, 40], "focused": False, "enabled": True},
            {"n": 2, "role": "text field", "name": "Find", "value": "", "box": [10, 80, 200, 20], "focused": False, "enabled": True}]}
        return t

    def test_ui_click_hits_centre(self):
        t = self.make_task()
        with mock.patch("a11y.snapshot", return_value=t.ui), mock.patch("time.sleep"):
            self.assertIn("Save", t.act({"do": "ui_click", "n": 1, "count": 2}, []))
        t.hands.move.assert_called_with(60, 40)
        t.hands.click.assert_called_with("left", 2)
        self.assertEqual(t.point({"do": "ui_click", "n": 1}), [60, 40])
        self.assertEqual(t.label({"do": "ui_click", "n": 1}), "Click Save")

    def test_ui_click_follows_moved_element(self):
        t = self.make_task()
        moved = {"elements": [{"n": 7, "role": "button", "name": "Save", "value": "", "box": [10, 120, 100, 40],
                               "focused": False, "enabled": True}]}
        with mock.patch("a11y.snapshot", return_value=moved), mock.patch("time.sleep"):
            t.act({"do": "ui_click", "n": 1}, [])
        t.hands.move.assert_called_with(60, 140)

    def test_ui_click_unknown_element_fails(self):
        t = self.make_task()
        with self.assertRaises(RuntimeError):
            t.act({"do": "ui_click", "n": 99}, [])
        t.hands.click.assert_not_called()

    def test_ui_type(self):
        t = self.make_task()
        with mock.patch("a11y.snapshot", return_value=t.ui), mock.patch("time.sleep"):
            t.act({"do": "ui_type", "n": 2, "text": "hello", "enter": True}, [])
        t.hands.click.assert_called_with("left", 1)
        t.hands.type.assert_called_with("hello")
        t.hands.keys.assert_called_with("enter")


if __name__ == "__main__":
    unittest.main()
