import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime
import os
import stat
import sys
import unittest
from tests import tmp_profile
from unittest import mock

from camera import consent, kill, ledger, router, settings_api
from camera import features as feat
from camera.broker import CameraBroker
from camera.fakes import FakeCapture, FakeClock
from camera.features import FeatureContext, FeatureSpec, Result, camera_ledger
from camera.ledger import Ledger
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase
from tests.winpaths import assert_mode, make_symlink  # noqa: E402

NOON = datetime.datetime(2026, 12, 19, 12, 0, 0).timestamp()
POSIX = sys.platform != "win32"


class LedgerCase(CamCase):
    def setUp(self):
        super().setUp()
        self.ledger_file = os.path.join(self.tmp, "camera_ledger.json")
        env = mock.patch.dict(os.environ, {**tmp_profile.profile_env(self.tmp), "NIMBUS_CAMERA_LEDGER": self.ledger_file})
        env.start()
        self.addCleanup(env.stop)
        self.wall = FakeClock(NOON)
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        for fid, title in (("look", "Look at this"), ("posture", "Posture")):
            feat.register_feature(FeatureSpec(id=fid, title=title, icon="x", default_fps=1, phrases=[], needs_vision=True,
                                              cloud_capable=True, run=lambda c, t: Result()))
            consent.grant(fid)

    def tick(self, dt):
        self.clock.advance(dt)
        self.wall.advance(dt)

    def attached(self, **kw):
        b = self.make_broker()
        led = Ledger(wall=self.wall, **kw)
        led.attach(b)
        return b, led

    def row(self, led, fid):
        return next(s for s in led.summary() if s["feature_id"] == fid)


class Counting(LedgerCase):
    def test_counts_across_scripted_leases(self):
        b, led = self.attached()
        with b.lease("look", "p"):
            self.tick(10)
        self.tick(100)
        with b.lease("look", "p"):
            self.tick(5)
        with b.lease("posture", "p"):
            self.tick(3)
        look, posture = self.row(led, "look"), self.row(led, "posture")
        self.assertEqual((look["leases_opened"], look["total_seconds"], look["cloud_seconds"]), (2, 15.0, 0.0))
        self.assertEqual((posture["leases_opened"], posture["total_seconds"]), (1, 3.0))
        self.assertEqual(led.summary()[0]["feature_id"], "posture")   # most recently used first
        self.assertEqual(led.active(), [])

    def test_active_while_a_lease_is_open(self):
        b, led = self.attached()
        ls = b.lease("look", "p")
        self.assertEqual(led.active(), ["look"])
        ls.close()
        self.assertEqual(led.active(), [])

    def test_overlapping_leases_each_count(self):
        b, led = self.attached()
        a, c = b.lease("look", "p"), b.lease("look", "q")
        self.tick(4)
        a.close()
        self.tick(2)
        c.close()
        self.assertEqual(self.row(led, "look")["total_seconds"], 10.0)
        self.assertEqual(self.row(led, "look")["leases_opened"], 2)

    def test_cloud_seconds_start_when_frames_go_out(self):
        b, led = self.attached()
        with b.lease("look", "p"):
            self.tick(2)
            b.mark_cloud("look")
            self.tick(4)
        r = self.row(led, "look")
        self.assertEqual((r["total_seconds"], r["cloud_seconds"]), (6.0, 4.0))

    def test_cloud_seconds_stop_when_cloud_consent_is_withdrawn(self):
        b, led = self.attached()
        consent.set_cloud("look", True, ack={"model": "m", "host": "h"})
        with b.lease("look", "p"):
            b.mark_cloud("look")
            self.tick(3)
            consent.set_cloud("look", False)
            self.tick(5)
        r = self.row(led, "look")
        self.assertEqual((r["total_seconds"], r["cloud_seconds"]), (8.0, 3.0))

    def test_kill_closes_the_count(self):
        b, led = self.attached()
        b.lease("look", "p")
        self.tick(7)
        kill.trip("test")
        self.assertEqual(self.row(led, "look")["total_seconds"], 7.0)
        self.assertEqual(led.active(), [])

    def test_revoking_consent_closes_the_count(self):
        b, led = self.attached()
        b.lease("posture", "p")
        self.tick(2)
        consent.revoke("posture")
        self.assertEqual(self.row(led, "posture")["total_seconds"], 2.0)
        self.assertEqual(led.active(), [])

    def test_a_refused_lease_is_not_counted(self):
        b, led = self.attached()
        consent.revoke("look")
        with self.assertRaises(Exception):
            b.lease("look", "p")
        self.assertEqual(led.summary(), [])

    def test_events_carry_no_purpose_or_frame(self):
        b = self.make_broker()
        seen = []
        b.add_observer(seen.append)
        with b.lease("look", "my secret purpose"):
            self.tick(1)
            b.step()
        self.assertEqual([e["event"] for e in seen], ["open", "close"])
        self.assertNotIn("secret", repr(seen))
        self.assertEqual(set(seen[0]), {"event", "lease_id", "feature_id"})

    def test_a_failing_observer_changes_nothing(self):
        b = self.make_broker()
        b.add_observer(lambda ev: 1 / 0)
        led = Ledger(wall=self.wall)
        led.attach(b)
        with b.lease("look", "p"):
            self.tick(1)
        self.assertEqual(self.row(led, "look")["leases_opened"], 1)
        self.assertEqual(self.caps[0].closed, False)   # grace window, not an observer problem
        self.tick(2)
        b.step()
        self.assertTrue(self.caps[0].closed)

    def test_detach_stops_counting(self):
        b, led = self.attached()
        led.detach()
        with b.lease("look", "p"):
            pass
        self.assertEqual(led.summary(), [])


