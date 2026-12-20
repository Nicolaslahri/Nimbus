import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.dirname(_os.path.abspath(__file__))) if _p not in _sys.path]  # noqa: E402,E702
import json
import os
import unittest
from unittest import mock

from camera import config, consent, router, settings_api
from camera import features as feat
from camera.fakes import FakeVision
from camera.features import posture_coach as pc
from test_camera_posture_coach import CoachCase, GOOD, SLOUCH, AWAY


class PostureSettings(CoachCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp, "xdg")})   # the last-nudge file stays in the test
        env.start()
        self.addCleanup(env.stop)

    def test_defaults_equal_the_recommended_values(self):
        self.assertEqual(pc.get_settings(), {"posture_gap_min": 30, "posture_persist_min": 3, "posture_eye_min": 20,
                                             "posture_eye_on": True})
        self.assertEqual(pc.get_settings(), pc.RECOMMENDED)
        self.assertEqual(pc.RECOMMENDED["posture_gap_min"] * 60, pc.MIN_GAP_S)
        self.assertEqual(pc.RECOMMENDED["posture_persist_min"] * 60, pc.PERSIST_S)
        self.assertEqual(pc.RECOMMENDED["posture_eye_min"] * 60, pc.EYE_INTERVAL_S)
        e = pc.Engine(0.0)
        self.assertEqual((e.gap_s, e.persist_s, e.eye_s, e.eye_on), (pc.MIN_GAP_S, pc.PERSIST_S, pc.EYE_INTERVAL_S, True))
        for k, rec in pc.RECOMMENDED.items():
            if k in pc.CHOICES:
                self.assertIn(rec, pc.CHOICES[k])

    def test_round_trip_through_the_settings_api(self):
        st = settings_api.handle({"op": "posture_set", "key": "posture_gap_min", "value": 45})
        self.assertEqual(st["error"], "")
        self.assertEqual(st["posture"]["values"]["posture_gap_min"], 45)
        self.assertEqual(st["posture"]["recommended"]["posture_gap_min"], 30)
        settings_api.handle({"op": "posture_set", "key": "posture_persist_min", "value": 5})
        settings_api.handle({"op": "posture_set", "key": "posture_eye_min", "value": 60})
        st = settings_api.handle({"op": "posture_set", "key": "posture_eye_on", "value": False})
        self.assertEqual(st["posture"]["values"], {"posture_gap_min": 45, "posture_persist_min": 5, "posture_eye_min": 60,
                                                   "posture_eye_on": False})
        self.assertEqual(config.load()["posture_gap_min"], 45)       # stored in camera.json, so it survives a restart
        with open(os.environ["NIMBUS_CAMERA_CONFIG"], encoding="utf-8") as f:
            self.assertEqual(json.load(f)["posture_eye_on"], False)
        st = settings_api.handle({"op": "posture_reset"})
        self.assertEqual(st["posture"]["values"], pc.RECOMMENDED)

    def test_values_are_validated(self):
        for key, bad in (("posture_gap_min", 1), ("posture_gap_min", 500), ("posture_persist_min", 0), ("posture_persist_min", 99),
                         ("posture_eye_min", 2), ("posture_gap_min", "30"), ("posture_gap_min", True), ("posture_gap_min", 30.5),
                         ("posture_eye_on", 1), ("nope", 5)):
            with self.subTest(key=key, bad=bad):
                st = settings_api.handle({"op": "posture_set", "key": key, "value": bad})
                self.assertTrue(st["error"])
                self.assertEqual(pc.get_settings(), pc.RECOMMENDED)
        with open(os.environ["NIMBUS_CAMERA_CONFIG"], "w", encoding="utf-8") as f:   # a hand-edited file out of range
            json.dump({"posture_gap_min": 9999, "posture_persist_min": "x", "posture_eye_on": "yes"}, f)
        self.assertEqual(pc.get_settings(), pc.RECOMMENDED)

    def test_state_lists_choices_and_limits(self):
        p = settings_api.state()["posture"]
        self.assertEqual(p["choices"]["posture_gap_min"], [15, 20, 30, 45, 60, 90, 120])
        self.assertEqual(p["limits"]["posture_persist_min"], [1, 30])

    def test_a_new_coach_starts_with_the_stored_values(self):
        pc.set_setting("posture_gap_min", 60)
        pc.set_setting("posture_eye_on", False)
        c = self.coach()
        c.start()
        self.assertEqual((c.engine.gap_s, c.engine.eye_on), (3600.0, False))
        c.stop()

    def test_changes_reach_a_running_coach_without_a_restart(self):
        c = self.coach()
        c.start()
        eng = c.engine
        self.run_for(c, 200, SLOUCH)              # past the 3-minute default: a card
        self.assertEqual(len(self.break_cards()), 1)
        settings_api.handle({"op": "posture_set", "key": "posture_gap_min", "value": 15})
        self.assertIs(c.engine, eng)
        self.assertEqual(eng.gap_s, 900.0)
        self.run_for(c, 960, SLOUCH)              # 16 min later: the shorter gap lets the next one through (default 30 would not)
        self.assertEqual(len(self.break_cards()), 2)
        settings_api.handle({"op": "posture_set", "key": "posture_persist_min", "value": 10})
        self.assertEqual(eng.persist_s, 600.0)
        c.stop()

    def test_eye_break_can_be_switched_off_live(self):
        c = self.coach()
        c.start()
        settings_api.handle({"op": "posture_set", "key": "posture_eye_on", "value": False})
        self.run_for(c, 1500, GOOD)               # 25 minutes with no look away
        self.assertEqual(self.break_cards(), [])
        settings_api.handle({"op": "posture_set", "key": "posture_eye_on", "value": True})
        self.run_for(c, 10)
        self.assertEqual([x["posture"] for x in self.break_cards()], ["eyes"])
        c.stop()

    def test_eye_interval_follows_the_setting(self):
        pc.set_setting("posture_eye_min", 15)
        c = self.coach()
        c.start()
        self.run_for(c, 960, GOOD)                # 16 minutes
        self.assertEqual([x["posture"] for x in self.break_cards()], ["eyes"])
        c.stop()

    def test_the_switch_is_remembered_like_the_other_camera_switches(self):
        from camera import live, wanted
        wanted.add(pc.FEATURE_ID)
        self.assertIn(pc.FEATURE_ID, wanted.ids())
        self.assertTrue(live.is_continuous(pc.FEATURE_ID))
        row = next(r for r in settings_api.state()["features"] if r["id"] == pc.FEATURE_ID)
        self.assertTrue(row["continuous"])
        self.assertEqual(row["enabled"], True)


