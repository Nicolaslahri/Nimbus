"""Review pause hover: where the pointer parks and what gets highlighted. Fakes only: no real cursor, no real browser."""
import os
import sys
import unittest
from types import SimpleNamespace as NS
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import review_hover as rh  # noqa: E402
from review_types import Target  # noqa: E402


class FakeHands:
    def __init__(self, dry=False):
        self.dry, self.moved, self.at, self.log = dry, 0.0, None, []

    def move(self, x, y):
        self.log.append((x, y))
        self.at, self.moved = (x, y), 100.0


class FakeBridge:
    def __init__(self, replies=None):
        self.calls, self.replies, self.timeouts = [], replies or {}, []

    def call(self, op, timeout=12, **kw):
        self.timeouts.append(timeout)
        self.calls.append((op, kw))
        r = self.replies.get(op, {})
        if isinstance(r, Exception):
            raise r
        return r(kw) if callable(r) else r

    def ops(self):
        return [c[0] for c in self.calls]


def make_task(win=True, bridge=None, hands=None, draw=True):
    t = NS(hands=hands or FakeHands(), screen=NS(x=0, y=0, w=1920, h=1080), bridge=bridge, page={"viewport": [1000, 700], "chrome": [0, 80]},
           win={"id": "0xa", "lat": [100, 50], "lsize": [1000, 780]} if win else None)
    t.drawn, t.cleared = [], []
    if draw:
        t.draw = lambda d: t.drawn.append(d) if not d.get("clear") else t.cleared.append(d)
    return t


class Pixel(unittest.TestCase):
    def test_parks_on_point_with_ring(self):
        t = make_task()
        h = rh.Hover(t)
        r = h.begin(Target(x=400, y=300), "pixel")
        self.assertEqual(r.pointer, (400, 300))
        self.assertEqual(t.hands.log, [(400, 300)])
        self.assertEqual(r.rect, (372, 272, 56, 56))
        self.assertTrue(r.ring)
        self.assertEqual(t.drawn[0]["shape"], "circle")
        self.assertEqual(t.drawn[0]["r"], 28)

    def test_box_when_size_known(self):
        t = make_task()
        r = rh.Hover(t).begin(Target(x=400, y=300, w=80, h=30), "pixel")
        self.assertEqual(r.rect, (360, 285, 80, 30))
        self.assertEqual(t.drawn[0]["shape"], "box")
        self.assertEqual(t.drawn[0]["size2"], [80, 30])

    def test_monitor_offset_in_drawing(self):
        t = make_task()
        t.screen = NS(x=1920, y=0, w=1920, h=1080)
        rh.Hover(t).begin(Target(x=2000, y=100), "pixel")
        self.assertEqual(t.drawn[0]["at"], [80, 100])

    def test_no_position(self):
        t = make_task()
        r = rh.Hover(t).begin(Target(), "pixel")
        self.assertIsNone(r.pointer)
        self.assertEqual(t.hands.log, [])

    def test_dry_run_never_moves(self):
        t = make_task(hands=FakeHands(dry=True))
        r = rh.Hover(t).begin(Target(x=5, y=5), "pixel")
        self.assertIsNone(r.pointer)
        self.assertEqual(t.hands.log, [])

    def test_move_failure_is_not_fatal(self):
        t = make_task()
        t.hands.move = mock.Mock(side_effect=RuntimeError("no hyprctl"))
        r = rh.Hover(t).begin(Target(x=5, y=5), "pixel")
        self.assertIsNone(r.pointer)

    def test_no_draw_hook_still_parks(self):
        t = make_task(draw=False)
        r = rh.Hover(t).begin(Target(x=50, y=50), "pixel")
        self.assertEqual(r.pointer, (50, 50))
        self.assertFalse(r.ring)

    def test_release_clears_drawings_keeps_pointer(self):
        t = make_task()
        h = rh.Hover(t)
        h.begin(Target(x=50, y=50), "pixel")
        h.release()
        self.assertEqual([c["id"] for c in t.cleared], ["review-ring"])
        self.assertEqual(h.park, (50, 50))
        h.release()   # twice is harmless
        self.assertEqual(len(t.cleared), 1)

    def test_undraw_preferred(self):
        t = make_task()
        t.undraw = mock.Mock()
        h = rh.Hover(t)
        h.begin(Target(x=50, y=50), "pixel")
        h.release()
        t.undraw.assert_called_once_with("review-ring")
        self.assertEqual(t.cleared, [])


