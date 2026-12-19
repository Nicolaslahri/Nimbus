"""Fast-path failure continuity, redundant-step suppression and fewer questions (theme T12)."""
import os
import sys
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import nimbusd  # noqa: E402
import quick  # noqa: E402


def make_task(text="", url="https://www.youtube.com/"):
    d = MagicMock()
    d.bridge.up, d.bridge.has_window = True, True
    d.bridge.call.side_effect = lambda op, **kw: {"url": url} if op == "state" else {}
    d.pending = None
    d.overlay_until = 0
    d.region_engine.return_value.handle_text.return_value = False  # circle-ask: not a region request
    t = nimbusd.Task(d, text, False)
    return t, d


class SamePage(unittest.TestCase):
    def test_equal_ignoring_decoration(self):
        self.assertEqual(nimbusd.norm_url("https://www.youtube.com/"), nimbusd.norm_url("https://youtube.com"))
        self.assertNotEqual(nimbusd.norm_url("https://www.youtube.com/watch?v=1"), nimbusd.norm_url("https://www.youtube.com/"))


class HomePage(unittest.TestCase):
    def test_home_page_is_one_navigate(self):
        for phrase in ("go to youtube home page", "open youtube homepage", "go to the youtube home"):
            fp = nimbusd.fast_path(phrase, Mock(up=True))
            self.assertIsNotNone(fp, phrase)
            self.assertEqual(len(fp[1]), 1)
            self.assertEqual(fp[1][0]["do"], "web_go")
            self.assertEqual(fp[1][0]["url"], "https://www.youtube.com")


class NoOps(unittest.TestCase):
    def test_open_youtube_on_youtube_tab_navigates_nowhere(self):
        t, d = make_task("open youtube")
        with patch.object(nimbusd.Task, "browser_window_here", return_value=None):
            r = t.act({"do": "web_go", "url": "https://www.youtube.com", "new_tab": True}, [])
        self.assertIn("already", r)
        self.assertFalse([c for c in d.bridge.call.call_args_list if c.args[0] == "navigate"])

    def test_new_tab_asked_still_navigates(self):
        t, d = make_task("open youtube in a new tab")
        with patch.object(nimbusd.Task, "browser_window_here", return_value=None), \
                patch.object(nimbusd.Task, "raise_browser"):
            t.act({"do": "web_go", "url": "https://www.youtube.com", "new_tab": True}, [])
        self.assertTrue([c for c in d.bridge.call.call_args_list if c.args[0] == "navigate"])

    def test_focus_on_focused_window_not_dispatched(self):
        t, d = make_task("pause")
        win = [{"id": "0x1", "focused": True}]
        with patch.object(nimbusd, "emit"), patch.object(nimbusd, "dispatch") as disp:
            res = t.run_actions([{"do": "focus", "window": "0x1"}], win)
        self.assertEqual(res, [])
        disp.assert_not_called()

    def test_focus_on_other_window_runs(self):
        t, d = make_task("pause")
        win = [{"id": "0x1", "focused": False}]
        with patch.object(nimbusd, "emit"), patch.object(nimbusd, "dispatch") as disp, \
                patch.object(nimbusd.Task, "wait_window"):
            res = t.run_actions([{"do": "focus", "window": "0x1"}], win)
        self.assertEqual(len(res), 1)
        disp.assert_called()


class Continuity(unittest.TestCase):
    def _go(self, text, paused):
        t, d = make_task(text)
        d.take_brain = Mock()
        d.offline_gate = Mock(return_value=False)  # online: the offline gate lets the request through
        d.last_app, d.last_task_end = "", 0
        t.paused = list(paused)
        fail = [{"do": "web_go", "url": "https://x"}]
        with patch.object(nimbusd, "fast_path", return_value=("ok", fail)), patch.object(nimbusd, "emit"), \
                patch.object(nimbusd.Task, "run_actions", return_value=["Open x: FAILED boom"]), \
                patch.object(nimbusd.Task, "claude") as cl, patch.object(nimbusd, "resume_players") as rp:
            t.go("m")
        return cl, rp

    def test_failure_passes_prior_steps(self):
        cl, _ = self._go("play something", [])
        self.assertEqual(cl.call_args.kwargs["prior"], ["Open x: FAILED boom"])

    def test_deictic_fallback_resumes_media(self):
        _, rp = self._go("pause this video", ["bus1"])
        rp.assert_called_once_with(["bus1"])

    def test_non_deictic_keeps_quiet(self):
        _, rp = self._go("play lo-fi on youtube", ["bus1"])
        rp.assert_not_called()

    def test_second_model_call_has_last_actions(self):
        t, d = make_task("do it")
        brain = MagicMock()
        brain.ask.return_value = {"actions": [], "done": True}
        d.take_brain.return_value = brain
        d.cfg = {"max_turns": 1}
        d.history, d.overlay, d.overlay_until = [], [], 0
        with patch.object(nimbusd.Task, "follow_monitor", return_value=None), \
                patch.object(nimbusd.Task, "windows", return_value=[]), \
                patch.object(nimbusd.Task, "page_note", return_value=None), \
                patch.object(nimbusd.Task, "other_monitors", return_value=[]), \
                patch.object(nimbusd, "hypr", return_value={"x": 1, "y": 1}), \
                patch.object(nimbusd, "emit") as em, patch.object(nimbusd.memory, "for_model", return_value=""), \
                patch.object(nimbusd.threading, "Thread", return_value=Mock(join=Mock(return_value="img"))), \
                patch.object(nimbusd, "DESKTOP_NOTES", ""):
            t.screen = MagicMock()
            t.screen.to_image.return_value = [1, 1]
            t.screen.shot.return_value = "img"
            t.screen.shot_ex.return_value = ("img", {})
            d.last_app = ""
            t.claude("m", "do it", prior=["Open x: FAILED boom"])
        import json
        self.assertTrue(brain.ask.call_args, f"never asked: {em.call_args_list}")
        note = json.loads(brain.ask.call_args[0][0][1]["text"])
        self.assertEqual(note["last_actions"], ["Open x: FAILED boom"])
        self.assertIn("do not redo", note["continuing"])


class Weather(unittest.TestCase):
    def setUp(self):
        quick._place_cache.clear()

    def test_saved_city_no_question(self):
        with patch.object(quick.memory, "slot", return_value="Noida"), \
                patch.object(quick, "get_json", return_value={"results": [{"name": "Noida", "latitude": 28.5, "longitude": 77.3}]}), \
                patch.object(quick, "_PLACES", os.devnull):
            self.assertEqual(quick.place_of("")["name"], "Noida")

    def test_ip_geolocation_answers_and_stores(self):
        calls = []

        def gj(url, timeout=6):
            if "ipapi" in url:
                return {"city": "Noida", "latitude": 28.5, "longitude": 77.3}
            raise OSError("geocoder down")
        with patch.object(quick.memory, "slot", return_value=""), patch.object(quick, "_config", return_value={}), \
                patch.object(quick.memory, "set_slot", side_effect=lambda k, v: calls.append((k, v))), \
                patch.object(quick, "get_json", side_effect=gj):
            p = quick.place_of("")
        self.assertEqual(p["name"], "Noida")
        self.assertEqual(calls, [("weather_place", "Noida")])

    def test_asks_only_when_everything_fails(self):
        with patch.object(quick.memory, "slot", return_value=""), patch.object(quick, "_config", return_value={}), \
                patch.object(quick, "get_json", side_effect=OSError("offline")):
            with self.assertRaises(quick.NeedInfo):
                quick.place_of("")


if __name__ == "__main__":
    unittest.main()
