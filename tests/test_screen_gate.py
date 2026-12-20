import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test-screen-gate.log"))

import nimbusd  # noqa: E402
import screen_gate  # noqa: E402


class NeedsScreen(unittest.TestCase):
    def test_system_state_needs_no_picture_on_first_turn(self):
        for t in ("what's my volume", "set the volume to 30", "turn the brightness up", "what's my battery",
                  "turn bluetooth off", "mute", "set a timer for 5 minutes", "connect to wifi"):
            self.assertFalse(screen_gate.needs_screen(t, 0, []), t)

    def test_screen_requests_keep_the_picture(self):
        for t in ("what's on my screen", "click the blue button", "open firefox", "show me where the clock is",
                  "turn the volume down on this video", "reply to this email", "mute this tab", "scroll down"):
            self.assertTrue(screen_gate.needs_screen(t, 0, []), t)

    def test_follow_up_turn_after_non_visual_steps_skips(self):
        self.assertFalse(screen_gate.needs_screen("set the volume to 30", 1, ["Volume 30%: ok"]))

    def test_follow_up_after_failure_or_unknown_results_looks(self):
        self.assertTrue(screen_gate.needs_screen("set the volume to 30", 1, ["Volume 30%: FAILED boom"]))
        self.assertTrue(screen_gate.needs_screen("set the volume to 30", 1, []))
        self.assertTrue(screen_gate.needs_screen("set the volume to 30", 1, ["Open firefox: ok"]))

    def test_unsure_means_look(self):
        self.assertTrue(screen_gate.needs_screen("do the thing", 0, []))
        self.assertTrue(screen_gate.needs_screen("", 0, []))

    def test_gate_is_microseconds(self):
        t = time.perf_counter()
        for _ in range(2000):
            screen_gate.needs_screen("what's my volume", 0, [])
        self.assertLess((time.perf_counter() - t) / 2000, 0.0005)


class DrawLabel(unittest.TestCase):
    def test_never_empty_or_blank_quotes(self):
        cases = [
            {"do": "draw", "at": {"text": "clock"}},
            {"do": "draw", "shapes": [{"shape": "circle", "at": {"text": "clock"}}]},
            {"do": "draw", "shape": "circle", "at": {"px": [1, 2]}},
            {"do": "draw"}, {"do": "draw", "shape": "text"}, {"do": "draw", "shape": "text", "text": ""},
            {"do": "draw", "shapes": []}, {"do": "draw", "shapes": [{"shape": "arrow"}, {"shape": "text", "text": "Here"}]},
            {"do": "draw", "shape": "weird"},
        ]
        for a in cases:
            lab = screen_gate.draw_label(a)
            self.assertTrue(lab.strip(), a)
            self.assertNotIn("“”", lab, a)

    def test_good_labels(self):
        self.assertEqual(screen_gate.draw_label({"do": "draw", "shape": "text", "text": "Hi"}), "Draw “Hi”")
        self.assertEqual(screen_gate.draw_label({"do": "draw", "shape": "circle", "at": {"text": "clock"}}), "Circle clock")
        self.assertEqual(screen_gate.draw_label({"do": "draw", "shape": "circle", "label": "clock", "at": {"px": [1, 1]}}), "Circle clock")
        self.assertEqual(screen_gate.draw_label({"do": "draw", "shapes": [
            {"shape": "arrow", "at": {"text": "Save"}}, {"shape": "text", "text": "x"}]}), "Point at Save +1")
        self.assertEqual(screen_gate.draw_label({"do": "draw", "at": {"text": "clock"}}), "Write near clock")

    def test_task_label_uses_it(self):
        t = nimbusd.Task.__new__(nimbusd.Task)
        self.assertEqual(t.label({"do": "draw", "at": {"text": "clock"}}), "Write near clock")
        self.assertEqual(t.label({"do": "clear_drawing"}), "Clear drawing")


class SilentClear(unittest.TestCase):
    def test_clears_only_when_open(self):
        d = SimpleNamespace(overlay_until=0.0, overlay=[], draw=mock.Mock())
        self.assertFalse(screen_gate.silent_clear(d))
        d.draw.clear.assert_not_called()
        d.overlay_until, d.overlay = time.time() + 100, ["x"]
        self.assertTrue(screen_gate.silent_clear(d))
        d.draw.clear.assert_called_once_with({})
        self.assertEqual((d.overlay_until, d.overlay), (0.0, []))


