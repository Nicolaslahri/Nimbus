import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import win_uia as U  # noqa: E402


def row(ct, name, box, **kw):
    return {"ctype": ct, "name": name, "box": box, **kw}


WIN = (0, 0, 800, 600)


class Pure(unittest.TestCase):
    def test_filter(self):
        rows = [row(50000, "Save", (10, 10, 70, 40)),
                row(50000, "", (10, 50, 70, 80)),                       # nameless button: dropped
                row(50004, "", (100, 10, 300, 40)),                     # nameless edit: kept
                row(50020, "label", (10, 90, 70, 110)),                 # text: not interactive
                row(50000, "Tiny", (1, 1, 2, 2)),                       # no size
                row(50000, "Away", (900, 10, 970, 40)),                 # outside the window
                row(50000, "Hidden", (10, 10, 70, 40), offscreen=True)]
        els, total = U.build(rows, WIN)
        self.assertEqual([e.name for e in els], ["Save", ""])
        self.assertEqual(total, 2)

    def test_order_and_cap(self):
        rows = [row(50000, f"b{i}", (i * 20, 10 + (i % 2) * 5, i * 20 + 15, 40)) for i in range(10)]
        rows.append(row(50004, "f", (700, 300, 780, 330), focused=True))
        els, total = U.build(rows, WIN, max_nodes=5)
        self.assertEqual(len(els), 5)
        self.assertEqual(total, 11)
        self.assertIn("f", [e.name for e in els])            # the focused control survives the cap
        self.assertEqual([e.n for e in els], [1, 2, 3, 4, 5])
        ys = [e.box[1] // 24 for e in els]
        self.assertEqual(ys, sorted(ys))

    def test_password_value_dropped(self):
        els, _ = U.build([row(50004, "Pass", (10, 10, 100, 40), value="hunter2", password=True)], WIN)
        self.assertEqual(els[0].value, "")
        self.assertNotIn("hunter2", U.describe(els[0]))

    def test_describe_and_note(self):
        els, total = U.build([row(50002, "Dark mode", (10, 10, 110, 40), state="on"),
                              row(50004, "File name", (10, 60, 210, 90), value="a" * 100, focused=True,
                                  enabled=False)], WIN)
        s = U.describe(els[0], lambda x, y: (x * 2, y * 2))
        self.assertEqual(s, "1 checkbox “Dark mode” (120,50) on")
        d = U.describe(els[1])
        self.assertIn("edit “File name” = “", d)
        self.assertTrue(d.endswith("focused disabled"))
        self.assertLess(len(d), 120)
        n = U.note(U.Snapshot(1, "Win", els, total=5))
        self.assertIn("3 more", n["more"])
        self.assertIsNone(U.note(None))
        self.assertIsNone(U.note(U.Snapshot(1, "Win", [])))

    def test_find(self):
        els, _ = U.build([row(50000, "Save", (10, 10, 70, 40)), row(50000, "Save As…", (80, 10, 150, 40)),
                          row(50011, "Open recent", (10, 60, 90, 80))], WIN)
        s = U.Snapshot(1, "w", els)
        self.assertEqual(s.find("save").name, "Save")
        self.assertEqual(s.find("recent").name, "Open recent")
        self.assertIsNone(s.find("zzz"))
        self.assertIsNone(s.get("x"))
        self.assertEqual(s.get("2").n, 2)


class FakeBE:
    def __init__(self, delay=0.0):
        self.delay, self.acted = delay, []

    def rows(self, hwnd):
        time.sleep(self.delay)
        return "Notepad", WIN, [row(50000, "OK", (10, 10, 70, 40), raw="el1")]

    def act(self, el, what, text=""):
        self.acted.append((el, what, text))
        return "invoked"


class Backend(unittest.TestCase):
    def setUp(self):
        self._f, self._w, self._s, self._l = U._factory, U._worker, dict(U._slow), U._last
        U._worker, U._last = None, None
        U._slow.clear()

    def tearDown(self):
        U._factory, U._worker, U._last = self._f, self._w, self._l
        U._slow.clear()
        U._slow.update(self._s)

    def test_snapshot_and_act(self):
        be = FakeBE()
        U._factory = lambda: be
        s = U.snapshot(42)
        self.assertEqual(s.title, "Notepad")
        self.assertEqual(s.elems[0].raw, "el1")
        self.assertIs(U.snapshot(42), s)                    # inside the TTL: reused
        self.assertEqual(U.act(s.elems[0], "press"), "invoked")
        self.assertEqual(be.acted, [("el1", "press", "")])

    def test_slow_window_is_skipped(self):
        be = FakeBE(delay=0.5)
        U._factory = lambda: be
        self.assertIsNone(U.snapshot(7, deadline=0.1))
        t = time.time()
        self.assertIsNone(U.snapshot(7, deadline=0.1))      # skipped without waiting
        self.assertLess(time.time() - t, 0.05)
        time.sleep(0.5)

    def test_backend_missing(self):
        def boom():
            raise ImportError("no comtypes")
        U._factory = boom
        self.assertIsNone(U.snapshot(5))
        self.assertIsNone(U.turn_note(hwnd=5))

    def test_act_busy_when_app_blocks(self):
        class Block(FakeBE):
            def act(self, el, what, text=""):
                time.sleep(0.4)
                return "invoked"
        be = Block()
        U._factory = lambda: be
        s = U.snapshot(9)
        self.assertEqual(U.act(s.elems[0], "press", timeout=0.05), "busy")

    def test_unavailable_off_windows(self):
        orig = U.WIN
        U.WIN = False            # patched, so the test means the same on real Windows
        try:
            U._factory = U._Backend
            self.assertFalse(U.available())
            self.assertIsNone(U.snapshot())
            self.assertEqual(U.foreground(), 0)
        finally:
            U.WIN = orig

    def test_current_only_this_turns_list(self):
        be = FakeBE()
        U._factory = lambda: be
        U._shown = None
        self.assertIsNone(U.current())                       # nothing shown yet
        U._last = None
        n = U.turn_note(hwnd=42)
        self.assertIsNotNone(n)
        o_fg = U.foreground
        U.foreground = lambda: 42                            # (real foreground on Windows; fixed here)
        try:
            self.assertEqual(U.current().hwnd, 42)
        finally:
            U.foreground = o_fg
        U.forget()                                           # a turn with a browser note instead
        self.assertIsNone(U.current())
        U.turn_note(hwnd=42)
        U._shown.at -= 120                                   # too old (checked before the window)
        self.assertIsNone(U.current())

    def test_current_needs_same_front_window(self):
        U._factory = lambda: FakeBE()
        U.turn_note(hwnd=42)
        o_w, o_f = U.WIN, U.foreground
        U.WIN = True
        try:
            U.foreground = lambda: 42
            self.assertIsNotNone(U.current())
            U.foreground = lambda: 99                        # the user or an earlier action changed the window
            self.assertIsNone(U.current())
        finally:
            U.WIN, U.foreground = o_w, o_f

    def test_turn_without_elements_forgets(self):
        U._factory = lambda: FakeBE()
        U.turn_note(hwnd=42)
        self.assertIsNotNone(U._shown)
        U._last = None
        U._slow[43] = time.time() + 99                       # window skipped as slow: no list this turn
        self.assertIsNone(U.turn_note(hwnd=43))
        self.assertIsNone(U.current())

    def test_first_call_is_not_a_timeout_while_backend_loads(self):
        gate = threading.Event()

        def slow_factory():
            gate.wait(2)
            return FakeBE()
        U._factory = slow_factory
        self.assertIsNone(U.snapshot(11, deadline=0.1))      # backend still loading: skipped
        self.assertNotIn(11, U._slow)                        # ... and the window is not blamed
        gate.set()
        U._worker.ready.wait(2)
        self.assertIsNotNone(U.snapshot(11))

    def test_warm_starts_worker(self):
        U._factory = lambda: FakeBE()
        U.warm()
        self.assertIsNotNone(U._worker)
        self.assertTrue(U._worker.ready.wait(2))

    def test_stale_element_is_not_clicked_by_mouse(self):
        class Dead(FakeBE):
            gone = True

            def act(self, el, what, text=""):
                return "point"

            def alive(self, el, box):
                return not self.gone
        be = Dead()
        U._factory = lambda: be
        s = U.snapshot(5)
        self.assertEqual(U.act(s.elems[0], "press"), "stale")
        self.assertFalse(U.alive(s.elems[0]))
        be.gone = False
        self.assertEqual(U.act(s.elems[0], "press"), "point")
        self.assertTrue(U.alive(s.elems[0]))

    def test_act_thread_joins_and_leaves_com(self):
        log = []

        class Com(FakeBE):
            def thread_init(self):
                log.append(("init", threading.current_thread().name))
                return True

            def thread_exit(self):
                log.append(("exit", threading.current_thread().name))

            def act(self, el, what, text=""):
                log.append(("act", threading.current_thread().name))
                return "invoked"
        U._factory = lambda: Com()
        s = U.snapshot(5)
        self.assertEqual(U.act(s.elems[0], "press"), "invoked")
        time.sleep(0.05)
        self.assertEqual([k for k, _ in log], ["init", "act", "exit"])
        self.assertEqual({n for _, n in log}, {"uia-act"})   # not the worker thread that made the elements

    def test_chromium_window_types_with_keys(self):
        be = FakeBE()
        U._factory = lambda: be
        s = U.snapshot(5)
        orig = U.window_class
        try:
            U.window_class = lambda h: "Chrome_WidgetWin_1"
            U.act(s.elems[0], "type", "hi")
            U.window_class = lambda h: "Notepad"
            U.act(s.elems[0], "type", "hi")
        finally:
            U.window_class = orig
        self.assertEqual([w for _, w, _ in be.acted], ["type_keys", "type"])


if __name__ == "__main__":
    unittest.main()


class Integration(unittest.TestCase):
    def test_act_ui_paths(self):
        import types
        import nimbusd
        els, _ = U.build([row(50000, "Save", (10, 10, 70, 40), raw="r"), row(50004, "Name", (10, 60, 110, 90), raw="e")], WIN)
        U._shown = U.Snapshot(1, "w", els)
        calls = []

        class H:
            def move(s, x, y): calls.append(("move", x, y))
            def click(s, b, c): calls.append(("click", b, c))
            def type(s, t): calls.append(("type", t))
            def keys(s, k): calls.append(("keys", k))
        t = types.SimpleNamespace(hands=H(), screen=types.SimpleNamespace(x=0, y=0), probe=lambda g: None)
        t.ui_elem = lambda a: nimbusd.Task.ui_elem(t, a)
        orig, orig_fg = U.act, U.foreground
        U.foreground = lambda: 1                          # the list's window is in front
        try:
            U.act = lambda e, what, text="", timeout=1.5: "invoked"
            self.assertEqual(nimbusd.Task.act_ui(t, {"do": "ui_click", "n": 1}), "ok")
            self.assertEqual(calls, [])                                   # pattern used, no mouse
            U.act = lambda e, what, text="", timeout=1.5: "point"
            nimbusd.Task.act_ui(t, {"do": "ui_click", "n": 1})
            self.assertEqual(calls, [("move", 40, 25), ("click", "left", 1)])
            calls.clear()
            U.act = lambda e, what, text="", timeout=1.5: "focused"
            nimbusd.Task.act_ui(t, {"do": "ui_type", "name": "name", "text": "hi", "enter": True})
            self.assertEqual(calls, [("move", 60, 75), ("keys", "ctrl+a"), ("type", "hi"), ("keys", "Return")])
            calls.clear()
            U.act = lambda e, what, text="", timeout=1.5: "set"      # already typed and focused: only Enter is sent
            nimbusd.Task.act_ui(t, {"do": "ui_type", "n": 2, "text": "hi", "enter": True})
            self.assertEqual(calls, [("keys", "Return")])
            calls.clear()
            U.act = lambda e, what, text="", timeout=1.5: "stale"
            self.assertTrue(nimbusd.Task.act_ui(t, {"do": "ui_click", "n": 1}).startswith("FAILED"))
            self.assertEqual(calls, [])                                 # a gone control is never clicked at old coordinates
            orig_alive = U.alive
            U.alive = lambda e, timeout=0.8: False
            self.assertTrue(nimbusd.Task.act_ui(t, {"do": "ui_click", "n": 1, "count": 2}).startswith("FAILED"))
            self.assertEqual(calls, [])
            U.alive = orig_alive
            self.assertTrue(nimbusd.Task.act_ui(t, {"do": "ui_click", "n": 9}).startswith("FAILED"))
            U._shown = None                                             # no list shown this turn: nothing resolves
            self.assertTrue(nimbusd.Task.act_ui(t, {"do": "ui_click", "n": 1}).startswith("FAILED"))
        finally:
            U.act, U.foreground = orig, orig_fg
