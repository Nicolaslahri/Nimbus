import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import threading
from camera import consent, kill, live, router, wanted
from camera import features as feat
from camera.errors import CameraError
from camera.fakes import FakeVision
from camera.features import FeatureSpec, Result
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase


class Router(CamCase):
    def setUp(self):
        super().setUp()
        self.cards = []
        self.said = []
        self.statuses = []

        def emit(ev, data):
            {"card": self.cards, "say": self.said, "status": self.statuses}.get(ev, []).append(data)
        self.asked = []
        saved = dict(router._env)
        saved_reg = dict(feat.registry)
        router._env.update(emit=emit, confirm=None, broker=None, vision=None)
        self.addCleanup(router._env.update, saved)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved_reg)))
        feat.registry.clear()
        self.ran = []

        def run(ctx, text):
            self.ran.append((ctx, text))
            return Result(ok=True, text="done")
        self.spec = feat.register_feature(FeatureSpec(
            id="look-at-this", title="Look at this", icon="visibility", default_fps=2, phrases=[r"^look at this\b"],
            needs_vision=True, cloud_capable=True, run=run))
        self.broker = self.make_broker()
        router._env["broker"] = self.broker
        router._env["vision"] = FakeVision(["a cup"])

    def go(self, text):
        done = []
        handled = router.route(text, sync=True, done=done.append)
        return handled, done

    def test_kill_phrases_route_to_kill_before_anything_else(self):
        consent.grant("look-at-this")
        lease = self.broker.lease("look-at-this", "p")
        for p in ("camera off", "Turn the camera off", "STOP CAMERA", "kill camera", "Disable camera"):
            kill.clear(confirmed=True)
            with self.subTest(p=p):
                handled, done = self.go(p)
                self.assertTrue(handled)
                self.assertEqual(done, [True])
                self.assertTrue(kill.is_tripped())
        self.assertEqual(self.ran, [])
        with self.assertRaises(CameraError):
            lease.frame()

    def test_status(self):
        for p in ("camera status", "is the camera on"):
            handled, _ = self.go(p)
            self.assertTrue(handled)
        self.assertIn("off", self.said[0])
        consent.grant("look-at-this")
        self.broker.lease("look-at-this", "p")
        self.go("camera status")
        self.assertIn("Look at this", self.said[-1])
        self.assertIn("on this computer", self.said[-1])
        self.broker.mark_cloud("look-at-this")
        self.go("is the camera on")
        self.assertIn("cloud", self.said[-1])
        kill.trip()
        self.go("camera status")
        self.assertIn("switched off", self.said[-1])

    def test_consent_grant_by_phrase(self):
        for p in ("turn on camera for look at this", "Allow Look At This to use the camera", "enable camera for look-at-this"):
            consent.revoke("look-at-this")
            with self.subTest(p=p):
                self.assertTrue(self.go(p)[0])
                self.assertTrue(consent.is_granted("look-at-this"))
        self.go("turn on camera for nonsense")
        self.assertFalse(consent.is_granted("nonsense"))
        self.assertIn("do not know", self.said[-1])
        self.assertEqual(self.factory_calls, 0)

    def test_camera_on_needs_confirmation(self):
        kill.trip()
        self.go("camera on")
        self.assertTrue(kill.is_tripped())  # no asker: stays off, points at Settings
        self.assertIn("Settings", self.said[-1])
        router._env["confirm"] = lambda q: False
        self.go("camera on")
        self.assertTrue(kill.is_tripped())
        router._env["confirm"] = lambda q: True
        self.go("turn the camera on")
        self.assertFalse(kill.is_tripped())
        self.assertFalse(consent.is_granted("look-at-this"))  # turning the switch back on grants nothing

    def test_feature_phrase_without_consent_asks_for_settings_and_opens_nothing(self):
        handled, done = self.go("look at this")
        self.assertTrue(handled)
        self.assertEqual(self.ran, [])
        self.assertEqual(self.factory_calls, 0)
        card = self.cards[-1]
        self.assertEqual(card["type"], "info")
        self.assertIn("Settings", card["text"])
        self.assertEqual(self.camera_events(), [])

    def test_feature_runs_with_a_context_that_has_no_device_access(self):
        consent.grant("look-at-this")
        handled, done = self.go("look at this mug")
        self.assertEqual((handled, done), (True, [True]))
        ctx, text = self.ran[0]
        self.assertEqual(text, "look at this mug")
        self.assertIs(ctx.broker, self.broker)
        for name in ("say", "card", "draw", "status", "confirm", "settings", "vision"):
            self.assertTrue(hasattr(ctx, name))
        self.assertEqual(ctx.confirm("sure?"), False)

    def test_unrelated_text_is_not_handled(self):
        self.assertEqual(self.go("open firefox"), (False, []))
        self.assertEqual(self.go("")[0], False)

    def test_a_camera_error_inside_a_feature_becomes_one_sentence(self):
        def run(ctx, text):
            raise CameraError("killed")
        feat.register_feature(FeatureSpec(id="bad", title="Bad", icon="x", default_fps=1, phrases=[r"^bad\b"], needs_vision=False,
                                          cloud_capable=False, run=run))
        consent.grant("bad")
        handled, done = self.go("bad thing")
        self.assertEqual((handled, done), (True, [False]))
        self.assertIn("switched off", self.said[-1])

    def test_async_run_calls_done_once(self):
        consent.grant("look-at-this")
        done = []
        import threading
        ev = threading.Event()
        router.route("look at this", done=lambda ok: (done.append(ok), ev.set()))
        self.assertTrue(ev.wait(2))
        self.assertEqual(done, [True])

    def test_boot_starts_only_what_the_user_had_on(self):
        """Round 30: granted but never started stays off; a feature the user had on comes back (see test_r30_stayon)."""
        started = []
        feat.register_feature(FeatureSpec(id="gesture-keys", title="Gestures", icon="x", default_fps=5, phrases=[], needs_vision=False,
                                          cloud_capable=False, run=lambda c, t: Result(), start_loop=lambda ctx: started.append(1)))
        self.addCleanup(live.clear_paused)
        calls = []
        with mock.patch.object(feat, "discover", return_value=[]), \
                mock.patch.object(live, "start_reporting", side_effect=lambda fid, on_fail=None: calls.append(fid)):
            self.assertEqual(router.boot(), [])
            consent.grant("gesture-keys")
            self.assertEqual(router.boot(), [])   # granted, never started
            wanted.add("gesture-keys")
            self.assertEqual(router.boot(), ["gesture-keys"])
            kill.trip()
            self.assertEqual(router.boot(), [])
        threading.Event().wait(0.1)
        self.assertEqual(calls, ["gesture-keys"])
        self.assertEqual(started, [])
        self.assertEqual(live.paused_ids(), [])


