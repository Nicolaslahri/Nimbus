"""Windows parity for drawings v2, tested on any OS (offscreen Qt where there is no real Windows).

Not covered here (needs a real Windows session, see docs/drawing.md): setMask / alpha-1 hit-window hit testing,
SetWinEventHook, DwmGetWindowAttribute bounds, PMv2 awareness, Windows Ink pressure."""
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ.pop("QT_QPA_PLATFORMTHEME", None)

import draw_dpi  # noqa: E402
import draw_hits  # noqa: E402
import follow_win  # noqa: E402
from drawing import win_events  # noqa: E402
import ink_window  # noqa: E402

try:
    from PySide6.QtCore import QObject, Signal, Slot
    from PySide6.QtGui import QGuiApplication
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

_app = None


def app():
    global _app
    if _app is None:
        _app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    return _app


class DpiTests(unittest.TestCase):
    def test_pure(self):
        self.assertEqual(draw_dpi.dpr_from_dpi(96), 1.0)
        self.assertEqual(draw_dpi.dpr_from_dpi(144), 1.5)
        self.assertEqual(draw_dpi.dpr_from_dpi(143), 1.5)
        self.assertEqual(draw_dpi.dpr_from_dpi(0), 1.0)
        self.assertEqual(draw_dpi.scale_rect((0, 0, 3840, 2160), 1.5), (0, 0, 2560, 1440))
        self.assertEqual(draw_dpi.physical_rect((10, 20, 1280, 720), 1.5), (15, 30, 1935, 1110))

    def test_noop_off_windows(self):
        if sys.platform != "win32":
            self.assertEqual(draw_dpi.enable_pmv2(), "none")
            self.assertEqual(draw_dpi.qt_platform_args(), [])
            self.assertEqual(draw_dpi.monitor_info(), {})


class HitsPure(unittest.TestCase):
    def test_route_flag(self):
        self.assertEqual(draw_hits.hit_route({}), "mask")
        self.assertEqual(draw_hits.hit_route({"NIMBUS_DRAW_HITS": "WINDOWS"}), "windows")
        self.assertEqual(draw_hits.hit_route({"NIMBUS_DRAW_HITS": "bogus"}), "mask")

    def test_items_keep_ids_and_skip_empty(self):
        it = draw_hits.mask_items([{"x": 0, "y": 0, "w": 5, "h": 5, "id": "a"}, {"x": 9, "y": 9, "w": 0, "h": 4, "id": "z"},
                                   {"x": 10.5, "y": 1, "w": 3, "h": 3, "id": "b"}])
        self.assertEqual([i for _, i in it], ["a", "b"])
        self.assertEqual(it[1][0], (10, 1, 4, 3))

    def test_cap_merges_but_covers_everything(self):
        hits = [{"x": i * 10, "y": 0, "w": 8, "h": 8, "id": f"d{i}"} for i in range(200)]
        items = draw_hits.mask_items(hits)
        self.assertLessEqual(len(items), 64)
        for h in hits:   # every original rect is inside some merged rect
            self.assertTrue(any(r[0] <= h["x"] and r[1] <= h["y"] and r[0] + r[2] >= h["x"] + h["w"] and r[1] + r[3] >= h["y"] + h["h"]
                               for r, _ in items))