class Web(unittest.TestCase):
    HL = {"exists": True, "rect": [300, 400, 100, 40], "name": "Send", "viewport": [1000, 700]}

    def test_visible_parks_and_rings(self):
        b = FakeBridge({"highlight": self.HL})
        t = make_task(bridge=b)
        r = rh.Hover(t).begin(Target(x=350, y=420, element_n=7, name="Send"), "web", 5)
        self.assertEqual(r.pointer, (350, 420))
        self.assertTrue(r.ring)
        op, kw = b.calls[0]
        self.assertEqual(op, "highlight")
        self.assertEqual((kw["n"], kw["seconds"]), (7, 5))
        self.assertLessEqual(b.timeouts[0], 1.0)

    def test_hidden_window_ring_only(self):
        b = FakeBridge({"highlight": self.HL})
        t = make_task(win=False, bridge=b)
        r = rh.Hover(t).begin(Target(x=350, y=420, element_n=7), "web")
        self.assertIsNone(r.pointer)
        self.assertEqual(t.hands.log, [])
        self.assertTrue(r.ring)
        self.assertEqual(r.note, "in the background tab")

    def test_other_window_than_target_is_background(self):
        b = FakeBridge({"highlight": self.HL})
        t = make_task(bridge=b)
        r = rh.Hover(t).begin(Target(x=350, y=420, element_n=7, window="0xb"), "web")
        self.assertIsNone(r.pointer)
        self.assertTrue(r.ring)

    def test_selector_target(self):
        b = FakeBridge({"highlight": self.HL})
        rh.Hover(make_task(bridge=b)).begin(Target(x=1, y=1, selector="button.send"), "web")
        self.assertEqual(b.calls[0][1]["selector"], "button.send")

    def test_bridge_down_still_parks(self):
        b = FakeBridge({"highlight": RuntimeError("the browser extension is not connected")})
        t = make_task(bridge=b)
        r = rh.Hover(t).begin(Target(x=350, y=420, element_n=7), "web")
        self.assertEqual(r.pointer, (350, 420))
        self.assertFalse(r.ring)

    def test_element_gone_no_ring(self):
        b = FakeBridge({"highlight": {"exists": False}})
        r = rh.Hover(make_task(bridge=b)).begin(Target(x=3, y=4, element_n=7), "web")
        self.assertFalse(r.ring)
        self.assertEqual(r.pointer, (3, 4))

    def test_position_from_ring_when_target_has_none(self):
        # css rect 300,400 100x40 in a 1000 wide viewport, window 1000 wide at 100,50 (80 px chrome): f = 1000/1000 = 1
        b = FakeBridge({"highlight": self.HL})
        t = make_task(bridge=b)
        r = rh.Hover(t).begin(Target(element_n=7), "web")
        top = 50 + 780 - 700
        self.assertEqual(r.rect, (400, top + 400, 100, 40))
        self.assertEqual(r.pointer, (450, top + 420))

    def test_window_arg_forwarded(self):
        b = FakeBridge({"highlight": self.HL})
        t = make_task(bridge=b)
        t.window_arg = lambda: {"windowId": 12}
        rh.Hover(t).begin(Target(x=1, y=1, element_n=7), "web")
        self.assertEqual(b.calls[0][1]["windowId"], 12)

    def test_release_unhighlights_once(self):
        b = FakeBridge({"highlight": self.HL})
        h = rh.Hover(make_task(bridge=b))
        h.begin(Target(x=1, y=1, element_n=7), "web")
        h.release()
        h.release()
        self.assertEqual(b.ops().count("unhighlight"), 1)

    def test_release_swallows_bridge_errors(self):
        b = FakeBridge({"highlight": self.HL, "unhighlight": RuntimeError("gone")})
        h = rh.Hover(make_task(bridge=b))
        h.begin(Target(x=1, y=1, element_n=7), "web")
        h.release()

    def test_begin_again_releases_previous(self):
        b = FakeBridge({"highlight": self.HL})
        h = rh.Hover(make_task(bridge=b))
        h.begin(Target(x=1, y=1, element_n=7), "web")
        h.begin(Target(x=1, y=1, element_n=8), "web")
        self.assertEqual(b.ops(), ["highlight", "unhighlight", "highlight"])


