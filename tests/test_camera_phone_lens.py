"""Phone lens: one photo from the paired phone, pull only, single use, metadata stripped, never saved."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import builtins
import io
import os
import threading
import time
import types
import unittest
from unittest import mock

from PIL import Image

from camera import consent, kill
from camera import features as feat
from camera import phone_lens as pl
from camera.errors import CameraError
from camera.fakes import FakeVision
from camera.features import FeatureSpec, Result
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

PHONE = {"id": "ph0ne001", "name": "Pixel", "last_seen": 100.0}
OTHER = {"id": "ph0ne002", "name": "Old phone", "last_seen": 50.0}


def jpeg(w=64, h=48, exif=None, color=(200, 30, 30)):
    im = Image.new("RGB", (w, h), color)
    out = io.BytesIO()
    im.save(out, "JPEG", exif=exif.tobytes() if exif is not None else b"")
    return out.getvalue()


def png(w=32, h=32):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (10, 200, 10)).save(out, "PNG")
    return out.getvalue()


def gps_exif(orientation=None):
    ex = Image.Exif()
    gps = ex.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", (37.0, 25.0, 19.0), "W", (122.0, 5.0, 6.0)
    ex[0x010F] = "SecretPhone Inc"
    if orientation:
        ex[0x0112] = orientation
    return ex


class LensCase(CamCase):
    def setUp(self):
        super().setUp()
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        self.cards = []
        self.devs = [dict(PHONE), dict(OTHER)]
        self.broker = self.make_broker()
        self.lens = pl.PhoneLens(broker=self.broker, clock=self.clock, card=self.cards.append, devices=lambda: list(self.devs),
                                 wall=lambda: 5000.0)
        self.addCleanup(self.lens.close)
        consent.grant(pl.FEATURE_ID)

    def ask(self, dev=None):
        p = self.lens.request(dev)
        return p, p.token


class TestToken(LensCase):
    def test_token_is_128_bit_and_bound_to_the_most_recent_phone(self):
        p, tok = self.ask()
        self.assertEqual(len(base64.urlsafe_b64decode(tok + "==")), 16)
        self.assertEqual(p.dev, PHONE["id"])
        self.assertEqual(self.cards[-1]["countdown"], 60)

    def test_single_use(self):
        p, tok = self.ask()
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 200)
        code, _ = self.lens.upload(PHONE["id"], tok, jpeg())
        self.assertEqual(code, 403)
        self.assertEqual(self.broker.stats()["frames_delivered"], 0)
        self.assertEqual(len(self.broker._sources), 1)       # still the first photo only

    def test_expires_after_60_seconds_on_the_fake_clock(self):
        p, tok = self.ask()
        self.clock.advance(59.0)
        self.assertEqual(self.lens.state_for(PHONE["id"])["lens"]["expires_in"], 1)
        self.clock.advance(1.5)
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 403)
        self.assertEqual(self.broker._sources, [])
        self.assertIsNone(self.lens.wait(p))
        self.assertEqual(self.lens.state_for(PHONE["id"]), {})

    def test_wrong_token_is_403_and_does_not_burn_the_real_one(self):
        p, tok = self.ask()
        self.assertEqual(self.lens.upload(PHONE["id"], "nope", jpeg())[0], 403)
        self.assertEqual(self.broker._sources, [])
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 200)

    def test_another_paired_phone_cannot_use_the_token(self):
        p, tok = self.ask()
        self.assertEqual(self.lens.upload(OTHER["id"], tok, jpeg())[0], 403)
        self.assertEqual(self.broker._sources, [])
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 200)

    def test_unsolicited_upload_is_409(self):
        self.assertEqual(self.lens.upload(PHONE["id"], "anything", jpeg())[0], 409)
        self.assertEqual(self.broker._sources, [])

    def test_new_request_replaces_the_old_one(self):
        _, old = self.ask()
        _, new = self.ask()
        self.assertEqual(self.lens.upload(PHONE["id"], old, jpeg())[0], 403)
        self.assertEqual(self.lens.upload(PHONE["id"], new, jpeg())[0], 200)

    def test_needs_consent_a_paired_phone_and_no_kill(self):
        consent.revoke(pl.FEATURE_ID)
        with self.assertRaisesRegex(CameraError, "no consent"):
            self.lens.request()
        consent.grant(pl.FEATURE_ID)
        self.devs.clear()
        with self.assertRaisesRegex(CameraError, "no paired phone"):
            self.lens.request()
        self.devs.append(dict(PHONE))
        kill.trip("test")
        with self.assertRaisesRegex(CameraError, "killed"):
            self.lens.request()

    def test_revoking_the_phone_revokes_the_lens(self):
        p, tok = self.ask()
        self.devs[:] = [d for d in self.devs if d["id"] != PHONE["id"]]
        self.assertEqual(self.lens.state_for(PHONE["id"]), {})
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 403)
        self.assertIsNone(self.lens.wait(p))
        self.assertEqual(self.broker._sources, [])

    def test_kill_switch_cancels_the_request(self):
        p, tok = self.ask()
        kill.trip("test")
        self.assertIsNone(self.lens.wait(p))
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 403)

    def test_cancel_button(self):
        p, tok = self.ask()
        self.assertTrue(self.lens.cancel())
        self.assertIsNone(self.lens.wait(p))
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 403)

    def test_only_the_bound_phone_is_told_the_token(self):
        p, tok = self.ask()
        self.assertEqual(self.lens.state_for(PHONE["id"])["lens"]["token"], tok)
        self.assertEqual(self.lens.state_for(OTHER["id"]), {})


class TestImage(LensCase):
    def test_oversize_is_400_without_reading_the_body(self):
        p, tok = self.ask()
        self.assertEqual(self.lens.precheck(PHONE["id"], tok, pl.MAX_BYTES + 1)[0], 400)
        self.assertEqual(self.lens.upload(PHONE["id"], tok, b"\xff\xd8\xff" + b"0" * pl.MAX_BYTES)[0], 400)
        self.assertEqual(self.lens.precheck(PHONE["id"], tok, 0)[0], 400)
        self.assertEqual(self.broker._sources, [])
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg())[0], 200)   # the request is still open

    def test_not_an_image_is_400(self):
        p, tok = self.ask()
        for body in (b"GIF89a" + b"0" * 100, b"<html>hello</html>", b"MZ\x90\x00" + b"0" * 50, b"\xff\xd8\xffgarbage"):
            self.assertEqual(self.lens.upload(PHONE["id"], tok, body)[0], 400, body[:6])
        self.assertEqual(self.broker._sources, [])

    def test_magic_bytes_not_the_name_decide(self):
        self.assertEqual(pl.sniff(jpeg()), "jpeg")
        self.assertEqual(pl.sniff(png()), "png")
        self.assertIsNone(pl.sniff(b"GIF89a"))
        p, tok = self.ask()
        self.assertEqual(self.lens.upload(PHONE["id"], tok, png())[0], 200)

    def test_exif_gps_is_gone(self):
        data = jpeg(exif=gps_exif())
        before = Image.open(io.BytesIO(data)).getexif()
        self.assertTrue(before.get_ifd(0x8825), "the test photo must carry GPS")
        clean = pl.strip_metadata(data)
        after = Image.open(io.BytesIO(clean))
        ex = after.getexif()
        self.assertEqual(len(ex), 0)
        self.assertFalse(ex.get_ifd(0x8825))
        self.assertNotIn(b"Exif", clean)
        self.assertNotIn(b"SecretPhone", clean)
        self.assertFalse({k for k in after.info if k in ("exif", "icc_profile", "xmp", "comment")})

    def test_orientation_is_applied_before_the_tag_is_dropped(self):
        bgr = pl.to_bgr(jpeg(64, 48, exif=gps_exif(orientation=6)))
        self.assertEqual(bgr.shape[:2], (64, 48))            # rotated: it is now taller than wide

    def test_frame_is_bgr_pixels_only(self):
        p, tok = self.ask()
        self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg(40, 30, color=(250, 0, 0))), (200, {"ok": True}))
        src = self.lens.wait(p)
        with self.broker.use_external(src):
            consent.grant("any-look")
            f = self.broker.lease("any-look", "t").frame()
        self.assertEqual((f.w, f.h), (40, 30))
        self.assertGreater(int(f.data[15, 20, 2]), 200)       # red is the last channel in BGR
        self.assertLess(int(f.data[15, 20, 0]), 60)
        self.assertNotIn("data", repr(f).replace("pixels redacted", ""))

    def test_big_photos_are_scaled_down(self):
        bgr = pl.to_bgr(jpeg(4000, 3000))
        self.assertEqual(max(bgr.shape[:2]), pl.MAX_EDGE)


class TestRate(LensCase):
    def test_six_photos_a_minute_per_phone(self):
        for i in range(6):
            self.assertEqual(self.lens.upload(PHONE["id"], "x", jpeg())[0], 409)
        self.assertEqual(self.lens.upload(PHONE["id"], "x", jpeg())[0], 429)
        self.assertEqual(self.lens.upload(OTHER["id"], "x", jpeg())[0], 409)   # another phone has its own budget
        self.clock.advance(61)
        self.assertEqual(self.lens.upload(PHONE["id"], "x", jpeg())[0], 409)


class TestBrokerSide(LensCase):
    def lens_src(self):
        p, tok = self.ask()
        self.lens.upload(PHONE["id"], tok, jpeg())
        return self.lens.wait(p)

    def test_indicator_is_local_with_the_phone_photo_purpose(self):
        src = self.lens_src()
        last = self.camera_events()[-1]
        self.assertTrue(last["active"])
        self.assertEqual((last["level"], last["purposes"]), ("local", ["phone photo"]))
        consent.grant("any-look")
        with self.broker.use_external(src):
            pass
        self.assertFalse(self.camera_events()[-1]["active"])

    def test_one_shot_frame_then_nothing(self):
        src = self.lens_src()
        consent.grant("any-look")
        with self.broker.use_external(src):
            ls = self.broker.lease("any-look", "t")
            self.assertIsNotNone(ls.frame())
            self.assertIsNone(ls.frame())                      # second use: nothing
            self.assertEqual(ls.frames(), [])
            with self.assertRaisesRegex(CameraError, "already used"):
                self.broker.lease("any-look", "t")             # and no second lease
        self.assertTrue(src.dead)
        self.assertEqual(self.broker._sources, [])
        self.assertIsNone(src._frame)

    def test_the_feature_still_needs_its_own_consent(self):
        src = self.lens_src()
        with self.broker.use_external(src):
            with self.assertRaisesRegex(CameraError, "no consent"):
                self.broker.lease("any-look", "t")

    def test_the_real_device_is_never_opened(self):
        src = self.lens_src()
        consent.grant("any-look")
        with self.broker.use_external(src):
            self.broker.lease("any-look", "t").frame()
        self.assertEqual(self.factory_calls, 0)

    def test_kill_drops_the_photo(self):
        src = self.lens_src()
        consent.grant("any-look")
        with self.broker.use_external(src):
            ls = self.broker.lease("any-look", "t")
            kill.trip("test")
            with self.assertRaises(CameraError):
                ls.frame()
        self.assertTrue(src.dead)

    def test_an_unused_photo_expires(self):
        src = self.lens_src()
        self.clock.advance(31)
        self.broker.step()
        self.assertTrue(src.dead)
        self.assertFalse(self.camera_events()[-1]["active"])

    def test_no_indicator_no_photo(self):
        b = self.make_broker(emit=None)
        with self.assertRaisesRegex(CameraError, "indicator"):
            b.register_external_source("t", pl.to_bgr(jpeg()))
        self.assertEqual(b._sources, [])

    def test_cloud_marks_the_dot_amber(self):
        src = self.lens_src()
        consent.grant("any-look")
        with self.broker.use_external(src):
            self.broker.lease("any-look", "t")
            self.broker.mark_cloud("any-look", True)
            self.assertEqual(self.camera_events()[-1]["level"], "cloud")


class TestFeatureEndToEnd(LensCase):
    def run_phrase(self, text, token_from_state=True):
        """Say `text` on the PC, then answer from the phone. Returns (Result, vision)."""
        vision = FakeVision(["a red thing"])
        said = []
        ctx = feat.FeatureContext(broker=self.broker, vision=vision, say=said.append, card=self.cards.append,
                                  draw=lambda d: None, status=lambda s: None, confirm=lambda q: False,
                                  settings=lambda k, d=None: d)
        pl.get_lens().configure(broker=self.broker, card=self.cards.append, devices=lambda: list(self.devs))
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", pl.run(ctx, text)))
        t.start()
        end = time.monotonic() + 3
        while time.monotonic() < end and not pl.get_lens().state_for(PHONE["id"]):
            time.sleep(0.01)
        tok = pl.get_lens().state_for(PHONE["id"])["lens"]["token"]
        code = pl.get_lens().upload(PHONE["id"], tok, jpeg())[0]
        t.join(3)
        self.assertEqual(code, 200)
        return out["r"], vision, said

    def setUp(self):
        super().setUp()
        pl._reset_lens()
        self.addCleanup(pl._reset_lens)
        pl._lens = pl.PhoneLens(broker=self.broker, clock=self.clock, card=self.cards.append, devices=lambda: list(self.devs))

    def test_the_target_feature_runs_unchanged_on_the_phone_photo(self):
        seen = []

        def run(ctx, text):
            with ctx.broker.lease("look-at-this", "describe") as lease:
                f = lease.frame(timeout_s=0.2)
                seen.append((text, f is not None, lease.frame()))
                a = ctx.vision.ask(f.data, "what is it", feature_id="look-at-this")
            return Result(ok=True, text=a)

        feat.register_feature(FeatureSpec("look-at-this", "Look at this", "visibility", 2, [r"^never$"], True, True, run))
        consent.grant("look-at-this")
        res, vision, _ = self.run_phrase("look at this on my phone")
        self.assertTrue(res.ok)
        self.assertEqual(res.text, "a red thing")
        self.assertEqual(seen[0][1], True)
        self.assertIsNone(seen[0][2])                      # a second frame() fails
        self.assertEqual(len(vision.calls), 1)
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(self.broker._sources, [])
        self.assertFalse(self.camera_events()[-1]["active"])

    def test_words_choose_the_target(self):
        self.assertEqual(pl.pick_target("phone scan this document"), "doc-scan")
        self.assertEqual(pl.pick_target("use my phone camera to translate this sign"), "lens-translate")
        self.assertEqual(pl.pick_target("use my phone camera for this sketch"), "sketch-to-ui")
        self.assertEqual(pl.pick_target("look at this part on my phone"), "maker-helper")
        self.assertEqual(pl.pick_target("look at this on my phone"), "look-at-this")

    def test_target_without_consent_does_not_see_the_photo(self):
        ran = []
        feat.register_feature(FeatureSpec("doc-scan", "Doc scan", "scan", 2, [r"^never$"], True, True,
                                          lambda ctx, t: ran.append(1) or Result()))
        res, vision, said = self.run_phrase("phone scan this")
        self.assertFalse(res.ok)
        self.assertEqual(ran, [])
        self.assertEqual(vision.calls, [])
        self.assertEqual(self.broker._sources, [])
        self.assertIn("not turned on", said[-1])

    def test_without_an_installed_feature_the_photo_is_described_directly(self):
        res, vision, said = self.run_phrase("use my phone camera")
        self.assertTrue(res.ok)
        self.assertEqual(vision.calls[0][2], pl.FEATURE_ID)

    def test_no_photo_in_time_is_a_calm_failure(self):
        vision = FakeVision()
        ctx = feat.FeatureContext(self.broker, vision, lambda t: None, self.cards.append, lambda d: None, lambda s: None,
                                  lambda q: False, lambda k, d=None: d)
        pl.get_lens().configure(broker=self.broker, card=self.cards.append, devices=lambda: list(self.devs))
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", pl.run(ctx, "look at this on my phone")))
        t.start()
        while not pl.get_lens().state_for(PHONE["id"]):
            time.sleep(0.01)
        self.clock.advance(61)
        t.join(3)
        self.assertFalse(out["r"].ok)
        self.assertEqual(vision.calls, [])

    def test_phrases_and_priority(self):
        pl.register()
        feat.register_feature(FeatureSpec("look-at-this", "Look", "v", 2, [r"^look at this\b"], True, True, lambda c, t: Result()))
        pl.register()   # registering again keeps the phone lens first
        for text in ("look at this on my phone", "use my phone camera", "phone scan this", "Phone-scan this receipt"):
            self.assertEqual(feat.match_phrase(text)[0].id, pl.FEATURE_ID, text)
        self.assertEqual(feat.match_phrase("look at this")[0].id, "look-at-this")
        self.assertIsNone(feat.match_phrase("use my laptop"))

    def test_the_lens_is_off_by_default(self):
        consent.revoke(pl.FEATURE_ID)
        pl.register()
        from camera import router
        said = []
        with mock.patch.object(router, "_out", lambda ev, d: said.append((ev, d))):
            self.assertTrue(router.route("look at this on my phone", sync=True))
        self.assertEqual(self.lens._pending, None)
        self.assertTrue(any("Settings" in str(d) for _, d in said))


class FakeSvc:
    def __init__(self, devs, allow_http=False):
        self.auth = types.SimpleNamespace(devices=lambda: list(devs))
        self.cfg = {"allow_http": allow_http}


class FakeHandler:
    def __init__(self, svc, headers, body=b""):
        self.server = types.SimpleNamespace(svc=svc)
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.sent = []
        self.close_connection = False

    def send_json(self, code, obj, extra=None):
        self.sent.append((code, obj))


class TestHandler(LensCase):
    def setUp(self):
        super().setUp()
        pl._reset_lens()
        self.addCleanup(pl._reset_lens)
        self.glens = pl.get_lens()
        self.glens.configure(broker=self.broker, card=self.cards.append, devices=lambda: list(self.devs))
        self.svc = FakeSvc(self.devs, allow_http=True)

    def post(self, body, token, dev=PHONE, length=None, svc=None):
        h = FakeHandler(svc or self.svc, {"X-Capture-Token": token, "Content-Length": str(len(body) if length is None else length)}, body)
        pl.handle_upload(h, dev)
        return h

    def test_unsolicited_is_409_and_the_body_is_not_read(self):
        h = self.post(jpeg(), "x")
        self.assertEqual(h.sent[0][0], 409)
        self.assertEqual(h.rfile.tell(), 0)
        self.assertTrue(h.close_connection)

    def test_happy_path_200_then_second_is_403(self):
        tok = self.glens.request().token
        self.assertEqual(self.post(jpeg(), tok).sent[0], (200, {"ok": True}))
        self.assertEqual(self.post(jpeg(), tok).sent[0][0], 403)

    def test_oversize_header_is_400_before_reading(self):
        tok = self.glens.request().token
        h = self.post(b"x", tok, length=pl.MAX_BYTES + 1)
        self.assertEqual(h.sent[0][0], 400)
        self.assertEqual(h.rfile.tell(), 0)

    def test_not_paired_is_401(self):
        self.assertEqual(self.post(jpeg(), "x", dev=None).sent[0][0], 401)

    def test_https_only_unless_dispatch_allows_http(self):
        tok = self.glens.request().token
        self.assertEqual(self.post(jpeg(), tok, svc=FakeSvc(self.devs, allow_http=False)).sent[0][0], 403)
        with mock.patch.object(pl, "_is_tls", lambda h: True):
            self.assertEqual(self.post(jpeg(), tok, svc=FakeSvc(self.devs, allow_http=False)).sent[0][0], 200)

    def test_state_for_service_points_the_lens_at_dispatch_devices(self):
        self.glens.configure(devices=lambda: [])
        self.glens.configure(devices=lambda: list(self.devs))
        tok = self.glens.request().token
        self.assertEqual(pl.state_for_service(self.svc, PHONE["id"])["lens"]["token"], tok)
        self.assertEqual(pl.state_for_service(self.svc, OTHER["id"]), {})

    def test_short_body_is_400(self):
        tok = self.glens.request().token
        self.assertEqual(self.post(jpeg()[:50], tok, length=500).sent[0][0], 400)


class TestNothingIsSaved(LensCase):
    def test_no_file_is_written_anywhere(self):
        before = sorted(os.listdir(self.tmp))
        writes = []
        real_open = builtins.open

        def spy(file, mode="r", *a, **k):
            if any(c in str(mode) for c in "wax+"):
                writes.append(str(file))
            return real_open(file, mode, *a, **k)

        p, tok = self.ask()
        consent.grant("any-look")
        with mock.patch.object(builtins, "open", spy), mock.patch("os.open", side_effect=AssertionError("os.open")):
            self.assertEqual(self.lens.upload(PHONE["id"], tok, jpeg(exif=gps_exif()))[0], 200)
            src = self.lens.wait(p)
            with self.broker.use_external(src):
                self.broker.lease("any-look", "t").frame()
        self.assertEqual(writes, [])
        self.assertEqual(sorted(os.listdir(self.tmp)), before)
        self.assertFalse([n for n in os.listdir(self.tmp) if n.lower().endswith((".jpg", ".jpeg", ".png"))])


if __name__ == "__main__":
    unittest.main()
