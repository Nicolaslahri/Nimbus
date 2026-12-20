"""winfix-r3:models: stale-while-refresh model probes, declined confirm ends the task, open fast path, WM_CLOSE result."""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import desktop  # noqa: E402
import nimbusd  # noqa: E402


def _settle():  # winfix-r4:models-sys  the first remote probe now runs in the background
    for _ in range(100):
        if not nimbusd._found.get("busy"):
            return
        time.sleep(0.02)


class FoundProvidersR3(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        p = mock.patch.dict(os.environ, {"NIMBUS_DATA": self._tmp.name})
        p.start()
        self.addCleanup(p.stop)
        nimbusd._found.clear()
        nimbusd._found.update(t=0.0, list=[])

    def test_stale_list_returned_at_once_and_refreshed_in_background(self):
        gate = threading.Event()
        calls = []

        def fake(url, key="", timeout=0.6):
            calls.append(url)
            if len(calls) > 1:
                gate.wait(3)
            return ["m"]
        cfg = {"servers": [{"url": "http://192.168.0.5:1/v1"}]}
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", []), mock.patch.object(nimbusd, "_server_models", fake):
            nimbusd.found_providers(cfg)
            _settle()
            first = nimbusd.found_providers(cfg)
            nimbusd._found["t"] = time.time() - 120  # stale
            t = time.time()
            again = nimbusd.found_providers(cfg)
            self.assertLess(time.time() - t, 0.5)  # did not wait for the slow refresh
            self.assertEqual(again, first)
            gate.set()
            for _ in range(50):
                if not nimbusd._found.get("busy"):
                    break
                time.sleep(0.05)
            self.assertEqual(len(calls), 2)

    def test_failed_remote_not_asked_again_for_five_minutes(self):
        calls = []

        def fake(url, key="", timeout=0.6):
            calls.append(url)
            raise OSError("no route")
        cfg = {"servers": [{"url": "http://192.168.0.99:8090/v1"}]}
        with mock.patch.object(nimbusd, "LOCAL_SERVERS", []), mock.patch.object(nimbusd, "_server_models", fake):
            nimbusd.found_providers(cfg)
            _settle()
            nimbusd._found["t"] = 0.0
            nimbusd.found_providers(cfg)  # stale -> background, which must skip the downed server
            for _ in range(50):
                if not nimbusd._found.get("busy"):
                    break
                time.sleep(0.05)
            self.assertEqual(len(calls), 1)
            nimbusd.found_providers(cfg, fresh=True)  # an explicit connect always tries
            _settle()
            self.assertEqual(len(calls), 2)


class DeclinedConfirm(unittest.TestCase):
    def test_declined_confirm_does_not_ask_the_model_again(self):
        events = []
        brain = mock.Mock()

        def ask(parts, on_action=None):
            on_action({"do": "key", "keys": "delete"})
            return {"done": False}
        brain.ask.side_effect = ask
        d = mock.MagicMock()
        d.cfg = {"max_turns": 5}
        d.overlay_until = 0.0
        d.history = []
        d.take_brain.return_value = brain
        d.last_task_end = 0
        d.bridge = mock.MagicMock()
        t = nimbusd.Task(d, "delete the file", False)
        t.page = t.win = None
        t.screen = mock.MagicMock()
        t.screen.to_image.return_value = [0, 0]
        t.screen.shot.return_value = ""
        t.screen.shot_ex.return_value = ("", {})
        t.follow_monitor = lambda turn: None
        t.windows = lambda: []
        t.other_monitors = lambda: None
        t.page_note = lambda w: None
        t.run_actions = lambda acts, w: ["Press delete: the user said no"]
        with mock.patch.object(nimbusd, "emit", lambda ev, d=None: events.append((ev, d))), \
                mock.patch.object(nimbusd, "hypr", lambda *a, **k: {"x": 0, "y": 0}), \
                mock.patch.object(nimbusd, "WIN", False), \
                mock.patch.object(nimbusd, "load_notes", lambda a: None), \
                mock.patch.object(nimbusd.memory, "for_model", lambda *a, **k: ""):
            t.claude("m", "delete the file")
        self.assertEqual(brain.ask.call_count, 1, events)
        self.assertEqual(events[-1][0], "exit")
        self.assertTrue(events[-1][1]["ok"])


def _fast_task(text, **dkw):
    """A real Task on a mock daemon, with everything ahead of the instant route answering "nothing for me"."""
    d = mock.MagicMock()
    d.cfg = {}
    d.last_app, d.last_task_end = "", 0
    d.offline_gate = lambda *a, **k: False
    d.region_engine.return_value.handle_text.return_value = False
    for k, v in dkw.items():
        setattr(d, k, v)
    t = nimbusd.Task(d, text, False)
    t.answer_pending = lambda t0: False
    t.reply_request = lambda model, t0: False
    t.windows = lambda: []
    return t


class OpenFastPath(unittest.TestCase):
    def _go(self, t, fp, open_effect):
        said = []
        with mock.patch.object(nimbusd, "fast_path", return_value=fp), \
                mock.patch.object(nimbusd, "open_command", **open_effect), \
                mock.patch.object(nimbusd.lh, "intercept", return_value=False), \
                mock.patch.object(nimbusd.where_is, "handle", return_value=False), \
                mock.patch.object(nimbusd, "emit", lambda ev, d=None: said.append((ev, d))):
            t.go("m")
        return said

    def test_not_installed_app_is_not_announced(self):
        t = _fast_task("open paint", overlay_until=0.0)
        said = self._go(t, ("Opening Paint", [{"do": "open", "target": "paint"}]),
                        {"side_effect": ValueError("Paint isn't installed.")})
        self.assertNotIn(("say", "Opening Paint"), said)
        self.assertIn(("say", "Paint isn't installed."), said)

    def test_clear_drawing_only_when_something_is_drawn(self):
        for until, expect in ((0.0, False), (time.time() + 99, True)):
            t = _fast_task("open notepad", overlay_until=until, overlay=["x"])
            t.run_actions = lambda acts, w: []
            self._go(t, ("Opening notepad", [{"do": "open", "target": "notepad"}]), {"return_value": "x"})
            self.assertEqual(t.d.draw.clear.called, expect)   # speed-live: the clear is silent (screen_gate.silent_clear)


class CloseWindow(unittest.TestCase):
    def test_refused_wm_close_raises(self):
        import types
        import winsys
        u = types.SimpleNamespace(GetForegroundWindow=lambda: 5, PostMessageW=lambda *a: 0)
        with mock.patch.object(desktop, "_win", return_value=types.SimpleNamespace(u=u)), \
                mock.patch.object(winsys, "top_window", return_value=7):
            with self.assertRaises(RuntimeError):
                desktop._win_dispatch("hl.dsp.window.close()")


if __name__ == "__main__":
    unittest.main()
