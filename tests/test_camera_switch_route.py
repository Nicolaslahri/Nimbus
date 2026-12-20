"""r33: "turn on / off <camera feature>" is the camera layer's, by title or alias, before any model or chat relay."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.dirname(_os.path.abspath(__file__))) if _p not in _sys.path]  # noqa: E402,E702
import re
import unittest
from unittest import mock

from camera import consent, kill, live, router
from camera import features as feat
from camera.errors import CameraError
from camera.features import FeatureSpec, Result
from camera_testkit import CamCase

FEATURES = {"presence-pause": "Presence", "posture-coach": "Posture coach", "gesture-keys": "Gestures", "air-draw": "Air draw",
            "call-check": "Call check", "look-at-this": "Look at this", "doc-scan": "Document scan",
            "lens-translate": "Lens translate", "sketch-to-ui": "Sketch to UI", "reframe-track": "Reframe track",
            "maker-helper": "Maker helper"}


class SwitchRoute(CamCase):
    def setUp(self):
        super().setUp()
        self.said, self.cards = [], []
        saved, saved_reg = dict(router._env), dict(feat.registry)
        router._env.update(emit=lambda ev, d: {"say": self.said, "card": self.cards}.get(ev, []).append(d), confirm=None,
                           broker=self.make_broker(), vision=None)
        self.addCleanup(router._env.update, saved)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved_reg)))
        feat.registry.clear()
        self.ran = []

        def run(ctx, text):
            self.ran.append(text)
            if self.fail:
                raise self.fail
            return Result(ok=True, text="ok")
        self.fail = None
        for fid, title in FEATURES.items():
            row = live.TABLE[fid]   # each fake answers its own start and stop phrases, like the real feature
            phrases = ["^" + re.escape(p) + "$" for p in row[1:3] if p]
            feat.register_feature(FeatureSpec(id=fid, title=title, icon="x", default_fps=1, phrases=phrases or [r"^never-matches-\d+$"],
                                              open_phrases=["^" + re.escape(row[2]) + "$"] if row[2] else [],
                                              needs_vision=False, cloud_capable=False, run=run))
        for p in (mock.patch.object(feat, "discover", lambda: []), mock.patch.object(live, "running", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def go(self, text):
        done = []
        return router.route(text, sync=True, done=done.append), done

    def test_turn_on_presence_pause_runs_presence_start_phrase(self):
        consent.grant("presence-pause")
        handled, done = self.go("turn on presence pause")
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertEqual(self.ran, ["pause when I leave"])

    def test_every_continuous_feature_title_and_alias_turns_on_and_off(self):
        names = {"presence-pause": ["presence pause", "Presence", "presence"], "posture-coach": ["posture coach", "posture"],
                 "gesture-keys": ["gestures", "hand gestures", "Gestures"], "air-draw": ["air draw", "air drawing", "Air draw"]}
        for fid, aliases in names.items():
            consent.grant(fid)
            start, stop = live.TABLE[fid][1], live.TABLE[fid][2]
            for name in aliases:
                for verb in ("turn on", "enable", "start", "switch on", "Hey Nimbus, activate the"):
                    with self.subTest(fid=fid, name=name, verb=verb):
                        self.ran.clear()
                        handled, done = self.go(f"{verb} {name}")
                        self.assertTrue(handled)
                        self.assertEqual(done, [True])
                        self.assertEqual(self.ran, [start])
                for verb in ("turn off", "disable", "stop", "switch off"):
                    with self.subTest(fid=fid, name=name, verb=verb):
                        self.ran.clear()
                        handled, done = self.go(f"{verb} the {name}")
                        self.assertTrue(handled)
                        self.assertEqual(done, [True])
                        self.assertEqual(self.ran, [stop])

    def test_every_registered_feature_title_is_taken_never_left_for_a_relay(self):
        for fid, title in FEATURES.items():
            consent.grant(fid)
            for verb in ("turn on", "turn off"):
                with self.subTest(fid=fid, verb=verb):
                    handled, done = self.go(f"{verb} {title}")
                    self.assertTrue(handled, f"{verb} {title}")
                    self.assertEqual(len(done), 1)

    def test_one_shot_features_say_how_instead_of_starting(self):
        handled, done = self.go("turn on lens translate")
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertEqual(self.ran, [])
        self.assertIn("runs when you ask", self.said[-1])

    def test_not_enabled_in_settings_points_to_settings_and_finishes(self):
        handled, done = self.go("turn on presence pause")
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertEqual(self.ran, [])
        self.assertIn("Settings", self.said[-1])

    def test_kill_switch_finishes_failed_with_a_sentence(self):
        consent.grant("presence-pause")
        self.fail = CameraError("killed")
        handled, done = self.go("turn on presence pause")
        self.assertTrue(handled)
        self.assertEqual(done, [False])
        self.assertIn("switched off", self.said[-1])

    def test_a_feature_that_does_not_answer_its_phrase_still_finishes(self):
        feat.registry["presence-pause"]._compiled = []
        handled, done = self.go("turn on presence pause")
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertIn("pause when I leave", self.said[-1])

    def test_off_when_never_on_is_already_off(self):
        handled, done = self.go("turn off presence pause")
        self.assertTrue(handled)
        self.assertEqual(done, [True])
        self.assertEqual(self.ran, [])
        self.assertIn("already off", self.said[-1])

    def test_other_turn_on_phrases_are_not_taken(self):
        for p in ("turn on the lights", "turn on dark mode", "start a timer", "stop the music", "enable wifi", "start recording",
                  "turn on nothing", "pause the music", "turn off the tv"):
            with self.subTest(p=p):
                handled, done = self.go(p)
                self.assertFalse(handled)
                self.assertEqual(done, [])
        self.assertEqual(self.ran, [])

    def test_async_route_finishes_on_its_thread(self):
        import threading
        consent.grant("presence-pause")
        ev = threading.Event()
        self.assertTrue(router.route("turn on presence pause", done=lambda ok: ev.set()))
        self.assertTrue(ev.wait(3))


if __name__ == "__main__":
    unittest.main()
