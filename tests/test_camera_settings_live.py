import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
import unittest
from unittest import mock

from camera import consent, deps, kill, live, models, router, settings_api, wanted
from camera import features as feat
from camera.features import FeatureSpec, Result
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E402  (camera_testkit sits beside this file)
from camera_testkit import CamCase


class Live(CamCase):
    def setUp(self):
        super().setUp()
        saved, saved_env = dict(feat.registry), dict(router._env)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved), router._env.update(saved_env)))
        feat.registry.clear()
        self.ran, self.leases, self.said = [], [], []

        def mk(fid, phrases):
            def run(ctx, text):
                self.ran.append((fid, text))
                if text in ("enable gestures", "start posture coach", "pause when I leave"):
                    self.leases.append({"feature_id": fid, "purpose": "x", "fps": 1, "cloud": False})
                    ctx.say("on")
                else:
                    self.leases[:] = [l for l in self.leases if l["feature_id"] != fid]
                return Result(ok=True, text="ok")
            return feat.register_feature(FeatureSpec(id=fid, title=fid, icon="x", default_fps=1, phrases=phrases,
                                                     needs_vision=False, cloud_capable=False, run=run, description="d"))
        mk("gesture-keys", [r"enable gestures", r"gestures off"])
        mk("posture-coach", [r"start posture coach", r"stop posture coach"])
        mk("look-at-this", [r"what am i holding"])
        mk("sketch-to-ui", [r"turn this sketch"])
        self.broker = mock.Mock()
        self.broker.active_leases = lambda block_s=None: list(self.leases)
        p = mock.patch.object(live, "thread_alive", lambda fid: any(l["feature_id"] == fid for l in self.leases)); p.start(); self.addCleanup(p.stop)   # the fakes have no thread: a lease stands in for it
        router._env.update(emit=lambda ev, d: self.said.append((ev, d)), broker=self.broker, confirm=None, vision=None)
        for target, val in ((feat, "discover"), ):
            p = mock.patch.object(feat, "discover", return_value=[]); p.start(); self.addCleanup(p.stop)
        self.deps = {"cv2": True, "mediapipe": True}
        p = mock.patch.object(models, "missing", lambda names=None: []); p.start(); self.addCleanup(p.stop)   # not the real models folder
        p = mock.patch.object(deps, "have", lambda m: self.deps.get(m, False)); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(deps, "camera_count", lambda: 1); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(live, "START_WAIT_S", 3.0); p.start(); self.addCleanup(p.stop)
        deps._st.update(installing=False, error="")

    def row(self, st, fid):
        return next(f for f in st["features"] if f["id"] == fid)

    def test_state_shape(self):
        st = settings_api.state()
        self.assertEqual(st["deps"]["missing"], [])
        self.assertEqual(set(st["deps"]), {"cv2", "mediapipe", "cameras", "missing", "install_hint", "installing", "error",
                                         "models_missing", "models_hint"})
        g = self.row(st, "gesture-keys")
        self.assertEqual((g["how"], g["running"], g["can_start"], g["continuous"]), ("enable gestures", False, False, True))
        self.assertEqual(self.row(st, "sketch-to-ui")["how"], "turn this sketch into a web page")
        self.assertFalse(self.row(st, "sketch-to-ui")["can_start"])   # needs a drawing in view and a spoken request

    def test_grant_starts_continuous_and_revoke_stops(self):
        st = settings_api.handle({"op": "grant", "feature": "gesture-keys"})
        self.assertEqual(st["error"], "")
        self.assertEqual(self.ran, [("gesture-keys", "enable gestures")])
        self.assertTrue(self.row(st, "gesture-keys")["running"])
        st = settings_api.handle({"op": "revoke", "feature": "gesture-keys"})
        self.assertEqual(self.ran[-1], ("gesture-keys", "gestures off"))
        self.assertFalse(self.row(st, "gesture-keys")["running"])

    def test_grant_does_not_start_one_shot_features(self):
        st = settings_api.handle({"op": "grant", "feature": "look-at-this"})
        self.assertEqual(self.ran, [])
        r = self.row(st, "look-at-this")
        self.assertTrue(r["enabled"] and r["can_start"] and not r["continuous"])

    def test_start_op_needs_consent_and_runs_phrase(self):
        st = settings_api.handle({"op": "start", "feature": "posture-coach"})
        self.assertIn("Turn on", st["error"])
        self.assertEqual(self.ran, [])
        consent.grant("posture-coach")
        st = settings_api.handle({"op": "start", "feature": "posture-coach"})
        self.assertEqual((st["error"], self.ran), ("", [("posture-coach", "start posture coach")]))
        st = settings_api.handle({"op": "start", "feature": "posture-coach"})   # already running: no second run
        self.assertEqual(len(self.ran), 1)
        st = settings_api.handle({"op": "stop", "feature": "posture-coach"})
        self.assertFalse(self.row(st, "posture-coach")["running"])

    def test_killed_camera_never_starts(self):
        consent.grant("gesture-keys")
        kill.trip("test")
        self.addCleanup(lambda: kill.clear(confirmed=True))
        st = settings_api.handle({"op": "start", "feature": "gesture-keys"})
        self.assertIn("switched off", st["error"])
        self.assertEqual(self.ran, [])
        self.assertFalse(self.row(st, "gesture-keys")["can_start"])

    def test_start_without_a_phrase_says_how(self):
        consent.grant("sketch-to-ui")
        st = settings_api.handle({"op": "start", "feature": "sketch-to-ui"})
        self.assertIn("turn this sketch", st["error"])
        self.assertEqual(self.ran, [])

    def test_start_failure_message_reaches_the_ui(self):
        consent.grant("gesture-keys")
        feat.registry["gesture-keys"].run = lambda ctx, t: Result(ok=False, text="MediaPipe is not installed.")
        st = settings_api.handle({"op": "start", "feature": "gesture-keys"})
        self.assertEqual(st["error"], "MediaPipe is not installed.")

    def test_unknown_feature(self):
        for op in ("start", "stop"):
            self.assertEqual(settings_api.handle({"op": op, "feature": "nope"})["error"], "Unknown camera feature.")

    def test_boot_brings_back_wanted_continuous_and_a_failed_start_waits_for_resume(self):
        """Round 30: a feature the user had on starts again at boot (its start phrase runs); a failed start is paused."""
        import time  # noqa: PLC0415
        consent.grant("gesture-keys")
        self.addCleanup(live.clear_paused)
        self.assertEqual(router.boot(), [])   # granted but never started: stays off
        time.sleep(0.1)
        self.assertEqual(self.ran, [])
        wanted.add("gesture-keys")
        self.assertEqual(router.boot(), ["gesture-keys"])
        for _ in range(100):
            if self.ran:
                break
            time.sleep(0.02)
        self.assertEqual(self.ran[0], ("gesture-keys", "enable gestures"))
        self.assertEqual(live.paused_ids(), [])
        live.set_paused(["gesture-keys"])   # a start that failed at boot
        self.assertIn("gesture-keys", router.resume_paused())

    def test_table_phrases_match_the_real_features(self):
        import importlib, pkgutil, re  # noqa: PLC0415
        feat.registry.clear()   # setUp's cleanup puts the original registry back; modules register themselves when (re)loaded
        for m in pkgutil.iter_modules(feat.__path__):
            if not m.name.startswith("_"):
                importlib.reload(importlib.import_module(f"{feat.__name__}.{m.name}"))
        checked = 0
        for fid, (how, start, stop, _c) in live.TABLE.items():
            spec = feat.registry.get(fid)
            if spec is None:
                continue
            if start:
                hit = feat.match_phrase(start)
                self.assertIsNotNone(hit, f"{fid}: {start}")
                self.assertEqual(hit[0].id, fid, f"{fid}: {start}")
                checked += 1
            if stop:   # a stop phrase is one of the feature's live phrases (heard only while it runs)
                self.assertTrue(any(re.search(p, stop, re.I) for p in list(spec.phrases) + list(spec.live_phrases or [])), f"{fid}: {stop}")
        self.assertGreater(checked, 0)


