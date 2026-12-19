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
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.d = mock.MagicMock()
        t.d.cfg = {"max_turns": 5}
        t.d.overlay_until = 0.0
        t.d.history = []
        t.d.take_brain.return_value = brain
        t.stopped, t.why, t.queued_media, t.video_seen, t.premiere_seen = False, "", False, False, False
        t.page = t.win = None
        t.dry = False
        t.n = 0
        t.probes = []
        t.screen = mock.MagicMock()
        t.screen.to_image.return_value = [0, 0]
        t.screen.shot.return_value = ""
        t.d.last_task_end = 0
        t.d.bridge = mock.MagicMock()
        t.follow_monitor = lambda turn: None
        t.windows = lambda: []
        t.other_monitors = lambda: None
        t.page_note = lambda w: None
        t.run_actions = lambda acts, w: ["Press delete: the user said no"]
        with mock.patch.object(nimbusd, "emit", lambda ev, d=None: events.append((ev, d))), \
                mock.patch.object(nimbusd, "hypr", lambda *a, **k: {"x": 0, "y": 0}), \
                mock.patch.object(nimbusd, "WIN", False), \
                mock.patch.object(nimbusd, "load_notes", lambda a: None), \
                mock.patch.object(nimbusd.memory, "for_model", lambda: ""):
            t.claude("m", "delete the file")
        self.assertEqual(brain.ask.call_count, 1, events)
        self.assertEqual(events[-1][0], "exit")
        self.assertTrue(events[-1][1]["ok"])


class OpenFastPath(unittest.TestCase):
    def test_not_installed_app_is_not_announced(self):
        said = []
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.text = "open paint"
        t.stopped = False
        t.said = ""
        t.d = mock.Mock(overlay_until=0.0, last_app="", last_task_end=0)
        t.answer_pending = lambda t0: False
        fp = ("Opening Paint", [{"do": "open", "target": "paint"}])
        with mock.patch.object(nimbusd, "fast_path", return_value=fp), \
                mock.patch.object(nimbusd, "open_command", side_effect=ValueError("Paint isn't installed.")), \
                mock.patch.object(nimbusd, "emit", lambda ev, d=None: said.append((ev, d))):
            t.go("m")
        self.assertNotIn(("say", "Opening Paint"), said)
        self.assertIn(("say", "Paint isn't installed."), said)

    def test_clear_drawing_only_when_something_is_drawn(self):
        for until, expect in ((0.0, False), (time.time() + 99, True)):
            t = nimbusd.Task.__new__(nimbusd.Task)
            t.text = "open notepad"
            t.stopped = False
            t.said = ""
            t.n = 0
            t.d = mock.Mock(overlay_until=until, last_app="", last_task_end=0, overlay=["x"])
            t.answer_pending = lambda t0: False
            t.windows = lambda: []
            seen = []
            t.run_actions = lambda acts, w: (seen.extend(acts), [])[1]
            fp = ("Opening notepad", [{"do": "open", "target": "notepad"}])
            with mock.patch.object(nimbusd, "fast_path", return_value=fp), \
                    mock.patch.object(nimbusd, "open_command", return_value="x"), \
                    mock.patch.object(nimbusd, "emit", lambda ev, d=None: None):
                t.go("m")
            self.assertEqual(any(a.get("do") == "clear_drawing" for a in seen), expect)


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