class Verify(unittest.TestCase):
    def web(self, probe, name="Send", **kw):
        b = FakeBridge({"highlight": Web.HL, "probe": probe})
        h = rh.Hover(make_task(bridge=b))
        h.begin(Target(x=1, y=1, element_n=7, name=name, **kw), "web")
        return h, b

    def test_same_control(self):
        h, b = self.web({"exists": True, "name": "Send", "disabled": False})
        self.assertTrue(h.verify())
        self.assertEqual(b.calls[-1][0], "probe")

    def test_name_with_decoration_matches(self):
        h, _ = self.web({"exists": True, "name": "Send ▾", "disabled": False})
        self.assertTrue(h.verify())

    def test_renamed_control_is_lost(self):
        h, _ = self.web({"exists": True, "name": "Discard draft"})
        self.assertFalse(h.verify())

    def test_gone(self):
        h, _ = self.web({"exists": False})
        self.assertFalse(h.verify())

    def test_disabled(self):
        h, _ = self.web({"exists": True, "name": "Send", "disabled": True})
        self.assertFalse(h.verify())

    def test_no_name_to_compare(self):
        h, _ = self.web({"exists": True, "name": "Anything"}, name="")
        self.assertTrue(h.verify())

    def test_probe_error_is_not_safe(self):
        h, _ = self.web(RuntimeError("timeout"))
        self.assertFalse(h.verify())

    def test_window_changed(self):
        h, _ = self.web({"exists": True, "name": "Send"}, window="0xa")
        h.task.win = {"id": "0xz", "lat": [0, 0], "lsize": [10, 10]}
        self.assertFalse(h.verify())

    def test_same_name_cases(self):
        self.assertTrue(rh.same_name("Send", "send"))
        self.assertTrue(rh.same_name("Post", "Post reply"))
        self.assertFalse(rh.same_name("Send", "Discard"))

    def test_pixel_window_closed(self):
        t = make_task()
        find = mock.Mock(return_value=None)
        h = rh.Hover(t, find_window=find)
        h.begin(Target(x=5, y=5, window="0xa"), "pixel")
        self.assertFalse(h.verify())
        find.assert_called_with("0xa")

    def test_pixel_window_alive(self):
        h = rh.Hover(make_task(), find_window=lambda a: {"address": a})
        h.begin(Target(x=5, y=5, window="0xa"), "pixel")
        self.assertTrue(h.verify())

    def test_pixel_lookup_failure_does_not_cancel(self):
        h = rh.Hover(make_task(), find_window=mock.Mock(side_effect=RuntimeError("hyprctl")))
        h.begin(Target(x=5, y=5, window="0xa"), "pixel")
        self.assertTrue(h.verify())

    def test_command_always_true(self):
        h = rh.Hover(make_task())
        h.begin(Target(), "command")
        self.assertTrue(h.verify())


