"""Live following: win_events parsing, the Hyprland reader, the Windows hook mapping, and FollowTracker behaviour."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from drawing import win_events as we  # noqa: E402
from drawing.anchors import Sources  # noqa: E402
from drawing.follow import FollowSources, FollowTracker  # noqa: E402
from drawing.geometry import Box  # noqa: E402
from tests.test_drawing_core import make_engine, shot  # noqa: E402


class Parse(unittest.TestCase):
    def test_hypr_lines(self):
        self.assertEqual(we.hypr_event("movewindowv2>>80a1b2,2,web"), we.WindowEvent("move", "0x80a1b2", "2"))
        self.assertEqual(we.hypr_event("activewindowv2>>80A1B2"), we.WindowEvent("focus", "0x80a1b2"))
        self.assertEqual(we.hypr_event("activewindowv2>>"), we.WindowEvent("focus", ""))
        self.assertEqual(we.hypr_event("workspacev2>>3,code"), we.WindowEvent("workspace", "", "3"))
        self.assertEqual(we.hypr_event("closewindow>>80a1b2"), we.WindowEvent("close", "0x80a1b2"))
        self.assertIsNone(we.hypr_event("openlayer>>quickshell"))

    def test_norm_addr(self):
        self.assertEqual(we.norm_addr("0xABC"), "0xabc")
        self.assertEqual(we.norm_addr("abc"), "0xabc")
        self.assertEqual(we.norm_addr(255), "0xff")
        self.assertEqual(we.norm_addr(""), "")

    def test_line_reassembly(self):
        got = list(we.lines(iter([b"workspacev2>>1,a\nclosewin", b"dow>>ff\n", b"x"])))
        self.assertEqual(got, ["workspacev2>>1,a", "closewindow>>ff"])

    def test_socket_path(self):
        self.assertEqual(we.socket2_path({"HYPRLAND_INSTANCE_SIGNATURE": "s", "XDG_RUNTIME_DIR": "/run/u"}), "/run/u/hypr/s/.socket2.sock")
        self.assertEqual(we.socket2_path({}), "")

    def test_windows_hook_mapping(self):
        self.assertEqual(we.win_event(we.EVENT_SYSTEM_FOREGROUND, 0x1F4), we.WindowEvent("focus", "0x1f4"))
        self.assertEqual(we.win_event(we.EVENT_OBJECT_LOCATIONCHANGE, 7).kind, "move")
        self.assertIsNone(we.win_event(we.EVENT_OBJECT_LOCATIONCHANGE, 7, id_object=-8))   # the caret, not the window
        self.assertIsNone(we.win_event(0x9999, 7))
        self.assertIsNone(we.win_event(we.EVENT_OBJECT_DESTROY, 0))


class FakeSock:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.closed = False

    def recv(self, n):
        return self.chunks.pop(0) if self.chunks else b""

    def close(self):
        self.closed = True


class Reader(unittest.TestCase):
    def test_reads_and_survives_a_bad_consumer(self):
        got = []

        def on(ev):
            got.append(ev)
            if len(got) == 1:
                raise RuntimeError("boom")
        sock = FakeSock([b"activewindowv2>>a\nopenwindow>>x\nwork", b"spacev2>>2,x\n"])
        r = we.HyprEvents(on, path="/x", connect=lambda p: sock)
        r.run_once()
        self.assertEqual([e.kind for e in got], ["focus", "workspace"])
        self.assertTrue(sock.closed)

    def test_no_path_means_not_started(self):
        r = we.HyprEvents(lambda e: None, path="")
        r.path = ""
        self.assertFalse(r.start())

    def test_windows_stub_off_windows(self):
        h = we.WinEventHook(lambda e: None)
        if sys.platform != "win32":
            self.assertFalse(h.start())
        self.assertEqual(h.feed(we.EVENT_SYSTEM_MINIMIZESTART, 9).kind, "minimize")


class Base(unittest.TestCase):
    def setUp(self):
        self.t = [2000.0]
        self.wb = {"0xa": Box(100, 100, 800, 600), "0xb": Box(300, 100, 800, 600)}
        self.ws = {"0xa": "1", "0xb": "1"}
        self.dom = {"nd7": Box(300, 300, 100, 30)}
        self.active = ["0xa"]
        self.aws = ["1"]
        sh = shot()
        src = Sources(shot=sh, dom=lambda n: Box(300, 300, 100, 30), dom_id=lambda n: "nd7",
                      marks=lambda i: Box(150, 150, 60, 20),
                      window_at=lambda x, y: ("0xa", self.wb["0xa"]))
        self.eng, self.ev, _ = make_engine(src, now=lambda: self.t[0])
        self.ft = FollowTracker(self.eng, FollowSources(
            window_box=lambda a: self.wb.get(a), workspace_of=lambda a: self.ws.get(a),
            active_window=lambda: self.active[0], active_workspace=lambda: self.aws[0],
            dom_boxes=lambda ids: {i: self.dom.get(i) for i in ids}), now=lambda: self.t[0])

    def ops(self, op):
        return [d for e, d in self.ev if e == "draw2" and d.get("op") == op]

    def box_x(self, id_="d1"):
        return self.eng.store.get(id_).rendered.box.x


class Windows(Base):
    def test_unprefixed_hyprland_address_still_matches(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        x0 = self.box_x()
        self.wb["0xa"] = Box(130, 100, 800, 600)
        self.ft.window_event("movewindowv2>>a,1,web")      # socket2 has no 0x
        self.assertAlmostEqual(self.box_x() - x0, 30)

    def test_moves_below_eps_are_ignored(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        n = len(self.ev)
        self.wb["0xa"] = Box(100.3, 100.2, 800, 600)
        self.assertEqual(self.ft.window_moved("0xa"), 0)
        self.assertEqual(len(self.ev), n)

    def test_workspace_change_hides_and_return_restores_at_new_position(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        x0 = self.box_x()
        self.aws[0] = "2"
        self.ft.window_event("workspacev2>>2,two")
        self.assertEqual(self.eng.store.visible(), [])
        self.assertEqual(len(self.ops("hide")), 1)
        self.wb["0xa"] = Box(150, 100, 800, 600)             # moved while hidden
        self.t[0] += 4
        self.aws[0] = "1"
        self.ft.window_event("workspacev2>>1,one")
        self.assertEqual(len(self.eng.store.visible()), 1)
        self.assertAlmostEqual(self.box_x() - x0, 50)

    def test_grace_expired_stays_hidden_then_dropped(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.aws[0] = "2"
        self.ft.window_event("workspacev2>>2,two")
        self.t[0] += 11
        self.aws[0] = "1"
        self.ft.window_event("workspacev2>>1,one")
        self.assertEqual(self.eng.store.visible(), [])
        self.ft.poll()
        self.assertEqual(self.eng.store.items, {})

    def test_poll_restores_when_the_event_was_missed(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.aws[0] = "2"
        self.ft.window_event("workspacev2>>2,two")
        self.t[0] += 2
        self.aws[0] = "1"
        self.ft.poll()
        self.assertEqual(len(self.eng.store.visible()), 1)

    def test_window_moved_to_other_workspace_hides(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.workspace = "1"
        self.ft.window_event("movewindowv2>>0xa,3,three")
        self.assertEqual(self.eng.store.visible(), [])

    def test_focus_to_overlapping_window_hides_non_overlapping_keeps(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.window_event("activewindowv2>>0xa")
        self.wb["0xc"] = Box(1000, 0, 400, 400)               # beside window a (100..900)
        self.ft.window_event("activewindowv2>>0xc")
        self.assertEqual(len(self.eng.store.visible()), 1)
        self.ft.window_event("activewindowv2>>0xb")           # 300..1100 overlaps a
        self.assertEqual(self.eng.store.visible(), [])
        self.ft.window_event("activewindowv2>>0xa")
        self.assertEqual(len(self.eng.store.visible()), 1)

    def test_focus_leaving_every_window_keeps_drawing(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.window_event("activewindowv2>>0xa")
        self.ft.window_event("activewindowv2>>")
        self.assertEqual(len(self.eng.store.visible()), 1)

    def test_one_failed_lookup_does_not_close_the_window(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        saved = self.wb.pop("0xa")
        self.ft.poll()
        self.assertEqual(len(self.eng.store.items), 1)
        self.wb["0xa"] = saved
        self.ft.poll()
        del self.wb["0xa"]
        self.ft.poll()
        self.ft.poll()
        self.assertEqual(self.eng.store.items, {})

    def test_closewindow_drops_with_fade(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.window_event("closewindow>>a")
        self.assertEqual(self.eng.store.items, {})
        self.assertTrue(self.ops("remove")[-1]["fade"])

    def test_minimize_and_restore(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        self.ft.on_window(we.WindowEvent("minimize", "0xa"))
        self.assertEqual(self.eng.store.visible(), [])
        self.ft.on_window(we.WindowEvent("restore", "0xa"))
        self.assertEqual(len(self.eng.store.visible()), 1)

    def test_follow_false_stays_put(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}, "follow": False})
        x0 = self.box_x()
        self.wb["0xa"] = Box(300, 100, 800, 600)
        self.ft.window_moved("0xa")
        self.assertEqual(self.box_x(), x0)


class Dom(Base):
    def test_scroll_moves_and_rate_limit_leaves_poll_to_catch_up(self):
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"n": 12}})
        self.dom["nd7"] = Box(300, 250, 100, 30)
        self.assertEqual(self.ft.dom_event({"draw_ev": "scroll"}), 1)
        self.dom["nd7"] = Box(300, 200, 100, 30)
        self.t[0] += 0.01                                       # inside 1/30 s: skipped
        self.assertEqual(self.ft.dom_event({"draw_ev": "scroll"}), 0)
        self.assertEqual(self.eng.store.get("d1").at.box.y, 250)
        self.ft.poll()                                          # the next poll picks the final position up
        self.assertEqual(self.eng.store.get("d1").at.box.y, 200)

    def test_rate_limit_is_30hz(self):
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"n": 12}})
        moved = 0
        for i in range(50):                                     # a burst of 50 events in one second
            self.t[0] += 0.02
            self.dom["nd7"] = Box(300, 300 - i - 1, 100, 30)
            moved += self.ft.dom_event({"draw_ev": "scroll"})
        self.assertLessEqual(moved, 30)
        self.assertGreaterEqual(moved, 20)

    def test_out_of_viewport_fades_and_drops(self):
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"n": 12}})
        self.dom["nd7"] = None
        self.ft.dom_event({"draw_ev": "scroll"})
        self.assertEqual(self.eng.store.items, {})
        self.assertEqual(self.ev[-1][1], {"op": "remove", "id": "d1", "fade": True})

    def test_unchanged_box_emits_nothing(self):
        self.eng.draw({"do": "draw", "shape": "circle", "at": {"n": 12}})
        n = len(self.ev)
        self.ft.dom_event({"draw_ev": "layout"})
        self.assertEqual(len(self.ev), n)

    def test_mark_vanishes_needs_two_polls(self):
        self.eng.draw({"do": "draw", "shape": "box", "at": {"mark": "m1"}})
        ft = FollowTracker(self.eng, FollowSources(mark_box=lambda r: None), now=lambda: self.t[0])
        ft.poll(force=True)
        self.assertEqual(len(self.eng.store.items), 1)
        ft.poll(force=True)
        self.assertEqual(self.eng.store.items, {})


class BridgeFile(unittest.TestCase):
    """the extension's drawing-follow page actions keep their contract (no browser here, so check the source)."""

    def test_contract(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "extension", "src", "content", "actions", "review.js")) as f:
            src = f.read()
        for needle in ("draw_anchor", "draw_rects", "draw_watch", "data-nd", "requestAnimationFrame", "t - last < 33",
                       "viewport", "chrome", "draw_ev"):
            self.assertIn(needle, src)


if __name__ == "__main__":
    unittest.main()