class Deps(CamCase):
    def setUp(self):
        super().setUp()
        deps._st.update(installing=False, error="")
        self.addCleanup(deps._st.update, installing=False, error="")
        self.have = {"cv2": False, "mediapipe": False}
        for name, fn in (("have", lambda m: self.have.get(m, False)), ("camera_count", lambda: 0)):
            p = mock.patch.object(deps, name, fn); p.start(); self.addCleanup(p.stop)
        self.calls = []
        self.pushed = []
        self.fetched = []
        p = mock.patch.object(models, "missing", lambda names=None: []); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(models, "fetch_missing", lambda *a, **k: self.fetched.append(1) or ""); p.start(); self.addCleanup(p.stop)
        deps.set_notifier(lambda: self.pushed.append(dict(deps._st)))
        self.addCleanup(deps.set_notifier, None)

    def test_missing_order(self):
        self.assertEqual(deps.missing(), ["mediapipe", "opencv"])
        self.have["mediapipe"] = True
        self.assertEqual(deps.missing(), ["opencv"])
        self.have["cv2"] = True
        self.assertEqual(deps.missing(), [])
        self.assertEqual(deps.info()["install_hint"], "")

    def _run_worker_sync(self, results):
        def fake_install(pkgs):
            self.calls.append(pkgs)
            r = results.pop(0)
            if not r:
                self.have.update(mediapipe=True, cv2=True) if pkgs == ["mediapipe"] else self.have.update(cv2=True)
            return r
        with mock.patch.object(deps, "_install", fake_install), mock.patch.object(deps.threading, "Thread") as T:
            self.assertEqual(deps.install(), "")
            self.assertTrue(deps.info()["installing"])
            T.call_args.kwargs["target"]()

    def test_install_ok_installs_mediapipe_once(self):
        self._run_worker_sync([""])
        self.assertEqual(self.calls, [["mediapipe"]])
        i = deps.info()
        self.assertEqual((i["installing"], i["error"], i["missing"]), (False, "", []))
        self.assertTrue(self.pushed)

    def test_install_failure_is_reported(self):
        self._run_worker_sync(["No matching distribution found for mediapipe"])
        i = deps.info()
        self.assertFalse(i["installing"])
        self.assertIn("mediapipe: No matching distribution", i["error"])

    def test_second_install_while_running_is_refused(self):
        with mock.patch.object(deps.threading, "Thread"):
            self.assertEqual(deps.install(), "")
            self.assertEqual(deps.install(), "Already installing.")

    def test_nothing_to_install(self):
        self.have.update(cv2=True, mediapipe=True)
        self.assertIn("already installed", deps.install())

    def test_pip_command_uses_user_site_outside_a_venv(self):
        seen = []
        def fake_pip(args):
            seen.append(args); return 0, ""
        with mock.patch.object(deps, "_pip", fake_pip), mock.patch.object(deps, "_in_venv", lambda: False):
            self.assertEqual(deps._install(["mediapipe"]), "")
        self.assertIn("--user", seen[0])
        seen.clear()
        with mock.patch.object(deps, "_pip", fake_pip), mock.patch.object(deps, "_in_venv", lambda: True):
            deps._install(["mediapipe"])
        self.assertNotIn("--user", seen[0])

    def test_install_op_goes_through_settings_api(self):
        with mock.patch.object(deps.threading, "Thread"), mock.patch.object(feat, "discover", return_value=[]):   # discover() would register the real features for later tests
            st = settings_api.handle({"op": "install_deps"})
        self.assertEqual(st["error"], "")
        self.assertTrue(st["deps"]["installing"])
        self.assertEqual(st["deps"]["missing"], ["opencv", "mediapipe"])


if __name__ == "__main__":
    unittest.main()