class ExampleFeature(CamCase):
    def test_the_example_pattern_works_end_to_end(self):
        from camera.features import _example
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        self.assertNotIn("example-look", feat.registry)  # not registered by default
        failed = feat.discover()
        self.assertNotIn("example-look", feat.registry)
        self.assertFalse([f for f in failed if f[0] == "_example"])
        _example.register()
        consent.grant("example-look")
        said = []
        router._env.update(emit=lambda ev, d: said.append((ev, d)), broker=None, vision=FakeVision(["a white mug"]))
        self.addCleanup(router._env.update, dict(emit=None, broker=None, vision=None, confirm=None))
        from camera.broker import CameraBroker
        b = CameraBroker(capture_factory=self.factory, emit=lambda ev, d: self.events.append((ev, d)), threaded=True)
        self.addCleanup(b.shutdown)
        router._env["broker"] = b
        self.assertTrue(router.route("what do you see", sync=True))
        self.assertIn(("say", "a white mug"), said)
        self.assertEqual(router._env["vision"].calls[0][2], "example-look")
        self.assertEqual(self.factory_calls, 1)
        self.assertFalse(self.camera_events()[-1]["active"])

    def test_discover_survives_a_broken_feature(self):
        import types
        mods = [types.SimpleNamespace(name="broken"), types.SimpleNamespace(name="fine"), types.SimpleNamespace(name="_skipped")]
        loaded = []

        def fake_import(name):
            if name.endswith("broken"):
                raise ImportError("no module named foo")
            loaded.append(name)
        with mock.patch.object(feat.pkgutil, "iter_modules", return_value=mods), mock.patch.object(feat.importlib, "import_module", fake_import):
            failed = feat.discover()
        self.assertEqual([f[0] for f in failed], ["broken"])
        self.assertEqual([n.rsplit(".", 1)[1] for n in loaded], ["fine"])


if __name__ == "__main__":
    unittest.main()