class GoWithoutClearStep(unittest.TestCase):
    """Task.go for an instant 'open' command emits no 'Clear drawing' step and clears silently."""

    def run_go(self, text, overlay):
        events = []
        d = SimpleNamespace(
            bridge=SimpleNamespace(up=False), overlay_until=(time.time() + 100) if overlay else 0.0, overlay=[],
            draw=mock.Mock(), last_app="", last_task_end=0, pending=None, history=[], cfg={"max_turns": 1},
            screen=SimpleNamespace(name="eDP-1", x=0, y=0, w=1920, h=1080, k=1.0, iw=1920, ih=1080, split=False,
                                   shot_ex=lambda keep=None: ("JPEG", {})),
            region_engine=lambda: SimpleNamespace(handle_text=lambda text: False), offline_gate=lambda t, fp: False)
        d.draw.open.return_value = False
        d.draw.context.return_value = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data=None: events.append((ev, data))), \
                mock.patch.object(nimbusd.Task, "windows", lambda self: []), \
                mock.patch.object(nimbusd.Task, "act", lambda self, a, w: "ok"), \
                mock.patch.object(nimbusd, "screen_ctx", lambda b: nimbusd.ScreenCtx()), \
                mock.patch.object(nimbusd, "FLY", 0, create=True):
            t = nimbusd.Task(d, text, True)
            t.go("sonnet")
        return events, d

    def test_no_visible_clear_step(self):
        for overlay in (False, True):
            events, d = self.run_go("go to wikipedia.org", overlay)
            labels = [x[1]["label"] for x in events if x[0] == "step"]
            self.assertTrue(labels, events)
            self.assertFalse(any("Clear" in l for l in labels), labels)
            self.assertEqual(d.draw.clear.called, overlay)


if __name__ == "__main__":
    unittest.main()


class ClaudeGate(unittest.TestCase):
    """Task.claude: a system-state request sends the note alone and never touches the screen capture."""

    def run_claude(self, text):
        shots, sent = [], []

        class Brain:
            def ask(self, content, on_action=None):
                sent.append(content)
                return {"done": True, "say": "ok"}

            def close(self):
                pass

        screen = SimpleNamespace(name="eDP-1", x=0, y=0, w=1920, h=1080, k=1.0, iw=1920, ih=1080, split=False,
                                 shot=lambda: shots.append(1) or "JPEG",
                                 shot_ex=lambda keep=None: (shots.append(1) or "JPEG", {}), to_image=lambda x, y: (x, y))
        d = SimpleNamespace(bridge=SimpleNamespace(up=False), overlay_until=0.0, overlay=[], draw=mock.Mock(),
                            screen=screen, history=[], cfg={"max_turns": 1}, take_brain=lambda m: Brain(), release_brain=lambda b, m: None,
                            last_app="", last_task_end=0, pending=None)
        d.draw.open.return_value = False
        events = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data=None: events.append((ev, data))), \
                mock.patch.object(nimbusd.Task, "windows", lambda self: []), \
                mock.patch.object(nimbusd.Task, "follow_monitor", lambda self, turn: None), \
                mock.patch.object(nimbusd.Task, "other_monitors", lambda self: []), \
                mock.patch.object(nimbusd.Task, "page_note", lambda self, w: None), \
                mock.patch.object(nimbusd, "hypr", lambda *a, **k: {"x": 0, "y": 0}):
            t = nimbusd.Task(d, text, True)
            t.claude("sonnet", text)
        return shots, sent, events

    def test_volume_question_takes_no_screenshot(self):
        shots, sent, events = self.run_claude("what's my volume")
        self.assertEqual(shots, [])
        self.assertEqual([c["type"] for c in sent[0]], ["text"])
        self.assertNotIn("screenshot", [e[0] for e in events])
        self.assertEqual([bool(e[1]["shot"].get("skipped")) for e in events if e[0] == "think"], [True])

    def test_screen_request_takes_one_screenshot(self):
        shots, sent, events = self.run_claude("what's on my screen")
        self.assertEqual(len(shots), 1)
        self.assertEqual([c["type"] for c in sent[0]], ["image", "text"])
        self.assertEqual([bool(e[1]["shot"].get("sent")) for e in events if e[0] == "think"], [True])