class FollowWinPure(unittest.TestCase):
    def test_addresses(self):
        self.assertEqual(follow_win.hwnd_addr(0x80A1B2), "0x80a1b2")
        self.assertEqual(follow_win.addr_hwnd("0xff"), 255)
        self.assertEqual(follow_win.addr_hwnd("FF"), 255)
        self.assertEqual(follow_win.addr_hwnd(follow_win.hwnd_addr(123456)), 123456)

    def test_coalescer_keeps_last_event(self):
        t = [0.0]
        c = follow_win.Coalescer(0.1, now=lambda: t[0])
        self.assertTrue(c.allow(1))
        t[0] = 0.02
        self.assertFalse(c.allow(1))
        self.assertTrue(c.allow(2))          # another window is independent
        self.assertEqual(c.flush(), [])      # interval not over
        t[0] = 0.2
        self.assertEqual(c.flush(), [1])     # the swallowed final position is delivered
        self.assertEqual(c.flush(), [])

    def test_feed_filters_and_throttles(self):
        evs, t = [], [0.0]
        s = follow_win.WinEventSource(evs.append, follow_win.Coalescer(0.1, now=lambda: t[0]))
        L = win_events.EVENT_OBJECT_LOCATIONCHANGE
        self.assertIsNotNone(s.feed(L, 9))
        self.assertIsNone(s.feed(L, 9))                       # throttled
        self.assertIsNone(s.feed(L, 9, id_object=-4))         # caret / cursor, not a window
        self.assertIsNone(s.feed(L, 0))
        t[0] = 1.0
        self.assertEqual(s.flush(), 1)
        self.assertEqual([(e.kind, e.addr) for e in evs], [("move", "0x9"), ("move", "0x9")])
        s.feed(win_events.EVENT_OBJECT_DESTROY, 9)
        self.assertEqual(evs[-1].kind, "close")
        self.assertFalse(s.start() if sys.platform != "win32" else False)

    def test_drives_follow_tracker_like_hyprland(self):
        from dataclasses import replace
        from drawing.engine import DrawEngine
        from drawing.follow import FollowTracker
        from drawing.geometry import Box, Monitor, ShotMap
        from drawing import providers
        shot = ShotMap.plain("M", 0, 0, 1000, 800, 1000, 800)
        src = providers.build_sources(shot, marks=[{"id": "m1", "n": 1, "name": "Save", "role": "button", "box": [100, 100, 80, 30]}])
        eng = DrawEngine(lambda e, d: None, lambda: src, lambda: [Monitor("M", 0, 0, 1000, 800)])
        self.assertTrue(eng.draw({"do": "draw", "shape": "box", "at": {"px": [100, 100]}}).get("ok"))
        d = next(iter(eng.store.items.values()))
        d.at = replace(d.at, window="0xff", window_box=Box(0, 0, 500, 500, "", "win"))
        rect = {"v": (50, 20, 500, 500)}
        fs = follow_win.win_sources(lambda h: rect["v"], lambda: "0xff")
        ft = FollowTracker(eng, fs)
        before = d.at.box.x
        follow_win.WinEventSource(ft.on_window).feed(win_events.EVENT_OBJECT_LOCATIONCHANGE, 0xFF)
        self.assertAlmostEqual(d.at.box.x, before + 50)
        # window destroyed: the poll drops the drawing (after two misses) instead of leaving it floating
        rect["v"] = None
        ft.poll()
        ft.poll()
        self.assertNotIn(d.id, eng.store.items)

    def test_uia_stub_never_drops(self):
        u = follow_win.UiaResolver()
        self.assertIsNone(u.mark_box("x"))
        u.remember("x", "BOX")
        self.assertEqual(u.mark_box("x"), "BOX")
        fs = follow_win.win_sources(lambda h: None, lambda: "")
        self.assertIsNone(fs.mark_box)    # default: no re-resolve at all