class Keyboard(unittest.TestCase):
    def test_frame_on_bottom_fifth_no_cursor(self):
        t = make_task(win=False)
        win = {"address": "0xd", "at": [200, 100], "size": [800, 600]}
        h = rh.Hover(t, find_window=lambda a: win)
        r = h.begin(Target(window="0xd"), "keyboard", 5)
        self.assertIsNone(r.pointer)
        self.assertEqual(t.hands.log, [])
        self.assertEqual(r.rect, (200, 580, 800, 120))
        self.assertTrue(r.ring)
        d = t.drawn[0]
        self.assertEqual((d["shape"], d["at"], d["size2"], d["id"]), ("box", [200, 580], [800, 120], "review-frame"))
        self.assertEqual(d["color"], "#83e4fa")
        h.release()
        self.assertEqual(t.cleared[0]["id"], "review-frame")

    def test_frame_clamped_to_monitor(self):
        t = make_task(win=False)
        h = rh.Hover(t, find_window=lambda a: {"at": [-50, 900], "size": [3000, 400]})
        r = h.begin(Target(), "keyboard")
        self.assertEqual(r.rect[0], 0)
        self.assertLessEqual(r.rect[0] + r.rect[2], 1920)
        self.assertLessEqual(r.rect[1] + r.rect[3], 1080)

    def test_uses_browser_window_when_it_is_the_target(self):
        t = make_task()
        r = rh.Hover(t, find_window=mock.Mock(side_effect=AssertionError)).begin(Target(window="0xa"), "keyboard")
        self.assertEqual(r.rect, (100, 50 + 780 - 156, 1000, 156))

    def test_unknown_window_pill_only(self):
        r = rh.Hover(make_task(win=False), find_window=lambda a: None).begin(Target(), "keyboard")
        self.assertIsNone(r.rect)
        self.assertFalse(r.ring)

    def test_lookup_error_pill_only(self):
        r = rh.Hover(make_task(win=False), find_window=mock.Mock(side_effect=RuntimeError("x"))).begin(Target(), "keyboard")
        self.assertFalse(r.ring)


class Command(unittest.TestCase):
    def test_nothing_highlighted(self):
        t = make_task()
        r = rh.Hover(t).begin(Target(), "command")
        self.assertEqual((r.pointer, r.rect, r.ring), (None, None, False))
        self.assertEqual((t.hands.log, t.drawn), ([], []))

    def test_unknown_kind_does_not_crash(self):
        r = rh.Hover(make_task()).begin(Target(x=1, y=1), "weird")
        self.assertEqual(r.pointer, (1, 1))


class MovedAway(unittest.TestCase):
    def setUp(self):
        self.t = make_task()
        self.now = 100.0
        self.pos = (400, 300)
        self.h = rh.Hover(self.t, clock=lambda: self.now, cursor=lambda: self.pos)
        self.h.begin(Target(x=400, y=300), "pixel")   # hands.moved == 100.0

    def test_own_motion_ignored(self):
        self.now = 100.05
        self.pos = (900, 900)
        self.assertFalse(self.h.moved_away(24))

    def test_far_after_grace(self):
        self.now = 100.4
        self.pos = (430, 300)
        self.assertTrue(self.h.moved_away(24))

    def test_jitter_under_tolerance(self):
        self.now = 101
        self.pos = (410, 310)
        self.assertFalse(self.h.moved_away(24))

    def test_exactly_tolerance_is_not_away(self):
        self.now = 101
        self.pos = (424, 300)
        self.assertFalse(self.h.moved_away(24))

    def test_nothing_parked(self):
        h = rh.Hover(self.t, clock=lambda: 200.0, cursor=lambda: (0, 0))
        h.begin(Target(), "command")
        self.assertFalse(h.moved_away(24))

    def test_ring_only_never_counts(self):
        t = make_task(win=False, bridge=FakeBridge({"highlight": Web.HL}))
        h = rh.Hover(t, clock=lambda: 500.0, cursor=lambda: (0, 0))
        h.begin(Target(x=350, y=420, element_n=7), "web")
        self.assertFalse(h.moved_away(24))

    def test_cursor_read_failure(self):
        self.now = 101
        self.h._cursor = mock.Mock(side_effect=RuntimeError("no hyprctl"))
        self.assertFalse(self.h.moved_away(24))

    def test_nimbus_moves_again_is_not_the_user(self):
        self.now = 105.0
        self.t.hands.moved = 104.95      # Nimbus itself moved just now (the real click)
        self.pos = (800, 800)
        self.assertFalse(self.h.moved_away(24))


if __name__ == "__main__":
    unittest.main()