class Rollup(LedgerCase):
    def test_a_lease_across_midnight_is_split_by_day(self):
        self.wall.t = datetime.datetime(2026, 12, 19, 23, 59, 50).timestamp()
        b, led = self.attached()
        with b.lease("look", "p"):
            self.tick(12)
            b.mark_cloud("look")
            self.tick(8)
        days = {r["date"]: r for r in led.rows()}
        self.assertEqual(sorted(days), ["2026-12-19", "2026-12-20"])
        self.assertEqual(days["2026-12-19"]["leases_opened"], 1)
        self.assertEqual(days["2026-12-20"]["leases_opened"], 0)
        self.assertAlmostEqual(days["2026-12-19"]["total_seconds"], 10.0)
        self.assertAlmostEqual(days["2026-12-20"]["total_seconds"], 10.0)
        self.assertAlmostEqual(days["2026-12-19"]["cloud_seconds"], 0.0)
        self.assertAlmostEqual(days["2026-12-20"]["cloud_seconds"], 8.0)
        self.assertEqual(self.row(led, "look")["leases_opened"], 1)

    def test_same_day_leases_share_one_row(self):
        b, led = self.attached()
        for _ in range(3):
            with b.lease("look", "p"):
                self.tick(1)
            self.tick(60)
        self.assertEqual(len(led.rows()), 1)

    def test_old_days_are_dropped(self):
        b, led = self.attached()
        with b.lease("look", "p"):
            self.tick(1)
        self.wall.advance((ledger.KEEP_DAYS + 2) * 86400)
        with b.lease("posture", "p"):
            self.tick(1)
        self.assertEqual([r["feature_id"] for r in led.rows()], ["posture"])

    def test_rows_hold_only_counters(self):
        b, led = self.attached()
        with b.lease("look", "p"):
            self.tick(1)
        self.assertEqual(set(led.rows()[0]), {"feature_id", "date", "leases_opened", "total_seconds", "cloud_seconds", "last_used_ts"})


