import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import ast
import datetime as dt
import socket
import sys
import types
import unittest
from unittest import mock

from camera import consent, kill
from camera import features as feat
from camera.errors import CameraError
from camera.features import presence_pause as pp
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

FID = pp.FEATURE_ID
REAL_LOAD_DETECTOR = pp.load_detector


class FakeMedia:
    """Players by id with a status; pause()/resume() mimic DaemonMedia's contract."""

    def __init__(self, **status):
        self.status = dict(status)
        self.pauses = 0
        self.resumes = []

    def pause(self):
        self.pauses += 1
        ids = [k for k, v in self.status.items() if v == "Playing"]
        for k in ids:
            self.status[k] = "Paused"
        return ids

    def resume(self, ids):
        self.resumes.append(list(ids))
        done = [k for k in ids if self.status.get(k) == "Paused"]
        for k in done:
            self.status[k] = "Playing"
        return done


class Script:
    """A face counter that returns a scripted number per sample (the last one repeats)."""

    def __init__(self, seq=()):
        self.seq = list(seq)
        self.calls = 0

    def feed(self, *seq):
        self.seq.extend(seq)

    def count(self, image):
        self.calls += 1
        return self.seq.pop(0) if len(self.seq) > 1 else (self.seq[0] if self.seq else 1)


class Presence(CamCase):
    def setUp(self):
        super().setUp()
        consent.grant(FID)
        self.start_wall = dt.datetime(2026, 12, 19, 10, 0, 0)
        self.t0 = self.clock()
        self.broker = self.make_broker()
        self.det = Script([1])
        self.media = FakeMedia(spotify="Playing")
        self.locks = 0
        self.mutes = []
        self.pres = []
        self.said = []
        self.call = False

    def lock(self):
        self.locks += 1

    def make(self, **kw):
        kw.setdefault("away_s", 20)
        w = pp.PresenceWatcher(self.broker, self.det, clock=self.clock, emit=lambda ev, d: self.pres.append((ev, d)),
                               wall=lambda: self.start_wall + dt.timedelta(seconds=self.clock() - self.t0),
                               media=self.media, lock_fn=self.lock, mute_tts=self.mutes.append,
                               call_active=lambda: self.call, say=self.said.append, **kw)
        self.addCleanup(w.stop)
        w.start()
        return w

    def second(self, w, n=1):
        """n seconds: the broker captures one frame a second and the watcher takes one sample."""
        for _ in range(n):
            self.pump(self.broker, 1.0)
            w.tick()

    def walk(self, w, counts):
        """One sample per count, consuming the script exactly (the last count repeats if more samples are taken)."""
        self.det.seq = list(counts)
        for _ in counts:
            self.second(w)


class Timings(Presence):
    def test_away_pauses_after_20_s_and_return_resumes_after_3_s(self):
        w = self.make()
        self.walk(w, [1, 1])
        self.assertEqual(self.media.pauses, 0)
        self.walk(w, [0] * 19)             # 19 s of nobody: not yet
        self.assertEqual(self.media.pauses, 0)
        self.walk(w, [0, 0])               # past 20 s
        self.assertEqual(self.media.pauses, 1)
        self.assertEqual(w.state, "away")
        self.assertEqual(self.mutes, [True])
        toast = [d for ev, d in self.pres if ev == "presence"][-1]
        self.assertTrue(toast["toast"])
        self.assertEqual(toast["toast_title"], "Paused while you were away")
        self.walk(w, [1, 1])               # back (2 samples) ...
        self.assertEqual(self.media.resumes, [])   # ... but not resumed until 3 s of staying
        self.walk(w, [1, 1])
        self.assertEqual(self.media.resumes, [])
        self.walk(w, [1, 1])
        self.assertEqual(self.media.resumes, [["spotify"]])
        self.assertEqual(self.media.status["spotify"], "Playing")
        self.assertEqual(self.mutes, [True, False])

    def test_away_seconds_setting_is_clamped(self):
        w = self.make(away_s=3)
        self.assertEqual(w.away_s, 10)
        self.assertEqual(w.set_away(500), 120)
        self.assertEqual(w.set_away("junk"), 20)

    def test_leaving_again_before_3_s_cancels_the_resume(self):
        w = self.make(away_s=10)
        self.walk(w, [0] * 13)
        self.assertEqual(self.media.pauses, 1)
        self.walk(w, [1, 1, 1])            # back for 1 s of staying
        self.walk(w, [0, 0, 0, 0])         # gone again
        self.assertEqual(self.media.resumes, [])
        self.assertEqual(self.media.pauses, 1)   # the second absence is too short for another pause
        self.assertEqual(w.state, "away")

    def test_returning_before_20_s_never_pauses(self):
        w = self.make()
        self.walk(w, [0] * 10 + [1, 1] + [1] * 10)
        self.assertEqual(self.media.pauses, 0)
        self.assertEqual(self.mutes, [])


