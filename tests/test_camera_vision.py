import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from camera import config, consent, enroll, vision
from camera.errors import CameraError
from camera.fakes import synthetic_frame
from camera.vision import Endpoint, Vision
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

LOCAL = Endpoint("qwen3.8-27b", "http://192.168.0.62:8090/v1")
CLOUD = Endpoint("gpt-x", "https://api.example.com/v1", "k", cloud=True)


class VisionCase(CamCase):
    def setUp(self):
        super().setUp()
        self.local_calls, self.cloud_calls, self.statuses = [], [], []

        def client(jpeg, prompt, system, ep):
            (self.cloud_calls if ep.cloud else self.local_calls).append((jpeg, prompt, ep))
            return "cloud answer" if ep.cloud else "local answer"
        self.broker = self.make_broker()
        self.vision = Vision(broker=self.broker, status=self.statuses.append, client=client,
                             endpoints=lambda cloud: CLOUD if cloud else LOCAL)
        consent.grant("f")

    def test_default_goes_local_and_never_touches_the_cloud(self):
        lease = self.broker.lease("f", "p")
        self.assertEqual(self.vision.ask(synthetic_frame("face"), "what is this", feature_id="f"), "local answer")
        self.assertEqual((len(self.local_calls), len(self.cloud_calls)), (1, 0))
        self.assertEqual(self.statuses, [])
        self.assertEqual(self.camera_events()[-1]["level"], "local")
        lease.close()

    def test_a_cloud_endpoint_is_refused_when_cloud_is_not_allowed(self):
        v = Vision(broker=self.broker, client=lambda *a: self.cloud_calls.append(a) or "x", endpoints=lambda cloud: CLOUD)
        with self.assertRaises(CameraError):
            v.ask(synthetic_frame(), "q", feature_id="f")
        self.assertEqual(self.cloud_calls, [])

    def test_cloud_when_allowed_flags_the_lease_and_says_so_every_time(self):
        consent.set_cloud("f", True, {"model": "gpt-x", "host": "api.example.com"})
        lease = self.broker.lease("f", "p")
        for n in (1, 2):
            self.assertEqual(self.vision.ask(synthetic_frame(), "q", feature_id="f"), "cloud answer")
            self.assertEqual(len(self.statuses), n)
        self.assertEqual(self.statuses[0], "Sending this frame to gpt-x on api.example.com")
        self.assertEqual(self.camera_events()[-1]["level"], "cloud")
        self.assertEqual(len(self.local_calls), 0)
        lease.close()
        self.assertEqual(self.camera_events()[-1]["level"], "off")

    def test_the_indicator_turns_amber_before_the_frame_leaves(self):
        consent.set_cloud("f", True, ("gpt-x", "api.example.com"))
        self.broker.lease("f", "p")
        order = []
        self.vision._client = lambda jpeg, prompt, system, ep: order.append(("send", self.camera_events()[-1]["level"])) or "x"
        self.vision.ask(synthetic_frame(), "q", feature_id="f")
        self.assertEqual(order, [("send", "cloud")])

    def test_revoking_cloud_while_a_lease_is_live_turns_it_back_to_local(self):
        consent.set_cloud("f", True, ("gpt-x", "api.example.com"))
        self.broker.lease("f", "p")
        self.vision.ask(synthetic_frame(), "q", feature_id="f")
        consent.set_cloud("f", False)
        self.assertEqual(self.camera_events()[-1]["level"], "local")

    def test_no_model_running_is_a_clear_error(self):
        v = Vision(broker=self.broker, endpoints=lambda cloud: None)
        with self.assertRaisesRegex(CameraError, "no local vision model"):
            v.ask(synthetic_frame(), "q", feature_id="f")

    def test_jpeg_is_in_memory_small_and_valid(self):
        big = np.full((2000, 3000, 3), 90, np.uint8)
        data = vision.encode_jpeg(big)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        import io
        from PIL import Image
        self.assertLessEqual(max(Image.open(io.BytesIO(data)).size), 1024)

    def test_ocr_falls_back_to_the_vision_model(self):
        with mock.patch.object(vision.shutil, "which", return_value=None):
            self.assertEqual(self.vision.ocr(synthetic_frame("text"), feature_id="f"), "local answer")
        self.assertEqual(self.local_calls[0][1], vision.OCR_PROMPT)

    def test_landmarks_need_mediapipe_and_say_how_to_get_it(self):
        with mock.patch.dict("sys.modules", {"mediapipe": None}):
            for fn in (self.vision.hands, self.vision.face, self.vision.pose):
                with self.assertRaisesRegex(CameraError, "pip install mediapipe"):
                    fn(synthetic_frame("hand"))

    def test_default_endpoints_come_from_the_daemons_own_provider_list(self):
        import types
        d = types.SimpleNamespace(load_config=lambda: {}, providers=lambda cfg: [
            {"id": "a", "url": "https://api.example.com/v1", "model": "big", "vision": True, "key": "k"},
            {"id": "b", "url": "http://192.168.0.62:8090/v1", "model": "qwen", "vision": True},
            {"id": "c", "url": "http://127.0.0.1:1/v1", "model": "text-only", "vision": False}])
        with mock.patch.dict("sys.modules", {"nimbusd": d}):
            self.assertEqual(vision.default_endpoints(False).model, "qwen")
            self.assertEqual(vision.default_endpoints(True).model, "big")
        with mock.patch.dict("sys.modules", {"nimbusd": None, "__main__": types.SimpleNamespace()}):
            self.assertIsNone(vision.default_endpoints(False))


class Misc(CamCase):
    def test_config_defaults_and_bad_values(self):
        self.assertEqual(config.load()["width"], 640)
        Path(os.environ["NIMBUS_CAMERA_CONFIG"]).write_text(json.dumps(
            {"width": 1280, "max_fps": 60, "ttl_s": -1, "device": "v4l2:2", "features": {"x": True}, "enabled": ["x"]}), encoding="utf-8")
        cfg = config.load()
        self.assertEqual((cfg["width"], cfg["max_fps"], cfg["ttl_s"], cfg["device"]), (1280, 15, 2.0, "v4l2:2"))
        self.assertNotIn("features", cfg)
        Path(os.environ["NIMBUS_CAMERA_CONFIG"]).write_text("{bad", encoding="utf-8")
        self.assertEqual(config.load()["max_fps"], 15)

    def test_no_config_option_can_grant_a_feature(self):
        Path(os.environ["NIMBUS_CAMERA_CONFIG"]).write_text(json.dumps({"grant": ["a"], "enabled": True, "a": True}), encoding="utf-8")
        config.load()
        self.assertFalse(consent.is_granted("a"))

    def test_enrolment_is_a_stub(self):
        for fn in (enroll.enroll, enroll.forget):
            with self.assertRaises(NotImplementedError):
                fn()
        with self.assertRaises(NotImplementedError):
            enroll.is_enrolled_user(None)


if __name__ == "__main__":
    unittest.main()


class LocalHostRule(unittest.TestCase):
    def test_lookalike_public_names_are_cloud(self):
        for h in ("10.example.com", "192.168.evil.net", "127.attacker.org", "172.16.example.com", "", "api.openai.com", "8.8.8.8"):
            with self.subTest(h=h):
                self.assertFalse(vision._is_local_host(h))

    def test_real_local_hosts_are_local(self):
        for h in ("localhost", "127.0.0.1", "::1", "10.1.2.3", "192.168.0.62", "172.20.0.5", "ai.home", "box.lan", "myserver"):
            with self.subTest(h=h):
                self.assertTrue(vision._is_local_host(h))