class Persistence(LedgerCase):
    def test_off_by_default_no_file(self):
        b, led = self.attached()
        with b.lease("look", "p"):
            self.tick(2)
        self.assertFalse(led.persist)
        self.assertFalse(os.path.exists(self.ledger_file))
        self.assertFalse(ledger.get_ledger().persist)
        ledger._reset_ledger()
        self.assertFalse(os.path.exists(self.ledger_file))

    @unittest.skipUnless(POSIX, "file modes")
    def test_on_writes_a_private_file_with_counters_only(self):
        b, led = self.attached(persist=True)
        assert_mode(self, self.ledger_file, 0o600)
        with b.lease("look", "my secret purpose"):
            self.tick(2)
        assert_mode(self, self.ledger_file, 0o600)
        with open(self.ledger_file, encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("secret", text)
        self.assertIn('"look"', text)
        led2 = Ledger(wall=self.wall, persist=True)
        self.assertEqual(led2.summary()[0]["total_seconds"], 2.0)

    def test_turning_it_off_deletes_the_file(self):
        _, led = self.attached(persist=True)
        self.assertTrue(os.path.exists(self.ledger_file))
        led.set_persist(False)
        self.assertFalse(os.path.exists(self.ledger_file))

    def test_a_damaged_file_is_ignored(self):
        with open(self.ledger_file, "w") as f:
            f.write('{"days": [{"feature_id": 5}, "x", {"feature_id": "a", "date": "bad"}, '
                    '{"feature_id": "a", "date": "2026-12-01", "leases_opened": "many"}]}')
        led = Ledger(wall=self.wall, persist=True)
        self.assertEqual(led.summary(), [])

    def test_clear_deletes_file_and_counters(self):
        b, led = self.attached(persist=True)
        with b.lease("look", "p"):
            self.tick(2)
        led.clear()
        self.assertEqual(led.summary(), [])
        self.assertFalse(os.path.exists(self.ledger_file))


class Commands(LedgerCase):
    def setUp(self):
        super().setUp()
        self.cards, self.said = [], []
        self.broker = self.make_broker()
        self.led = Ledger(wall=self.wall)
        self.led.attach(self.broker)
        p = mock.patch.object(ledger, "_ledger", self.led)
        p.start()
        self.addCleanup(p.stop)
        self.ctx = FeatureContext(broker=self.broker, vision=None, say=self.said.append, card=self.cards.append,
                                  draw=lambda d: None, status=lambda s: None, confirm=lambda q: False,
                                  settings=lambda k, d=None: d)
        saved = dict(router._env)
        router._env.update(emit=lambda ev, d: {"card": self.cards, "say": self.said}.get(ev, []).append(d),
                           confirm=None, broker=self.broker, vision=None)
        self.addCleanup(router._env.update, saved)
        camera_ledger.register()

    def test_headline_off_then_on(self):
        c = camera_ledger.run(self.ctx, "camera status").card
        self.assertEqual((c["headline"], c["icon"], c["tone"], c["title"]), ("Camera is off", "shield", "cyan", "Camera use"))
        ls = self.broker.lease("look", "p")
        c = camera_ledger.run(self.ctx, "is the camera on").card
        self.assertEqual(c["headline"], "Camera is on for Look at this")
        ls.close()

    def test_headline_off_when_killed(self):
        self.broker.lease("look", "p")
        kill.trip("t")
        self.assertEqual(camera_ledger.run(self.ctx, "camera status").card["headline"], "Camera is off")

    def test_tiles_show_last_used_count_seconds_and_cloud_only_when_used(self):
        with self.broker.lease("look", "p"):
            self.tick(65)
            self.broker.mark_cloud("look")
            self.tick(5)
        with self.broker.lease("posture", "p"):
            self.tick(3)
        tiles = {t["id"]: t for t in camera_ledger.run(self.ctx, "camera history").card["tiles"]}
        self.assertEqual(tiles["look"]["count"], 1)
        self.assertEqual(tiles["look"]["seconds"], "1 min 10 s")
        self.assertTrue(tiles["look"]["cloud"])
        self.assertEqual(tiles["look"]["cloud_seconds"], "5 s")
        self.assertTrue(tiles["look"]["last_used"].startswith("Today "))
        self.assertFalse(tiles["posture"]["cloud"])
        self.assertEqual(tiles["posture"]["title"], "Posture")

    def test_empty_history(self):
        c = camera_ledger.run(self.ctx, "what used the camera").card
        self.assertEqual(c["tiles"], [])
        self.assertIn("Nothing has used the camera", c["sub"])

    def test_phrases_route_without_any_consent_and_never_open_the_camera(self):
        consent.revoke("look")
        consent.revoke("posture")
        for phrase in ("what used the camera", "what has used my camera?", "camera history", "camera status",
                       "is the camera on", "run a camera self test", "camera self-test", "clear camera history"):
            with self.subTest(phrase=phrase):
                self.cards.clear()
                self.assertTrue(router.route(phrase, sync=True))
                self.assertEqual(self.cards[-1]["title"], "Camera use" if "test" not in phrase else "Camera self test")
        self.assertEqual(self.factory_calls, 0)

    def test_other_phrases_are_not_taken(self):
        for phrase in ("what is the weather", "turn the camera on the left", "set a timer"):
            self.assertFalse(router.route(phrase, sync=True), phrase)

    def test_history_cleared_on_command(self):
        with self.broker.lease("look", "p"):
            self.tick(2)
        self.assertTrue(router.route("clear camera history", sync=True))
        self.assertEqual(self.led.summary(), [])
        self.assertIn("cleared", self.cards[-1]["text"])

    def test_kill_still_wins(self):
        router.route("camera off", sync=True)
        self.assertTrue(kill.is_tripped())

    def test_no_consent_toggle_for_the_ledger(self):
        with mock.patch.object(feat, "discover", return_value=[]):
            st = settings_api.handle({"op": "state"})
            self.assertNotIn("camera-ledger", [f["id"] for f in st["features"]])
            self.assertIn("Unknown", settings_api.handle({"op": "grant", "feature": "camera-ledger"})["error"])
        self.assertFalse(consent.is_granted("camera-ledger"))

    def test_settings_persist_and_clear(self):
        with mock.patch.object(feat, "discover", return_value=[]):
            self.assertFalse(settings_api.handle({"op": "state"})["ledger"]["persist"])
            self.assertTrue(settings_api.handle({"op": "ledger_persist", "on": True})["ledger"]["persist"])
            self.assertTrue(os.path.exists(self.ledger_file))
            from camera import config
            self.assertTrue(config.load()["ledger_persist"])
            settings_api.handle({"op": "ledger_clear"})
            self.assertFalse(os.path.exists(self.ledger_file))
            self.assertFalse(settings_api.handle({"op": "ledger_persist", "on": False})["ledger"]["persist"])


class Proc(unittest.TestCase):
    def make_tree(self, tmp):
        root = os.path.join(tmp, "proc")

        def proc(pid, comm, targets):
            os.makedirs(os.path.join(root, str(pid), "fd"))
            with open(os.path.join(root, str(pid), "comm"), "w") as f:
                f.write(comm + "\n")
            for i, t in enumerate(targets):
                make_symlink(t, os.path.join(root, str(pid), "fd", str(i + 3)))
        proc(100, "zoom", ["/dev/null", "/dev/video0"])
        proc(101, "obs", ["/dev/video2"])
        proc(102, "bash", ["/dev/pts/0"])
        proc(103, "nimbusd", ["/dev/video0"])
        proc(os.getpid(), "python3", ["/dev/video0"])
        os.makedirs(os.path.join(root, "self"))
        os.makedirs(os.path.join(root, "104"))   # no fd dir: not readable
        return root

    @unittest.skipUnless(POSIX, "symlinks")
    def test_lists_only_other_processes_by_name(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ledger.scan_video_holders(self.make_tree(tmp)), ["obs", "zoom"])

    def test_windows_skips(self):
        self.assertIsNone(ledger.scan_video_holders(platform="win32"))

    def test_missing_proc_is_empty(self):
        self.assertEqual(ledger.scan_video_holders("/nonexistent-proc"), [] if POSIX else None)


class SpyCapture(FakeCapture):
    def close(self):   # a capture that never lets go
        pass


class Suppressed(CameraBroker):
    def _publish(self, strict):   # the indicator event is swallowed
        return True


class SelfTest(LedgerCase):
    def run_test(self, **kw):
        kw.setdefault("config_dir", self.tmp)
        return ledger.run_selftest(**kw)

    def failed(self, res):
        return [c["label"] for c in res["checks"] if not c["ok"]]

    def test_a_real_camera_off_during_the_self_test_is_not_lost(self):
        import threading

        class Tripper(FakeCapture):
            started = None

            def read(self):
                if Tripper.started is None:
                    Tripper.started = threading.Thread(target=kill.trip, args=("real",))
                    Tripper.started.start()
                return super().read()

        res = self.run_test(capture_cls=Tripper)
        Tripper.started.join(timeout=5)
        self.assertFalse(Tripper.started.is_alive())
        self.assertTrue(kill.is_tripped(), "the user's kill switch must land on the real consent file")
        self.assertTrue(res["checks"])

    def test_passes_on_a_healthy_fake_setup(self):
        res = self.run_test()
        self.assertEqual(self.failed(res), [])
        self.assertTrue(res["passed"])
        self.assertGreaterEqual(len(res["checks"]), 8)

    def test_fails_when_a_spy_capture_is_left_open(self):
        res = self.run_test(capture_cls=SpyCapture)
        self.assertFalse(res["passed"])
        self.assertIn("Camera closes after the last lease ends", self.failed(res))

    def test_fails_when_the_indicator_is_suppressed(self):
        res = self.run_test(broker_cls=Suppressed)
        self.assertFalse(res["passed"])
        self.assertIn("Indicator is emitted before the camera opens", self.failed(res))

    def test_leaves_the_users_state_alone(self):
        consent.grant("look")
        kl, cl = list(kill._listeners), list(consent._listeners)
        before = os.environ["NIMBUS_CAMERA_CONSENT"]
        self.run_test()
        self.assertEqual(os.environ["NIMBUS_CAMERA_CONSENT"], before)
        self.assertFalse(kill.is_tripped())
        self.assertTrue(consent.is_granted("look"))
        self.assertEqual((kill._listeners, consent._listeners), (kl, cl))
        self.assertFalse(consent.is_granted("selftest"))

    def test_declines_while_a_feature_holds_the_camera(self):
        b = self.make_broker()
        b.lease("look", "p")
        res = self.run_test(real_broker=b)
        self.assertTrue(res["busy"])
        self.assertEqual(res["checks"], [])

    def test_never_reads_a_real_device(self):
        with mock.patch("camera.devices.list_devices", side_effect=AssertionError("real device listed")), \
                mock.patch("camera.devices.open_device", side_effect=AssertionError("real device opened")):
            self.assertTrue(self.run_test()["passed"])

    def test_fails_when_an_image_sits_in_the_config_folder(self):
        with open(os.path.join(self.tmp, "oops.dat"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + b"0" * 20)
        res = self.run_test()
        self.assertIn("No image files in the Nimbus config folder", self.failed(res))

    def test_image_scan_reads_headers_only_and_knows_formats(self):
        for name, head in (("a", b"\xff\xd8\xff\xe0"), ("b", b"GIF89a"), ("c", b"RIFF\0\0\0\0WEBPVP8 "), ("d", b"hello"), ("e", b"")):
            with open(os.path.join(self.tmp, name), "wb") as f:
                f.write(head)
        self.assertEqual(sorted(ledger.scan_for_images(self.tmp)), ["a", "b", "c"])

    @unittest.skipUnless(POSIX, "file modes")
    def test_fails_when_the_consent_file_is_readable_by_others(self):
        os.chmod(os.environ["NIMBUS_CAMERA_CONSENT"], 0o644)
        self.assertIn("Consent file is private (mode 600)", self.failed(self.run_test()))

    @unittest.skipUnless(POSIX, "file modes")
    def test_fails_when_the_history_file_is_readable_by_others(self):
        Ledger(wall=self.wall, persist=True)
        os.chmod(self.ledger_file, 0o666)
        self.assertIn("History file is private (mode 600)", self.failed(self.run_test()))

    def test_card_has_rows_holders_and_headline(self):
        res = {"checks": [{"ok": True, "label": "A", "note": ""}, {"ok": False, "label": "B", "note": "x"}], "passed": False}
        c = camera_ledger.selftest_card(res, ["zoom"], False)
        self.assertEqual(c["headline"], "1 of 2 checks failed")
        self.assertEqual(c["holders"], ["zoom"])
        self.assertEqual((c["icon"], c["tone"], c["mode"]), ("shield", "cyan", "selftest"))
        ok = camera_ledger.selftest_card({"checks": [{"ok": True, "label": "A"}], "passed": True}, [], False)
        self.assertEqual(ok["headline"], "All 1 checks passed")
        self.assertIsNone(ok["holders"])
        self.assertIn("Windows", camera_ledger.selftest_card(res, None, False)["holders_note"])

    def test_feature_runs_the_self_test_through_the_router(self):
        cards = []
        router._env.update(emit=lambda ev, d: cards.append(d) if ev == "card" else None, broker=self.make_broker())
        self.addCleanup(router._env.update, {"emit": None, "broker": None})
        camera_ledger.register()
        with mock.patch.object(ledger, "run_selftest", return_value={"checks": [{"ok": True, "label": "A"}], "passed": True}):
            self.assertTrue(router.route("run a camera self test", sync=True))
        self.assertEqual(cards[-1]["mode"], "selftest")


if __name__ == "__main__":
    unittest.main()