class Hysteresis(Presence):
    def test_single_missed_detections_never_declare_away(self):
        w = self.make(away_s=10)
        self.walk(w, ([1, 0] * 20))        # a face every other second for 40 s
        self.assertEqual(w.state, "present")
        self.assertEqual(self.media.pauses, 0)

    def test_two_empty_samples_are_not_enough_and_three_are(self):
        w = self.make()
        self.walk(w, [1, 0, 0])
        self.assertEqual(w.state, "present")
        self.walk(w, [0])
        self.assertEqual(w.state, "away")

    def test_one_face_while_away_is_not_back_but_two_are(self):
        w = self.make(away_s=10)
        self.walk(w, [0] * 13)
        self.assertEqual(w.state, "away")
        self.walk(w, [1])
        self.assertEqual(w.state, "away")
        self.walk(w, [0, 1])               # the lone face was a blip: still away
        self.assertEqual(w.state, "away")
        self.walk(w, [1, 1])
        self.assertEqual(w.state, "present")

    def test_a_missing_frame_is_not_an_absence(self):
        w = self.make()
        self.det.seq = [1]
        self.second(w)
        for _ in range(30):                # the camera gives nothing: time passes, no sample
            self.clock.advance(1.0)
            w.tick()
        self.assertEqual(w.state, "present")
        self.assertEqual(self.media.pauses, 0)


class ResumeOnlyWhatWePaused(Presence):
    def test_media_the_user_had_already_paused_stays_paused(self):
        self.media.status = {"spotify": "Paused"}
        w = self.make(away_s=10)
        self.walk(w, [0] * 13)
        self.assertEqual(w.paused_ids, [])
        self.assertEqual(self.mutes, [True])      # speech is still muted
        toast = [d for ev, d in self.pres if ev == "presence"][-1]
        self.assertFalse(toast["toast"])          # nothing was paused, so no card
        self.walk(w, [1] * 6)
        self.assertEqual(self.media.resumes, [])
        self.assertEqual(self.media.status["spotify"], "Paused")
        self.assertEqual(self.mutes, [True, False])

    def test_only_the_player_nimbus_paused_is_resumed(self):
        self.media.status = {"spotify": "Playing", "firefox": "Paused"}
        w = self.make(away_s=10)
        self.walk(w, [0] * 13 + [1] * 6)
        self.assertEqual(self.media.resumes, [["spotify"]])
        self.assertEqual(self.media.status, {"spotify": "Playing", "firefox": "Paused"})

    def test_resume_button_plays_what_was_paused_once(self):
        w = self.make(away_s=10)
        self.walk(w, [0] * 13)
        self.assertEqual(w.resume_now(), ["spotify"])
        self.assertEqual(w.resume_now(), [])      # nothing left to resume
        self.assertEqual(self.media.resumes, [["spotify"]])

    def test_daemon_media_does_not_resume_over_something_the_user_started(self):
        d = types.SimpleNamespace(WIN=False, calls=[], players=[{"bus": "a", "status": "Paused"}, {"bus": "b", "status": "Playing"}])
        d.mpris_players = lambda: d.players
        d.run = lambda *a, **k: d.calls.append(a)
        d.media_control = lambda a, h="": d.calls.append(("media_control", a))
        with mock.patch.dict(sys.modules, {"nimbusd": d}):
            m = pp.DaemonMedia()
            self.assertEqual(m.resume(["a"]), [])
            d.players = [{"bus": "a", "status": "Paused"}, {"bus": "b", "status": "Paused"}]
            self.assertEqual(m.resume(["a"]), ["a"])
            self.assertEqual(len(d.calls), 1)
            d.players = [{"bus": "a", "status": "Playing"}]
            d.calls.clear()
            self.assertEqual(m.pause(), ["a"])
            self.assertEqual(d.calls, [("media_control", "pause")])

    def test_daemon_media_without_a_daemon_does_nothing(self):
        with mock.patch.dict(sys.modules, {"nimbusd": None, "__main__": types.SimpleNamespace()}):
            m = pp.DaemonMedia()
            self.assertEqual((m.pause(), m.resume(["x"])), ([], []))


