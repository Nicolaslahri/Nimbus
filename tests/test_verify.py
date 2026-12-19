import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import verify  # noqa: E402

PIX_A = bytes(range(256)) * 20
PIX_B = bytes((b + 90) % 256 for b in PIX_A)


def snap(app="kitty", title="t", wid="0x1", pix=PIX_A, url=None, ptitle=None, value=None, windows=None):
    return {"active": {"id": wid, "app": app, "title": title},
            "windows": windows if windows is not None else {wid: (app, title)},
            "url": url, "title": ptitle, "value": value, "pix": pix}


class CheckTable(unittest.TestCase):
    def verdict(self, action, before, after):
        return verify.check(verify.expect(action, before), after)

    def test_click_changed_pixels_passes(self):
        self.assertTrue(self.verdict({"do": "click", "x": 1, "y": 1}, snap(), snap(pix=PIX_B)).ok)

    def test_click_unchanged_fails(self):
        r = self.verdict({"do": "click", "x": 1, "y": 1}, snap(), snap())
        self.assertFalse(r.ok)
        self.assertIn("no visible effect", r.why)

    def test_click_new_window_or_url_passes(self):
        self.assertTrue(self.verdict({"do": "click"}, snap(), snap(wid="0x2", windows={"0x1": ("kitty", "t"), "0x2": ("x", "y")})).ok)
        self.assertTrue(self.verdict({"do": "web_click", "n": 1}, snap(url="a"), snap(url="b")).ok)
        self.assertTrue(self.verdict({"do": "web_click", "n": 1}, snap(ptitle="a"), snap(ptitle="b")).ok)

    def test_exempt_keys_always_pass(self):
        for a in ({"do": "key", "keys": "ctrl+s"}, {"do": "scroll"}, {"do": "wheel"}, {"do": "wait"}):
            self.assertTrue(verify.expect(a, snap()).exempt)
            self.assertTrue(self.verdict(a, snap(), snap()).ok)

    def test_type_needs_change_or_value(self):
        self.assertFalse(self.verdict({"do": "type", "text": "hello"}, snap(), snap()).ok)
        self.assertTrue(self.verdict({"do": "type", "text": "hello"}, snap(), snap(pix=PIX_B)).ok)
        self.assertTrue(self.verdict({"do": "web_type", "text": "Hello"}, snap(value=""), snap(value="say hello there")).ok)

    def test_open_must_become_frontmost(self):
        a = {"do": "open", "target": "firefox"}
        self.assertTrue(self.verdict(a, snap(), snap(app="firefox", title="Mozilla Firefox")).ok)
        r = self.verdict(a, snap(), snap(app="kitty"))
        self.assertFalse(r.ok)
        self.assertIn("not the frontmost", r.why)

    def test_open_url_is_a_change_check(self):
        e = verify.expect({"do": "open", "target": "https://example.com"}, snap(url="x"))
        self.assertEqual(e.kind, "change")

    def test_focus_by_window_id(self):
        a = {"do": "focus", "window": "0x9"}
        self.assertTrue(self.verdict(a, snap(), snap(wid="0x9")).ok)
        self.assertFalse(self.verdict(a, snap(), snap(wid="0x1")).ok)

    def test_unreadable_after_passes(self):
        blank = {"active": None, "windows": None, "url": None, "title": None, "value": None, "pix": None}
        self.assertTrue(self.verdict({"do": "click"}, snap(), blank).ok)

    def test_wait_check_polls_until_cap(self):
        exp = verify.expect({"do": "open", "target": "firefox"}, snap())
        seen = []
        shots = iter([snap(), snap(), snap(app="firefox")])
        t = [0.0]

        def observe():
            seen.append(1)
            return next(shots)

        r = verify.wait_check(exp, observe, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertTrue(r.ok)
        self.assertEqual(len(seen), 3)
        t[0] = 0.0
        r = verify.wait_check(exp, lambda: snap(), sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertFalse(r.ok)
        self.assertGreaterEqual(t[0], 2.0)


class BudgetRules(unittest.TestCase):
    click = {"do": "click", "x": 5, "y": 5}

    def test_repeat_without_effect_stops_after_three(self):
        b = verify.Budget(40, 3)
        for _ in range(3):
            self.assertEqual(b.admit(self.click)[0], "ok")
            b.record(self.click, False)
        v, msg = b.admit(self.click)
        self.assertEqual(v, "stop")
        self.assertIn("3 times", msg)
        self.assertEqual(b.tripped, msg)

    def test_repeat_with_effect_is_fine(self):
        b = verify.Budget(40, 3)
        for _ in range(8):
            self.assertEqual(b.admit(self.click)[0], "ok")
            b.record(self.click, True)

    def test_different_action_resets(self):
        b = verify.Budget(40, 3)
        for _ in range(2):
            b.record(self.click, False)
        b.record({"do": "click", "x": 9, "y": 9}, False)
        self.assertEqual(b.admit(self.click)[0], "ok")

    def test_total_cap(self):
        b = verify.Budget(3, 3)
        for i in range(3):
            self.assertEqual(b.admit({"do": "key", "keys": str(i)})[0], "ok")
            b.record({"do": "key", "keys": str(i)}, True)
        v, msg = b.admit({"do": "key", "keys": "x"})
        self.assertEqual(v, "stop")
        self.assertIn("3 actions", msg)

    def test_done_drops_actions(self):
        b = verify.Budget()
        self.assertFalse(b.want_goal_check())  # nothing done yet
        b.record(self.click, True)
        self.assertTrue(b.want_goal_check())
        self.assertFalse(b.want_goal_check())  # once only
        b.finish()
        v, msg = b.admit(self.click)
        self.assertEqual(v, "drop")
        self.assertEqual(len(b.dropped), 1)

    def test_parse_goal(self):
        p = verify.Budget.parse_goal
        self.assertIs(p("DONE"), True)
        self.assertIs(p(" done. all set"), True)
        self.assertIs(p("NOT DONE: no save yet"), False)
        self.assertIsNone(p("a window"))
        self.assertIsNone(p(None))


class PreFlight(unittest.TestCase):
    wins = [{"id": "0xa", "app": "kitty", "title": "zsh", "focused": True},
            {"id": "0xb", "app": "firefox", "title": "Docs", "focused": False},
            {"id": "0xc", "app": "chromium", "title": "Old Codex - notes", "focused": False}]

    def test_already_focused(self):
        n = verify.preflight("open kitty", self.wins)
        self.assertIn("already open and focused", n)

    def test_open_not_focused(self):
        n = verify.preflight("Open Firefox and search cats", self.wins)
        self.assertIn("already open but not focused", n)
        self.assertIn("0xb", n)

    def test_different_version(self):
        n = verify.preflight("open Codex", self.wins)
        self.assertIn("different version", n)

    def test_not_open_or_not_a_launch(self):
        self.assertIsNone(verify.preflight("open Blender", self.wins))
        self.assertIsNone(verify.preflight("what time is it", self.wins))
        self.assertIsNone(verify.preflight("open youtube.com", self.wins))


class RunActionsHook(unittest.TestCase):
    """Task.run_actions with stub hands: a dead click logs NO EFFECT, a click loop stops at 3."""

    def make_task(self):
        import nimbusd
        d = types.SimpleNamespace(cfg={"max_actions": 40, "max_repeats": 3}, bridge=types.SimpleNamespace(up=False))
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.d, t.text, t.dry, t.stopped, t.why, t.n = d, "click it", False, False, "", 0
        t.win, t.page, t.probes = None, None, []
        t.screen = types.SimpleNamespace(x=0, y=0, to_layout=lambda x, y: (x, y))
        t.budget = verify.Budget(40, 3)
        import takeover
        t.gate = takeover.Gate(False, lambda *a: None)
        t.recorded, t.rec_secret = [], False
        t.observer = verify.Observer(lambda *a: {"address": "0x1", "class": "kitty", "title": "t", "at": [0, 0], "size": [10, 10]}
                                     if a[0] == "activewindow" else [], lambda geo, f=4: PIX_A)
        t.act = lambda a, w: "ok"
        t.point = lambda a: None
        t.label = lambda a: "Click"
        return nimbusd, t

    def test_dead_click_appends_no_effect(self):
        nimbusd, t = self.make_task()
        events = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: events.append((ev, data))), \
                mock.patch.object(verify.time, "sleep", lambda s: None), mock.patch.object(nimbusd.time, "sleep", lambda s: None), \
                mock.patch.object(verify, "ACT_WAIT", 0.0):
            res = t.run_actions([{"do": "click", "x": 3, "y": 3}], [])
        self.assertIn("NO EFFECT", res[0])
        self.assertNotIn("FAILED", res[0])
        results = [d for ev, d in events if ev == "result"]
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])

    def test_click_loop_stops_at_three(self):
        nimbusd, t = self.make_task()
        events = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: events.append((ev, data))), \
                mock.patch.object(verify.time, "sleep", lambda s: None), mock.patch.object(nimbusd.time, "sleep", lambda s: None):
            exp = verify.Expectation
            with mock.patch.object(verify, "expect", lambda a, b: exp("change", a, b, wait=0.0)):
                out = []
                for _ in range(5):
                    out += t.run_actions([{"do": "click", "x": 3, "y": 3}], [])
        self.assertEqual(sum("NO EFFECT" in r for r in out), 3)
        self.assertTrue(any("NOT RUN" in r and "3 times" in r for r in out))
        self.assertIn("3 times", t.budget.tripped)

    def test_effective_click_passes_clean(self):
        nimbusd, t = self.make_task()
        shots = iter([PIX_A, PIX_B, PIX_B, PIX_B])
        t.observer.grab = lambda geo, f=4: next(shots)
        with mock.patch.object(nimbusd, "emit", lambda ev, data: None), mock.patch.object(nimbusd.time, "sleep", lambda s: None):
            res = t.run_actions([{"do": "click", "x": 3, "y": 3}], [])
        self.assertEqual(res, ["Click: ok"])


if __name__ == "__main__":
    unittest.main()