class InkPure(unittest.TestCase):
    def test_to_physical(self):
        out = ink_window.to_physical([[[10, 20, 0.3], [11, 21]]], (1920, 100), 1.5)
        self.assertEqual(out, [[[1935.0, 130.0, 0.3], [1936.5, 131.5, 0.5]]])

    def test_pick_screen(self):
        self.assertEqual(ink_window.pick_screen_name(["A", "B"], "B", "A"), "B")
        self.assertEqual(ink_window.pick_screen_name(["A", "B"], "", "B"), "B")
        self.assertEqual(ink_window.pick_screen_name(["A", "B"], "gone", None), "A")
        self.assertIsNone(ink_window.pick_screen_name([], "", None))

    @unittest.skipUnless(HAVE_QT, "PySide6 missing")
    def test_pen_host_idempotent_and_contract(self):
        a = app()
        made, sent = [], []

        class W:
            def __init__(s, sc): made.append(s); s.closed = False; s.fin = 0
            def finish(s): s.fin += 1
            def close_window(s): s.closed = True
        h = ink_window.PenHost(a, sent.append, make_window=W)
        h.handle("pen", True, "")
        h.handle("pen", True, "")     # every DrawScreen forwards the same event
        self.assertEqual(len(made), 1)
        h.handle("pen_finish")
        self.assertEqual(made[0].fin, 1)
        h._on_done({"cmd": "ink_done", "strokes": []})
        self.assertEqual(sent[-1]["cmd"], "ink_done")
        self.assertTrue(made[0].closed)
        self.assertIsNone(h.window)
        h.handle("pen", True, "")
        h._on_cancel()
        self.assertEqual(sent[-1], {"cmd": "pen_cancel"})
        h.handle("pen_finish")          # no window: ignored

    @unittest.skipUnless(HAVE_QT, "PySide6 missing")
    def test_ink_window_reports_physical_strokes(self):
        a = app()
        got = []
        sc = a.primaryScreen()
        w = ink_window.InkWindow(sc, got.append, lambda: got.append("cancel"), provider=lambda s: ((1000, 200, 2920, 1280), 2.0))
        self.assertIsNotNone(w.root)
        w._finished([[[5, 6, 0.7], [7, 8, 0.7]]])
        self.assertEqual(got[0]["cmd"], "ink_done")
        self.assertEqual(got[0]["strokes"], [[[1010.0, 212.0, 0.7], [1014.0, 216.0, 0.7]]])
        self.assertEqual(got[0]["screen"], sc.name())
        w.root.cancelled.emit()
        self.assertEqual(got[-1], "cancel")
        w.close_window()


if HAVE_QT:
    class FakeBridge(QObject):
        client = Signal(str)

        def __init__(self):
            super().__init__()
            self.sent = []

        @Slot(str)
        def send(self, line):
            self.sent.append(line)