class LockOption(Presence):
    def test_lock_is_off_by_default(self):
        w = self.make()
        self.assertFalse(w.lock_on)
        self.walk(w, [0] * 200)
        self.assertEqual(self.locks, 0)

    def test_lock_runs_once_after_120_s_not_repeatedly(self):
        w = self.make(lock_on=True)
        self.walk(w, [0] * 119)
        self.assertEqual(self.locks, 0)
        self.walk(w, [0] * 5)
        self.assertEqual(self.locks, 1)
        self.walk(w, [0] * 300)
        self.assertEqual(self.locks, 1)

    def test_lock_can_run_again_after_a_real_return(self):
        w = self.make(lock_on=True)
        self.walk(w, [0] * 125 + [1] * 5 + [0] * 125)
        self.assertEqual(self.locks, 2)

    def test_nothing_ever_unlocks_and_return_does_not_touch_the_lock(self):
        w = self.make(lock_on=True)
        self.walk(w, [0] * 125 + [1] * 10)
        self.assertEqual(self.locks, 1)
        self.assertFalse(any("unlock" in n.lower() for n in dir(pp)))

    def test_default_lock_command_per_platform(self):
        with mock.patch("subprocess.run") as run, mock.patch.object(sys, "platform", "linux"):
            pp.default_lock()
        run.assert_called_once()
        self.assertEqual(run.call_args[0][0], ["loginctl", "lock-session"])
        fake = types.SimpleNamespace(windll=types.SimpleNamespace(user32=types.SimpleNamespace(LockWorkStation=mock.Mock())))
        with mock.patch.object(sys, "platform", "win32"), mock.patch.dict(sys.modules, {"ctypes": fake}):
            pp.default_lock()
        fake.windll.user32.LockWorkStation.assert_called_once_with()


