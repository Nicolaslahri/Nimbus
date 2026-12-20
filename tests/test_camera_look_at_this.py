"""Look at this: phrases, consent, snapshot capture, privacy and the card. Fake capture and synthetic frames only;
no real camera, no real model."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import os
import re
import sys
import threading
import time
import unittest

import numpy as np

from camera import consent, kill, router
from camera import features as feat
from camera.broker import CameraBroker
from camera.fakes import FakeCapture, synthetic_frame
from camera.features import look_at_this as lat
from camera.vision import Endpoint, Vision
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

LOCAL = Endpoint("qwen3.8-27b", "http://192.168.0.62:8090/v1")
CLOUD = Endpoint("gpt-x", "https://api.example.com/v1", "k", cloud=True)
ID = "look-at-this"


def blur(img, k):
    """Box blur with numpy (k passes of a 3x3 mean): more passes, less sharp."""
    a = img.astype(np.float32)
    for _ in range(k):
        p = np.pad(a, ((1, 1), (1, 1), (0, 0)), mode="edge")
        a = sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3)) / 9.0
    return a.astype(np.uint8)


def textured(w=320, h=240):
    """Fine checkerboard: lots of edges for the sharpness measure."""
    yy, xx = np.mgrid[0:h, 0:w]
    v = (((xx // 3) + (yy // 3)) % 2 * 200 + 20).astype(np.uint8)
    return np.stack([v, v, v], axis=2)


class SpyVision:
    """Records every call (with the pixels, because the tests need to see which frame was chosen)."""

    def __init__(self, answer="a red mug", ocr="BEST BEFORE 2024"):
        self.answer, self.ocr_text = answer, ocr
        self.asks, self.ocrs = [], []

    def ask(self, image, prompt, system=None, *, feature_id):
        self.asks.append({"image": image, "prompt": prompt, "system": system, "feature_id": feature_id})
        return self.answer(prompt) if callable(self.answer) else self.answer

    def ocr(self, image, *, feature_id="ocr"):
        self.ocrs.append({"image": image, "feature_id": feature_id})
        return self.ocr_text


class LookCase(CamCase):
    def setUp(self):
        super().setUp()
        self.cards, self.said, self.statuses = [], [], []
        self.order = []

        def emit(ev, data):
            self.order.append((ev, data))
            {"card": self.cards, "say": self.said, "status": self.statuses}.get(ev, []).append(data)
        self.emit = emit
        saved = dict(router._env)
        saved_reg = dict(feat.registry)
        saved_fps = lat.FPS
        router._env.update(emit=emit, confirm=None, broker=None, vision=None)
        self.addCleanup(router._env.update, saved)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved_reg)))
        self.addCleanup(setattr, lat, "FPS", saved_fps)
        feat.registry.clear()
        feat.register_feature(lat.SPEC)
        self.vision = SpyVision()
        router._env["vision"] = self.vision
        self.caps = []
        self.lease_calls = []

    def broker_with(self, frames, speed=True, **kw):
        """A threaded broker on the real clock (the capture thread paces itself) over a fake capture."""
        if speed:
            lat.FPS = 15.0   # keep the tests quick; one test checks the real 2 fps request

        def factory(w, h, fps):
            self.factory_calls += 1
            cap = FakeCapture(frames)
            self.caps.append(cap)
            return cap
        b = CameraBroker(capture_factory=factory, clock=time.monotonic, emit=self.emit, threaded=True, **kw)
        self.addCleanup(b.shutdown)
        real = b.lease

        def spy(*a, **k):
            self.lease_calls.append((a, k))
            return real(*a, **k)
        b.lease = spy
        router._env["broker"] = b
        return b

    def ask(self, text="look at this"):
        done = []
        handled = router.route(text, sync=True, done=done.append)
        return handled, done

    def look_card(self):
        return [c for c in self.cards if c.get("title") == "Look"]


class Phrases(unittest.TestCase):
    POSITIVE = ["look at this", "Look at this!", "what is this", "what's this?", "what am I holding", "read this",
                "what does this say", "is this expired", "what's wrong with this", "what's this error",
                "Nimbus, look at this", "can you read this label", "what is in my hand"]
    NEGATIVE = ["look at my calendar", "look at this week", "look at this file", "what is this week", "read this email",
                "what's this song called", "what am I doing tomorrow", "what does this function return",
                "is this email expired", "look at the weather"]

    def test_positive_phrases(self):
        for p in self.POSITIVE:
            with self.subTest(p=p):
                self.assertTrue(lat.matches(p))

    def test_negative_phrases(self):
        for p in self.NEGATIVE:
            with self.subTest(p=p):
                self.assertFalse(lat.matches(p))

    def test_registry_routes_the_same_way(self):
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        feat.register_feature(lat.SPEC)
        for p in self.POSITIVE:
            self.assertEqual(feat.match_phrase(p)[0].id, ID, p)
        for p in self.NEGATIVE:
            self.assertIsNone(feat.match_phrase(p), p)

    def test_discover_registers_it(self):
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        sys.modules.pop("camera.features.look_at_this", None)   # import cache would skip the register call
        self.addCleanup(sys.modules.__setitem__, "camera.features.look_at_this", lat)
        failed = feat.discover()
        self.assertNotIn("look_at_this", [n for n, _ in failed])
        self.assertIn(ID, feat.registry)


class Sharpness(unittest.TestCase):
    def test_more_blur_means_lower_score(self):
        base = textured()
        scores = [lat.sharpness(blur(base, k)) for k in (0, 1, 2, 4)]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertGreater(scores[0], 5 * scores[-1])

    def test_flat_image_scores_zero_and_tiny_images_do_not_crash(self):
        self.assertEqual(lat.sharpness(np.full((20, 20, 3), 90, np.uint8)), 0.0)
        self.assertEqual(lat.sharpness(np.zeros((2, 2, 3), np.uint8)), 0.0)

    def test_sharpest_of_none_is_none(self):
        self.assertIsNone(lat.sharpest([]))


class Capture(LookCase):
    def test_the_sharp_frame_of_three_is_the_one_sent(self):
        base = textured()
        soft1, sharp, soft2 = blur(base, 3), base, blur(base, 5)
        consent.grant(ID)
        self.broker_with([soft1, sharp, soft2])
        handled, done = self.ask()
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertEqual(len(self.vision.asks), 1)
        self.assertTrue(self.vision.asks[0]["image"] is sharp)

    def test_status_comes_first_and_lease_asks_for_two_fps(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3, speed=False)
        t0 = time.monotonic()
        self.ask()
        self.assertLess(time.monotonic() - t0, 2.5)   # 3 frames at 2 fps, never longer than the 1.5 s window
        self.assertEqual(len(self.lease_calls), 1)
        a, k = self.lease_calls[0]
        self.assertEqual(a[0], ID)
        self.assertEqual(k["fps"], 2.0)
        kinds = [ev for ev, _ in self.order]
        self.assertLess(self.order.index(("status", "Looking")), kinds.index("camera"))

    def test_capture_window_is_capped_when_the_camera_is_slow(self):
        consent.grant(ID)
        self.broker_with([textured()], speed=False)   # one frame, then nothing
        t0 = time.monotonic()
        handled, done = self.ask()
        self.assertLess(time.monotonic() - t0, 2.2)
        self.assertEqual(len(self.vision.asks), 1)    # one frame is enough to answer
        self.assertEqual(done, [True])

    def test_lease_and_device_close_after_the_answer(self):
        consent.grant(ID)
        b = self.broker_with([textured()] * 3)
        self.ask()
        self.assertEqual(b.active_leases(), [])
        self.assertEqual(b.stats()["leases"], 0)
        end = time.monotonic() + 3.0
        while time.monotonic() < end and not self.caps[0].closed:
            time.sleep(0.05)
        self.assertTrue(self.caps[0].closed)
        cams = [d for ev, d in self.order if ev == "camera"]
        self.assertTrue(cams[0]["active"])
        self.assertFalse(cams[-1]["active"])
        self.assertEqual(self.factory_calls, 1)

    def test_lease_is_closed_before_the_model_is_asked_when_local(self):
        consent.grant(ID)
        b = self.broker_with([textured()] * 3)
        seen = []
        self.vision.answer = lambda prompt: (seen.append(b.active_leases()), "a cup")[1]
        self.ask()
        self.assertEqual(seen, [[]])

    def test_no_picture_is_reported_and_the_lease_still_closes(self):
        consent.grant(ID)
        b = self.broker_with([])
        handled, done = self.ask()
        self.assertTrue(handled)
        self.assertEqual(done, [False])
        self.assertEqual(self.vision.asks, [])
        self.assertEqual(b.active_leases(), [])
        self.assertIn("could not get a picture", self.said[-1])

    def test_frames_are_never_written_anywhere(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3)
        before = sorted(os.listdir(self.tmp))
        cwd_before = sorted(os.listdir(os.getcwd()))
        self.ask()
        self.assertEqual(sorted(os.listdir(self.tmp)), before)
        self.assertEqual(sorted(os.listdir(os.getcwd())), cwd_before)
        for c in self.cards:
            self.assertFalse(any(isinstance(v, (np.ndarray, bytes)) for v in c.values()))


class Consent(LookCase):
    def test_no_consent_means_no_capture_and_an_enable_it_card(self):
        b = self.broker_with([textured()] * 3)
        handled, done = self.ask()
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(self.lease_calls, [])
        self.assertEqual(self.vision.asks, [])
        self.assertFalse(b.is_active())
        self.assertIn("Settings", self.cards[-1]["text"])
        self.assertEqual([d for ev, d in self.order if ev == "camera"], [])

    def test_run_itself_also_refuses_without_consent(self):
        b = self.broker_with([textured()] * 3)
        ctx = router.make_context(lat.SPEC)
        res = lat.run(ctx, "look at this")
        self.assertFalse(res.ok)
        self.assertEqual(self.factory_calls, 0)
        self.assertIn("Settings", self.cards[-1]["text"])
        self.assertFalse(b.is_active())

    def test_revoking_consent_stops_the_next_look(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3)
        self.ask()
        self.assertEqual(self.factory_calls, 1)
        consent.revoke(ID)
        self.ask()
        self.assertEqual(self.factory_calls, 1)


class CloudGate(LookCase):
    def make_vision(self):
        self.client_calls = []

        def client(jpeg, prompt, system, ep):
            self.client_calls.append((ep.cloud, jpeg, prompt, system))
            return "a blue box" if ep.cloud else "a red mug"
        b = router._env["broker"]
        v = Vision(broker=b, status=lambda t: self.emit("status", t), client=client,
                   endpoints=lambda cloud: CLOUD if cloud else LOCAL)
        router._env["vision"] = v

    def test_cloud_not_allowed_the_cloud_spy_is_never_called(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3)
        self.make_vision()
        self.ask("what does this say")
        self.assertTrue(self.client_calls)
        self.assertFalse(any(c[0] for c in self.client_calls))
        self.assertNotIn("Sending this frame", " ".join(self.statuses))
        self.assertTrue(all(d["level"] != "cloud" for ev, d in self.order if ev == "camera"))

    def test_cloud_allowed_is_announced_and_the_indicator_turns_amber(self):
        consent.grant(ID)
        consent.set_cloud(ID, True, ack={"model": "gpt-x", "host": "api.example.com"})
        self.broker_with([textured()] * 3)
        self.make_vision()
        self.ask("what is this")
        self.assertEqual([c[0] for c in self.client_calls], [True])
        self.assertTrue(any("Sending this frame to gpt-x on api.example.com" in s for s in self.statuses))
        self.assertIn("cloud", [d["level"] for ev, d in self.order if ev == "camera"])
        self.assertEqual(router._env["broker"].active_leases(), [])   # and it still closes afterwards

    def test_cloud_flag_off_after_it_was_on_goes_local_again(self):
        consent.grant(ID)
        consent.set_cloud(ID, True, ack=("gpt-x", "api.example.com"))
        consent.set_cloud(ID, False)
        self.broker_with([textured()] * 3)
        self.make_vision()
        self.ask()
        self.assertEqual([c[0] for c in self.client_calls], [False])


class Kill(LookCase):
    def test_kill_mid_lease_gives_a_graceful_camera_is_off_reply(self):
        consent.grant(ID)
        frame = textured()

        def slow():
            yield frame
            time.sleep(0.5)       # the camera stalls; the user says "camera off" meanwhile
            yield frame
            yield frame
        b = self.broker_with(slow())
        threading.Timer(0.2, kill.trip).start()
        handled, done = self.ask()
        self.assertTrue(handled)
        self.assertEqual(done, [False])
        self.assertEqual(self.vision.asks, [])
        self.assertEqual(self.vision.ocrs, [])
        self.assertTrue(any("camera is off" in s.lower() for s in self.said))
        self.assertEqual(self.said[-1], "The camera is off.")
        self.assertEqual(b.active_leases(), [])
        self.assertEqual(self.look_card(), [])

    def test_killed_before_the_look_never_opens_the_camera(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3)
        kill.trip()
        self.ask()
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(self.vision.asks, [])
        self.assertTrue(any("off" in s.lower() for s in self.said))

    def test_kill_while_the_model_thinks_discards_the_answer(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3)
        self.vision.answer = lambda prompt: (kill.trip(), "a cup")[1]
        self.ask()
        self.assertEqual(self.said[-1], "The camera is off.")
        self.assertEqual(self.look_card(), [])


class Asking(LookCase):
    def run_look(self, text="look at this", frames=None):
        consent.grant(ID)
        self.broker_with(frames or [textured()] * 3)
        self.ask(text)
        return self.vision.asks[0] if self.vision.asks else None

    def test_system_prompt_forbids_identifying_people(self):
        a = self.run_look()
        self.assertIn("Describe objects and text. Do not identify people.", a["system"])
        self.assertEqual(a["feature_id"], ID)

    def test_the_question_carries_the_brevity_instruction(self):
        a = self.run_look("what's wrong with this")
        self.assertTrue(a["prompt"].startswith("What's wrong with this?"))
        self.assertTrue(a["prompt"].endswith("Answer briefly; say if you cannot tell."))

    def test_expiry_questions_get_todays_date(self):
        a = self.run_look("is this expired")
        self.assertRegex(a["prompt"], r"Today's date is \d{4}-\d{2}-\d{2}\.")
        self.assertNotRegex(self.run_look_again()["prompt"], r"Today's date")

    def run_look_again(self):
        self.vision.asks.clear()
        self.broker_with([textured()] * 3)
        self.ask("what am I holding")
        return self.vision.asks[0]

    def test_vision_receives_a_jpeg_under_1024_px(self):
        consent.grant(ID)
        b = self.broker_with([np.repeat(np.repeat(textured(), 5, axis=0), 5, axis=1)[:1200, :1600]] * 3)
        got = []
        v = Vision(broker=b, client=lambda jpeg, prompt, system, ep: (got.append((jpeg, system)), "a mug")[1],
                   endpoints=lambda cloud: CLOUD if cloud else LOCAL)
        router._env["vision"] = v
        self.ask()
        self.assertEqual(len(got), 1)
        jpeg, system = got[0]
        self.assertEqual(jpeg[:2], b"\xff\xd8")
        from PIL import Image
        w, h = Image.open(io.BytesIO(jpeg)).size
        self.assertLessEqual(max(w, h), 1024)
        self.assertIn("Do not identify people", system)

    def test_reading_questions_run_ocr_first_and_give_both(self):
        for q in ("what does this say", "read this", "what's this error", "can you read this label"):
            with self.subTest(q=q):
                self.cards.clear()
                self.vision.asks.clear()
                self.vision.ocrs.clear()
                self.order.clear()
                a = self.run_look(q)
                self.assertEqual(len(self.vision.ocrs), 1)
                self.assertEqual(len(self.vision.asks), 1)
                text = self.look_card()[-1]["text"]
                self.assertIn("A red mug", text)
                self.assertIn("BEST BEFORE 2024", text)
                self.assertTrue(a["image"] is self.vision.ocrs[0]["image"])
                self.assertLess([ev for ev, _ in self.order].index("status"), [ev for ev, _ in self.order].index("card"))

    def test_other_questions_skip_ocr(self):
        self.run_look("what am I holding")
        self.assertEqual(self.vision.ocrs, [])
        self.assertEqual(len(self.vision.asks), 1)


class Answer(LookCase):
    def run_look(self, answer, text="what is this"):
        consent.grant(ID)
        self.vision.answer = answer
        self.broker_with([textured()] * 3)
        self.ask(text)

    def test_card_shape(self):
        self.run_look("a red mug")
        (card,) = self.look_card()
        self.assertEqual((card["type"], card["icon"], card["tone"], card["title"]), ("info", "visibility", "violet", "Look"))
        self.assertEqual(card["text"], "A red mug")                      # sentence case
        self.assertRegex(card["footer"], r"^Camera used for \d+ s, nothing saved$")
        self.assertNotIn("actions", card)                              # no 'Save this'
        self.assertFalse(any("save" in str(v).lower() for k, v in card.items() if k in ("text", "title", "icon", "actions") and "nothing saved" not in str(v)))
        self.assertEqual(self.said[-1], "A red mug")

    def test_uncertainty_is_preserved(self):
        self.run_look("I am not sure; it looks like a small metal part, but the picture is blurry.")
        self.assertIn("not sure", self.look_card()[0]["text"])

    def test_an_empty_answer_is_never_invented(self):
        self.run_look("   ")
        t = self.look_card()[0]["text"]
        self.assertIn("not sure", t)
        self.assertNotIn("mug", t)

    def test_a_model_error_is_reported_by_the_router_and_the_lease_closes(self):
        def boom(prompt):
            from camera.errors import CameraError
            raise CameraError("no local vision model is running")
        consent.grant(ID)
        self.vision.answer = boom
        b = self.broker_with([textured()] * 3)
        handled, done = self.ask()
        self.assertTrue(handled)
        self.assertEqual(done, [False])
        self.assertEqual(b.active_leases(), [])
        self.assertTrue(any("not available" in s for s in self.said))

    def test_result_holds_no_pixels(self):
        consent.grant(ID)
        self.broker_with([textured()] * 3)
        res = lat.run(router.make_context(lat.SPEC), "what is this")
        self.assertTrue(res.ok)
        self.assertFalse(any(isinstance(v, (np.ndarray, bytes)) for v in res.data.values()))
        self.assertTrue(re.search(r"mug", res.text, re.I))


if __name__ == "__main__":
    unittest.main()
