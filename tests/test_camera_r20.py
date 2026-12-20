import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
import sys
import threading
import time
import types
import unittest
from unittest import mock

from camera import config, consent, devices, kill, live, settings_api
from camera import features as feat
from camera.errors import CameraError
from camera.features import FeatureSpec, Result
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E402
from camera_testkit import CamCase


class WinCap:
    """A fake cv2.VideoCapture. `behaviour[(backend, idx)]`: "frame" | "blank" (opens, never returns a frame) | "hang"
    (read blocks until released) | "closed" (does not open)."""
    behaviour: dict = {}
    log: list = []

    def __init__(self, idx, backend):
        self.idx = idx
        self.backend = {1400: "msmf", 700: "dshow"}[backend]
        self.mode = WinCap.behaviour.get((self.backend, idx), "closed")
        self.released = threading.Event()
        WinCap.log.append(self)

    def isOpened(self):
        return self.mode != "closed"

    def set(self, *_):
        return True

    def read(self):
        if self.mode == "frame":
            return True, types.SimpleNamespace(size=640 * 480 * 3)
        if self.mode == "hang":
            self.released.wait(1.0)
        return False, None

    def release(self):
        self.released.set()


def win_cv2(behaviour):
    WinCap.behaviour, WinCap.log = behaviour, []
    return types.SimpleNamespace(VideoCapture=WinCap, CAP_MSMF=1400, CAP_DSHOW=700, CAP_PROP_FRAME_WIDTH=3,
                                 CAP_PROP_FRAME_HEIGHT=4, CAP_PROP_FPS=5, CAP_PROP_BUFFERSIZE=38)


class WindowsAutoPick(CamCase):
    """Laptop 2026-12: index 0 opens but never returns a frame (MSMF and DSHOW), index 1 works."""

    def go(self, behaviour, device_id=None):
        with mock.patch.dict(sys.modules, {"cv2": win_cv2(behaviour)}), mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(devices, "FRAME_TIMEOUT_S", 0.25):
            return devices.open_device(device_id)

    def test_skips_a_camera_that_opens_but_gives_no_frame(self):
        cap = self.go({("msmf", 0): "blank", ("dshow", 0): "blank", ("msmf", 1): "frame", ("dshow", 1): "frame"})
        self.assertIsNotNone(cap.read())
        opened = [(c.backend, c.idx) for c in WinCap.log if c.mode != "closed"]
        self.assertEqual(opened[0], ("msmf", 0))      # msmf:0 was tried first ...
        self.assertEqual(opened[-1], ("msmf", 1))     # ... and msmf:1 was kept
        self.assertTrue(WinCap.log[0].released.is_set())   # the dead one is let go
        self.assertEqual(config.load()["device_auto"], "msmf:1")   # remembered in the camera config
        self.assertIsNone(config.load()["device"])                  # the user's own choice is untouched

    def test_remembered_device_is_tried_first_and_needs_no_search(self):
        config.set_option("device_auto", "dshow:2")
        self.go({("dshow", 2): "frame", ("msmf", 0): "blank"})
        self.assertEqual([(c.backend, c.idx) for c in WinCap.log], [("dshow", 2)])

    def test_remembered_device_that_went_away_falls_back_to_the_search(self):
        config.set_option("device_auto", "dshow:2")
        self.go({("dshow", 2): "closed", ("msmf", 1): "frame"})
        self.assertEqual(config.load()["device_auto"], "msmf:1")

    def test_a_hanging_driver_costs_one_timeout_not_a_hang(self):
        t0 = time.monotonic()
        cap = self.go({("msmf", 0): "hang", ("msmf", 1): "frame"})
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIsNotNone(cap.read())
        self.assertTrue(WinCap.log[0].released.wait(3))     # the abandoned one is released when its read returns

    def test_no_candidate_gives_a_picture(self):
        with mock.patch.object(devices, "SEARCH_BUDGET_S", 0.6):
            with self.assertRaisesRegex(CameraError, "no camera returned a picture"):
                self.go({(b, i): "blank" for b in ("msmf", "dshow") for i in range(6)})

    def test_a_chosen_device_is_opened_as_is(self):
        self.go({("msmf", 0): "blank"}, device_id="msmf:0")
        self.assertEqual([(c.backend, c.idx) for c in WinCap.log], [("msmf", 0)])   # no search, no probing

    def test_linux_still_takes_the_first_listed_camera(self):
        with mock.patch.dict(sys.modules, {"cv2": win_cv2({})}), mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(devices, "list_devices", return_value=[devices.Device("v4l2:0", "c", "v4l2", "/dev/video0")]), \
                mock.patch.object(devices, "_pick_windows") as pick:
            cv2 = sys.modules["cv2"]
            cv2.CAP_V4L2 = 200
            cv2.VideoCapture = lambda path, backend: types.SimpleNamespace(
                isOpened=lambda: True, set=lambda *a: True, release=lambda: None, read=lambda: (True, 1), path=path)
            cap = devices.open_device()
        pick.assert_not_called()
        self.assertEqual(cap._cap.path, "/dev/video0")