class StopsAndPrivacy(Presence):
    def test_kill_drops_the_lease_and_stops(self):
        w = self.make()
        self.second(w, 2)
        self.assertEqual(len(self.broker.active_leases()), 1)
        self.assertEqual(self.broker.active_leases()[0]["feature_id"], FID)
        kill.trip()
        self.assertEqual(self.broker.active_leases(), [])
        self.assertFalse(w.running)
        self.assertEqual(w.tick(), "off")
        self.assertTrue(self.caps[0].closed)
        self.assertEqual(self.pres[-1][1]["state"], "off")

    def test_taking_the_permission_back_stops_it_and_unmutes(self):
        w = self.make(away_s=10)
        self.walk(w, [0] * 13)
        self.assertTrue(w.tts_muted)
        consent.revoke(FID)
        self.assertFalse(w.running)
        self.assertEqual(self.broker.active_leases(), [])
        self.assertFalse(w.tts_muted)

    def test_stop_unmutes_and_releases_the_camera(self):
        w = self.make(away_s=10)
        self.walk(w, [0] * 13)
        w.stop("stopped")
        self.assertEqual(self.mutes, [True, False])
        self.assertEqual(self.broker.active_leases(), [])
        self.assertEqual(self.media.status["spotify"], "Paused")   # stays paused; the toast's Resume still works
        self.assertEqual(w.resume_now(), ["spotify"])

    def test_stops_at_midnight(self):
        self.start_wall = dt.datetime(2026, 12, 19, 23, 59, 50)
        w = self.make()
        self.walk(w, [1] * 5)
        self.assertTrue(w.running)
        self.walk(w, [1] * 10)
        self.assertFalse(w.running)
        self.assertEqual(w.stop_reason, "midnight")
        self.assertEqual(self.broker.active_leases(), [])
        self.assertTrue(self.said)

    def test_no_call_app_no_watching(self):
        w = self.make(away_s=10)
        self.call = True
        self.walk(w, [0] * 40)
        self.assertEqual(self.media.pauses, 0)
        self.assertEqual(self.broker.active_leases(), [])   # the camera is not even open during a call
        self.assertEqual(self.det.calls, 0)
        self.assertEqual(w.tick(), "call")
        self.call = False
        self.clock.advance(6)
        self.walk(w, [0] * 3)                # counting starts fresh after the call
        self.assertEqual(self.media.pauses, 0)
        self.assertEqual(len(self.broker.active_leases()), 1)

    def test_a_lost_camera_ends_the_watch(self):
        w = self.make()
        for _ in range(pp.NO_FRAME_STOP + 1):
            self.clock.advance(1.0)
            w.tick()
        self.assertFalse(w.running)
        self.assertEqual(w.stop_reason, "camera lost")

    def test_start_needs_consent_and_a_clear_switch(self):
        w = pp.PresenceWatcher(self.broker, self.det, clock=self.clock, emit=lambda *a: None, media=self.media)
        consent.revoke(FID)
        with self.assertRaisesRegex(CameraError, "no consent"):
            w.start()
        consent.grant(FID)
        kill.trip()
        with self.assertRaisesRegex(CameraError, "killed"):
            w.start()
        self.assertEqual(self.broker.active_leases(), [])

    def test_no_images_or_history_are_kept(self):
        w = self.make()
        self.walk(w, [1, 0, 0, 0, 1, 1])
        for name, val in vars(w).items():
            self.assertNotIn("Frame", type(val).__name__, name)
            self.assertNotIn("ndarray", type(val).__name__, name)
        self.assertFalse([k for k in vars(w) if "history" in k or "log" in k])

    def test_module_never_imports_a_network_library(self):
        with open(pp.__file__, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        names = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names.update(a.name.split(".")[0] for a in n.names)
            elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
                names.add(n.module.split(".")[0])
        self.assertFalse(names & {"socket", "urllib", "http", "requests", "httpx", "aiohttp", "websocket", "ssl", "ftplib", "smtplib"}, names)

    def test_a_whole_session_makes_no_socket_use(self):
        def boom(*a, **k):
            raise AssertionError("network access")
        with mock.patch.object(socket, "socket", boom), mock.patch.object(socket, "create_connection", boom), \
                mock.patch.object(socket, "getaddrinfo", boom):
            w = self.make(lock_on=True)
            self.walk(w, [1, 1] + [0] * 125 + [1] * 6)
            w.stop()
        self.assertEqual(self.locks, 1)


class Phrases(CamCase):
    def test_phrases_route_to_the_feature(self):
        for text in ("pause when I leave", "Pause the music when I step away", "watch for me leaving", "lock when I leave",
                     "lock the screen when I leave", "stop watching", "hey nimbus, stop watching", "don't lock when I leave"):
            with self.subTest(text=text):
                hit = feat.match_phrase(text)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[0].id, FID)

    def test_other_requests_do_not_match(self):
        for text in ("stop watching youtube", "pause", "lock the screen", "when I leave remind me to call", "watch this video"):
            with self.subTest(text=text):
                hit = feat.match_phrase(text)
                self.assertTrue(hit is None or hit[0].id != FID)

    def test_spec_is_local_only_and_named_for_the_ui(self):
        s = pp.SPEC
        self.assertEqual((s.title, s.icon, s.cloud_capable, s.needs_vision, s.default_fps), ("Presence", "person", False, False, 1))
        self.assertEqual(pp.CAPTION, "Pauses when you step away")
        self.assertIs(feat.registry[FID], s)