PAYLOAD = {"id": "d1", "screen": "OFF", "shape": "box", "hits": [[100, 100, 60, 40]], "seconds": 0, "label": "Save",
           "prims": [{"k": "path", "role": "stroke", "d": "M 100 100 L 160 100 L 160 140 L 100 140 Z", "w": 4, "len": 200}]}


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class DrawScreenTests(unittest.TestCase):
    def make(self, route):
        a = app()
        sc = a.primaryScreen()
        sent = []
        br = FakeBridge()
        ds = draw_hits.DrawScreen(sc, (0, 0, 1920, 1080), "OFF", ROOT / "windows" / "draw_overlay.qml", br, sent.append, route=route)
        self.assertEqual(ds.view.errors(), [])
        self.assertIsNotNone(ds.view.rootObject())
        return a, ds, br, sent

    def event(self, br, a, op):
        br.client.emit(json.dumps({"ev": "draw2", "data": op}))
        a.processEvents()

    def test_mask_route_click_region_only(self):
        a, ds, br, sent = self.make("mask")
        self.event(br, a, {"op": "upsert", "d": PAYLOAD})
        self.assertTrue(ds._shown)
        self.assertEqual(ds._rects, [(100, 100, 60, 40)])
        self.assertIsNone(ds.pool)
        self.event(br, a, {"op": "remove", "id": "d1"})
        self.assertEqual(ds._rects, [])           # not clickable the moment it starts leaving
        ds.setActive(False)

    def test_windows_route_pool_and_click(self):
        a, ds, br, sent = self.make("windows")
        self.event(br, a, {"op": "upsert", "d": PAYLOAD})
        self.assertEqual(len(ds.pool.wins), 1)
        w = ds.pool.wins[0]
        self.assertEqual((w.width(), w.height()), (60, 40))
        self.assertEqual(w.rect_id, "d1")
        w._click("d1", "left", 3.0)
        self.assertEqual(sent[-1], {"cmd": "draw_click", "id": "d1", "button": "left"})
        # moving the drawing re-uses the same hit window
        moved = dict(PAYLOAD, hits=[[300, 300, 60, 40]])
        self.event(br, a, {"op": "upsert", "d": moved})
        self.assertEqual(len(ds.pool.wins), 1)
        self.assertEqual((w.x() - ds.screen.geometry().x(), w.y() - ds.screen.geometry().y()), (300, 300))
        ds.setActive(False)
        self.assertFalse(w.isVisible())

    def test_windows_route_chip_split_and_cap(self):
        a, ds, br, sent = self.make("windows")
        d = dict(PAYLOAD, hits=[], chip={"x": 10, "y": 10, "n": 2, "total": 4, "prev": True,
                                           "group": "g1", "next_label": "Next"})
        self.event(br, a, {"op": "upsert", "d": d})
        w = ds.pool.wins[0]
        self.assertEqual(w.rect_id, "d1#chip")
        w._click("d1#chip", "left", 180.0)
        self.assertEqual(sent[-1], {"cmd": "draw_step", "group": "g1", "dir": 1})
        w._click("d1#chip", "left", 90.0)
        self.assertEqual(sent[-1], {"cmd": "draw_step", "group": "g1", "dir": -1})
        n = len(sent)
        w._click("d1#chip", "left", 10.0)       # on the "2 / 4" text: nothing
        self.assertEqual(len(sent), n)
        many = dict(PAYLOAD, id="d2", chip=None, hits=[[i * 12, 500, 10, 10] for i in range(120)])
        self.event(br, a, {"op": "upsert", "d": many})
        self.assertLessEqual(len([x for x in ds.pool.wins if x.isVisible()]), 64)
        ds.setActive(False)

    def test_dpr_refresh_remaps_and_resends(self):
        a, ds, br, sent = self.make("mask")
        self.event(br, a, {"op": "upsert", "d": PAYLOAD})
        self.assertEqual(ds._rects, [(100, 100, 60, 40)])
        ds._provider = lambda s: ((0, 0, 1920, 1080), 2.0)       # the user moved to 200 % scaling
        self.assertTrue(ds.refresh())
        a.processEvents()
        self.assertEqual(ds._rects, [(50, 50, 30, 20)])           # DIPs follow the new DPR
        self.assertFalse(ds.refresh())
        ds.setActive(False)

    def test_watcher_refreshes_all(self):
        a, ds, br, sent = self.make("mask")
        calls = []
        ds.refresh = lambda: calls.append(1) or True
        w = draw_dpi.DprWatcher(a, [ds])
        self.assertTrue(calls)       # hooking a screen refreshes once
        n = len(calls)
        self.assertEqual(w.refresh_all(), 1)
        self.assertEqual(len(calls), n + 1)

    def test_expiry_and_screen_gone_report_back(self):
        a, ds, br, sent = self.make("mask")
        self.event(br, a, {"op": "upsert", "d": PAYLOAD})
        ds.screen_gone()
        self.assertEqual(sent[-1], {"cmd": "draw_cleared", "id": "d1"})
        self.assertFalse(ds._shown)

    def test_pen_event_goes_to_host_once(self):
        a, ds, br, sent = self.make("mask")
        calls = []

        class H:
            def handle(self, op, on, screen): calls.append((op, on, screen))
        draw_hits.DrawScreen.pen_host = H()
        try:
            self.event(br, a, {"op": "pen", "on": True, "screen": "OFF"})
            self.event(br, a, {"op": "pen_finish"})
        finally:
            draw_hits.DrawScreen.pen_host = None
        self.assertEqual(calls, [("pen", True, "OFF"), ("pen_finish", True, "")])

    def test_exit_event_clears(self):
        a, ds, br, sent = self.make("mask")
        self.event(br, a, {"op": "upsert", "d": PAYLOAD})
        br.client.emit(json.dumps({"ev": "exit", "data": {}}))
        a.processEvents()
        self.assertEqual(ds._rects, [])
        ds.setActive(False)


if __name__ == "__main__":
    unittest.main()