class PostureVoice(CoachCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp, "xdg")})
        env.start()
        self.addCleanup(env.stop)
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        feat.register_feature(pc.SPEC)
        saved_env = dict(router._env)
        router._env.update(emit=lambda ev, d: None, confirm=None, broker=self.broker, vision=FakeVision())
        self.addCleanup(router._env.update, saved_env)

    def test_parse(self):
        for text, mins in (("remind me about posture every hour", 60), ("posture reminders every 45 minutes", 45),
                           ("Hey Nimbus, remind me about my posture every 2 hours.", 120),
                           ("posture reminders every half an hour", 30), ("posture reminders every 90 mins", 90)):
            with self.subTest(text=text):
                self.assertEqual(pc.parse_frequency(text), mins)
                self.assertEqual(feat.match_phrase(text)[0].id, pc.FEATURE_ID)
        for text in ("remind me about posture", "remind me to drink water every hour", "posture reminders"):
            with self.subTest(text=text):
                self.assertIsNone(pc.parse_frequency(text))

    def test_voice_sets_it_and_it_is_remembered(self):
        self.assertTrue(router.route("remind me about posture every hour", sync=True))
        self.assertEqual(pc.get_settings()["posture_gap_min"], 60)
        self.assertTrue(router.route("posture reminders every 45 minutes", sync=True))
        self.assertEqual(pc.get_settings()["posture_gap_min"], 45)

    def test_voice_works_while_the_coach_is_off_and_applies_live_when_on(self):
        consent.revoke(pc.FEATURE_ID)            # settings phrases never open the camera, so they need no consent
        self.assertTrue(router.route("posture reminders every 20 minutes", sync=True))
        self.assertEqual(pc.get_settings()["posture_gap_min"], 20)
        consent.grant(pc.FEATURE_ID)
        c = self.coach()
        c.start()
        router.route("posture reminders every 90 minutes", sync=True)
        self.assertEqual(c.engine.gap_s, 5400.0)
        router.route("reset posture reminders", sync=True)
        self.assertEqual(c.engine.gap_s, 1800.0)
        self.assertEqual(pc.get_settings(), pc.RECOMMENDED)
        c.stop()

    def test_voice_out_of_range_is_refused(self):
        router.route("posture reminders every 3 minutes", sync=True)
        router.route("posture reminders every 10 hours", sync=True)
        self.assertEqual(pc.get_settings()["posture_gap_min"], 30)


if __name__ == "__main__":
    unittest.main()