class RunPhrases(CamCase):
    def setUp(self):
        super().setUp()
        consent.grant(FID)
        self.broker = self.make_broker()
        self.said = []
        self.det = Script([1])
        pp._reset_watcher()
        self.addCleanup(pp._reset_watcher)
        p = mock.patch.object(pp, "load_detector", return_value=self.det)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(pp, "default_call_active", return_value=False)
        p.start()
        self.addCleanup(p.stop)
        self.ctx = feat.FeatureContext(broker=self.broker, vision=None, say=self.said.append, card=lambda c: None, draw=lambda d: None,
                                       status=lambda t: None, confirm=lambda q: False, settings=lambda k, d=None: d)

    def test_pause_when_i_leave_starts_without_locking(self):
        r = pp.run(self.ctx, "pause when I leave")
        self.addCleanup(pp.stop_watching)
        self.assertTrue(r.ok)
        w = pp._watcher
        self.assertTrue(w.running)
        self.assertFalse(w.lock_on)
        self.assertEqual(len(self.broker.active_leases()), 1)
        self.assertNotIn("lock", self.said[-1].lower())

    def test_lock_when_i_leave_is_a_separate_sub_option(self):
        pp.run(self.ctx, "pause when I leave")
        self.addCleanup(pp.stop_watching)
        self.assertFalse(pp._watcher.lock_on)
        pp.run(self.ctx, "lock when I leave")
        self.assertTrue(pp._watcher.lock_on)
        self.assertEqual(len(self.broker.active_leases()), 1)   # same watch, still one lease
        pp.run(self.ctx, "don't lock when I leave")
        self.assertFalse(pp._watcher.lock_on)
        self.assertTrue(pp._watcher.running)

    def test_stop_watching_is_the_off_alias(self):
        pp.run(self.ctx, "watch for me leaving")
        self.assertTrue(pp._watcher.running)
        pp.run(self.ctx, "stop watching")
        self.assertFalse(pp._watcher.running)
        self.assertEqual(self.broker.active_leases(), [])

    def test_no_detector_gives_the_install_hint_and_opens_nothing(self):
        pp._reset_watcher()
        with mock.patch.object(pp, "load_detector", side_effect=CameraError(pp.INSTALL_HINT)):
            with self.assertRaisesRegex(CameraError, "pip install"):
                pp.run(self.ctx, "pause when I leave")
        self.assertEqual(self.factory_calls, 0)

    def test_load_detector_without_libraries_asks_instead_of_installing(self):
        with mock.patch.dict(sys.modules, {"mediapipe": None, "cv2": None}):
            with self.assertRaisesRegex(CameraError, "does not install"):
                REAL_LOAD_DETECTOR()

    def test_settings_buttons_resume_and_stop(self):
        from camera import settings_api
        pp.run(self.ctx, "pause when I leave")
        w = pp._watcher
        w.paused_ids = ["x"]
        w.media = FakeMedia(x="Paused")
        with mock.patch.object(feat, "discover", return_value=[]):
            settings_api.handle({"op": "presence_resume"})
            self.assertEqual(w.media.status["x"], "Playing")
            settings_api.handle({"op": "presence_stop"})
        self.assertFalse(w.running)
        self.assertEqual(self.broker.active_leases(), [])

    def test_resume_and_stop_helpers_are_safe_with_no_watcher(self):
        pp._reset_watcher()
        self.assertEqual(pp.resume_now(), [])
        pp.stop_watching()


if __name__ == "__main__":
    unittest.main()


class NoBootStart(unittest.TestCase):
    def test_no_boot_hook_the_camera_only_opens_when_the_user_asks(self):
        self.assertIsNone(pp.SPEC.start_loop)