class KillSource(CamCase):
    def setUp(self):
        super().setUp()
        self.t = [100.0]
        p = mock.patch.object(settings_api, "_now", lambda: self.t[0]); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(feat, "discover", return_value=[]); p.start(); self.addCleanup(p.stop)
        settings_api._last_clear = -1e9

    def test_each_control_is_recorded(self):
        for src in settings_api.KILL_SOURCES:
            kill.clear(confirmed=True); self.t[0] += 5
            self.assertTrue(settings_api.handle({"op": "kill", "source": src})["killed"])
            self.assertEqual(consent.hard_off_info()["by"], "settings:" + src)

    def test_unknown_or_missing_source_is_plain_settings(self):
        settings_api.handle({"op": "kill", "source": "../../x"})
        self.assertEqual(consent.hard_off_info()["by"], "settings")

    def test_kill_right_after_turning_back_on_is_ignored(self):
        settings_api.handle({"op": "kill", "source": "camera-page"})
        self.assertFalse(settings_api.handle({"op": "clear", "confirmed": True})["killed"])
        st = settings_api.handle({"op": "kill", "source": "camera-page"})   # the second click of a double click
        self.assertFalse(st["killed"])
        self.assertIn("Ignored", st["error"])
        self.t[0] += 2.0
        self.assertTrue(settings_api.handle({"op": "kill", "source": "camera-page"})["killed"])

    def test_the_phrase_is_never_delayed(self):
        settings_api.handle({"op": "kill"}); settings_api.handle({"op": "clear", "confirmed": True})
        kill.trip("phrase")
        self.assertTrue(kill.is_tripped())
        self.assertEqual(consent.hard_off_info()["by"], "phrase")

    def test_every_qml_sender_is_guarded_and_names_itself(self):
        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        for rel, src in (("shell/ui/CameraPage.qml", "camera-page"), ("shell/AssistantPanel.qml", "assistant-panel"),
                         ("shell/CameraCard.qml", "island-card"), ("shell/CameraLedger.qml", "ledger-card")):
            text = open(_os.path.join(root, rel), encoding="utf-8").read()
            lines = [i for i, l in enumerate(text.splitlines()) if 'op: "kill"' in l and "toClient" in l or 'op: "kill"' in l and "root.camera" in l]
            self.assertEqual(len(lines), 1, rel)
            ln = text.splitlines()[lines[0]]
            self.assertIn("if (armed)", ln, rel)
            self.assertIn(f'source: "{src}"', ln, rel)
            block = "\n".join(text.splitlines()[max(0, lines[0] - 8):lines[0] + 1])
            self.assertIn("guarded: true", block, rel)


class LateStartFailure(CamCase):
    def setUp(self):
        super().setUp()
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        self.gate = threading.Event()
        self.outcome = (False, "")

        def run(ctx, text):
            self.gate.wait(5)
            return Result(ok=self.outcome[0], text=self.outcome[1])
        feat.register_feature(FeatureSpec(id="gesture-keys", title="Gestures", icon="x", default_fps=1, phrases=[],
                                          needs_vision=False, cloud_capable=False, run=run, description="d"))
        for p in (mock.patch.object(feat, "discover", return_value=[]), mock.patch.object(live, "START_WAIT_S", 0.2),
                  mock.patch.object(live, "running", lambda fid: False)):
            p.start(); self.addCleanup(p.stop)
        consent.grant("gesture-keys")
        self.pushed = []
        settings_api.set_notifier(self.pushed.append)
        self.addCleanup(settings_api.set_notifier, None)
        settings_api._last_error = ""
        self.addCleanup(setattr, settings_api, "_last_error", "")
        live.set_result_sink(settings_api.report_start_result)

    def test_slow_start_says_so_then_reports_the_failure_to_the_page(self):
        st = settings_api.handle({"op": "start", "feature": "gesture-keys"})
        self.assertIn("Still starting", st["error"])             # not silent
        self.outcome = (False, "The camera is not available: no camera returned a picture.")
        self.gate.set()
        for _ in range(50):
            if self.pushed:
                break
            time.sleep(0.05)
        self.assertTrue(self.pushed)
        self.assertIn("no camera returned a picture", self.pushed[-1]["error"])
        self.assertIn("no camera returned a picture", settings_api.handle({"op": "state"})["error"])
        self.outcome = (True, "off")
        self.assertEqual(settings_api.handle({"op": "stop", "feature": "gesture-keys"})["error"], "")   # the next action clears it

    def test_slow_start_that_works_clears_the_notice(self):
        settings_api.handle({"op": "start", "feature": "gesture-keys"})
        self.outcome = (True, "on")
        self.gate.set()
        for _ in range(50):
            if self.pushed:
                break
            time.sleep(0.05)
        self.assertEqual(self.pushed[-1]["error"], "")

    def test_fast_failure_is_returned_straight_away(self):
        self.outcome = (False, "Gestures could not start: no camera.")
        self.gate.set()
        st = settings_api.handle({"op": "start", "feature": "gesture-keys"})
        self.assertEqual(st["error"], "Gestures could not start: no camera.")


if __name__ == "__main__":
    unittest.main()
