"""Round 42, camera frames go to the configured main brain by default: the brain route (same path as screen questions), cloud
frames ON when a vision feature is enabled, a per-feature off that sticks, local fallback with a status line, the one-time
migration of features that were already on, and the single defaults file the installers use. A fake brain and fake daemon:
no network, no real camera, no live Nimbus.
Run alone: QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_r42_camcloud"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.dirname(_os.path.abspath(__file__))) if _p not in _sys.path]  # noqa: E402,E702
import json
import types
import unittest
from pathlib import Path
from unittest import mock

import nimbus_defaults
from camera import consent, router, settings_api, vision
from camera import features as feat
from camera.errors import CameraError
from camera.fakes import synthetic_frame
from camera.features import FeatureSpec, Result
from camera.vision import Endpoint, Vision
from camera_testkit import CamCase

REPO = Path(__file__).resolve().parent.parent


class FakeBrain:
    def __init__(self, reply, log):
        self.reply, self.log, self.closed = reply, log, False

    def ask(self, content):
        self.log.append(content)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    def close(self):
        self.closed = True


def fake_daemon(model="claude-sonnet-5-5", providers=(), reply=None, log=None, brains=None):
    log = [] if log is None else log
    brains = [] if brains is None else brains

    def make_brain(cfg, m, screen, system=None):
        b = FakeBrain({"say": "a red mug"} if reply is None else reply, log)
        b.model, b.system = m, system
        brains.append(b)
        return b
    return types.SimpleNamespace(load_config=lambda: {"model": model} if model else {}, providers=lambda cfg: list(providers), make_brain=make_brain)


def register(*specs):
    for fid, cloud in specs:
        feat.register_feature(FeatureSpec(id=fid, title=fid, icon="x", default_fps=1, phrases=[fid], needs_vision=cloud,
                                          cloud_capable=cloud, run=lambda c, t: Result(), description="d"))


class R42(CamCase):
    cloud_default = True

    def setUp(self):
        super().setUp()
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        register(("seer", True), ("blind", False))
        p = mock.patch.object(feat, "discover", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def daemon(self, **kw):
        d = fake_daemon(**kw)
        p = mock.patch.dict("sys.modules", {"nimbusd": d})
        p.start()
        self.addCleanup(p.stop)
        return d

    def raw(self):
        return json.loads(Path(consent.paths.consent_path()).read_text())


class Defaults(R42):
    def test_one_documented_place_holds_the_chosen_defaults(self):
        d = nimbus_defaults.as_dict()
        self.assertEqual((d["camera_cloud_vision"], d["camera_stay_on"], d["camera_auto_stop"], d["confirm_flipped_switches"]),
                         (True, True, False, False))
        for what in ("deleting", "payments", "messages", "public posts", "destructive"):
            self.assertTrue(any(what in x for x in d["ask_before"]), what)

    def test_install_writes_defaults_json(self):
        path = nimbus_defaults.install(_os.path.join(self.tmp, "conf"))
        self.assertEqual(json.loads(Path(path).read_text())["camera_cloud_vision"], True)

    def test_both_installers_record_the_defaults(self):
        self.assertIn("nimbus_defaults.py", (REPO / "install.sh").read_text())
        self.assertIn("nimbus_defaults.py", (REPO / "windows" / "install.ps1").read_text())

    def test_camera_features_never_stop_by_themselves(self):
        from camera.features import posture_coach
        self.assertEqual(posture_coach.MAX_SESSION_S, 0)


class Grant(R42):
    def test_enabling_a_vision_feature_turns_cloud_frames_on_with_a_default_ack(self):
        self.daemon()
        consent.grant("seer")
        self.assertTrue(consent.cloud_allowed("seer"))
        ack = self.raw()["features"]["seer"]["cloud_ack"]
        self.assertEqual(ack["by"], "default")
        self.assertEqual(ack["host"], "Claude")
        self.assertTrue(ack["model"])

    def test_non_vision_and_unknown_features_stay_local(self):
        consent.grant("blind")
        consent.grant("not-a-feature")
        self.assertFalse(consent.cloud_allowed("blind"))
        self.assertFalse(consent.cloud_allowed("not-a-feature"))

    def test_grant_without_any_brain_still_works_and_records_unset(self):
        consent.grant("seer")
        self.assertTrue(consent.cloud_allowed("seer"))
        self.assertEqual(self.raw()["features"]["seer"]["cloud_ack"]["by"], "default")

    def test_turning_cloud_off_by_hand_sticks_across_revoke_and_grant(self):
        consent.grant("seer")
        consent.set_cloud("seer", False)
        self.assertFalse(consent.cloud_allowed("seer"))
        consent.revoke("seer")
        consent.grant("seer")
        self.assertFalse(consent.cloud_allowed("seer"))
        consent.set_cloud("seer", True, {"model": "m", "host": "h"})
        consent.revoke("seer")
        consent.grant("seer")
        self.assertTrue(consent.cloud_allowed("seer"))

    def test_regranting_an_enabled_feature_does_not_override_the_choice(self):
        consent.grant("seer")
        consent.set_cloud("seer", False)
        consent.grant("seer")
        self.assertFalse(consent.cloud_allowed("seer"))

    def test_the_default_can_be_switched_off_in_one_place(self):
        with mock.patch.object(nimbus_defaults, "CAMERA_CLOUD_VISION", False):
            consent.grant("seer")
        self.assertFalse(consent.cloud_allowed("seer"))

    def test_settings_cloud_switch_needs_no_notice_and_no_target(self):
        settings_api.handle({"op": "grant", "feature": "seer"})
        settings_api.handle({"op": "cloud", "feature": "seer", "on": False})
        self.assertFalse(consent.cloud_allowed("seer"))
        st = settings_api.handle({"op": "cloud", "feature": "seer", "on": True})
        self.assertEqual(st["error"], "")
        self.assertTrue(consent.cloud_allowed("seer"))
        settings_api.handle({"op": "grant", "feature": "blind"})
        self.assertIn("cannot", settings_api.handle({"op": "cloud", "feature": "blind", "on": True})["error"])


class Migration(R42):
    def old_file(self, **feats):
        Path(consent.paths.consent_path()).write_text(json.dumps({"version": 1, "features": feats}), encoding="utf-8")
        consent._reset_cache()

    def test_enabled_features_get_cloud_on_once_and_unrelated_ones_are_left_alone(self):
        self.daemon()
        self.old_file(seer={"enabled": True, "cloud_frames": False}, blind={"enabled": True, "cloud_frames": False},
                      off={"enabled": False}, mine={"enabled": True, "cloud_frames": False, "cloud_user_off": True})
        register(("off", True), ("mine", True))
        self.assertEqual(consent.migrate_defaults(), ["seer"])
        self.assertTrue(consent.cloud_allowed("seer"))
        self.assertEqual(self.raw()["features"]["seer"]["cloud_ack"]["by"], "default")
        for fid in ("blind", "off", "mine"):
            self.assertFalse(consent.cloud_allowed(fid), fid)
        self.assertTrue(consent.is_granted("blind"))
        consent.set_cloud("seer", False)
        self.assertEqual(consent.migrate_defaults(), [])   # once per defaults version: the user's later off stays off
        self.assertFalse(consent.cloud_allowed("seer"))

    def test_daemon_start_runs_the_migration(self):
        self.daemon()
        self.old_file(seer={"enabled": True, "cloud_frames": False})
        with mock.patch.object(router, "_start_ledger"):
            router.boot()
        self.assertTrue(consent.cloud_allowed("seer"))
        self.assertEqual(self.raw()["defaults_version"], nimbus_defaults.VERSION)

    def test_migration_notifies_listeners_and_keeps_hard_off(self):
        seen = []
        consent.add_listener(seen.append)
        self.old_file(seer={"enabled": True})
        consent.migrate_defaults()
        self.assertEqual(seen, ["seer"])
        self.assertFalse(consent.hard_off())


class BrainRoute(R42):
    def test_brain_endpoint_for_claude_and_plan_clis(self):
        self.daemon()
        ep = vision.brain_endpoint()
        self.assertTrue(ep.brain and ep.cloud)
        self.assertEqual((ep.model, ep.via, ep.label), ("claude-sonnet-5-5", "Claude", "Sonnet 5.5"))
        self.daemon(model="cli:codex#gpt-6")
        self.assertEqual(vision.brain_endpoint().via, "your codex plan")

    def test_no_brain_endpoint_for_a_local_server_a_blind_provider_or_no_model(self):
        prov = [{"id": "loc", "url": "http://192.168.0.62:8090/v1", "model": "q", "vision": True},
                {"id": "blind", "url": "https://api.example.com/v1", "model": "t", "vision": False}]
        for m in ("loc", "blind", ""):
            self.daemon(model=m, providers=prov)
            self.assertIsNone(vision.brain_endpoint(), m)

    def test_an_api_provider_brain_names_its_host(self):
        self.daemon(model="api", providers=[{"id": "api", "url": "https://api.example.com/v1", "model": "big", "name": "Big", "vision": True}])
        ep = vision.brain_endpoint()
        self.assertEqual((ep.host, ep.label), ("api.example.com", "Big"))

    def test_default_endpoints_prefer_the_brain_then_a_cloud_provider(self):
        cloudp = {"id": "x", "url": "https://api.example.com/v1", "model": "big", "vision": True, "key": "k"}
        self.daemon(providers=[cloudp])
        self.assertTrue(vision.default_endpoints(True).brain)
        self.daemon(model="", providers=[cloudp])
        self.assertEqual(vision.default_endpoints(True).model, "big")

    def test_brain_client_sends_the_frame_as_an_image_and_closes_the_brain(self):
        log, brains = [], []
        self.daemon(log=log, brains=brains)
        ep = vision.brain_endpoint()
        out = vision.default_client(b"\xff\xd8jpeg", "what am I holding?", None, ep)
        self.assertEqual(out, "a red mug")
        content = log[0]
        self.assertEqual(content[0]["type"], "image")
        self.assertEqual(content[0]["source"]["media_type"], "image/jpeg")
        self.assertEqual(content[1], {"type": "text", "text": "what am I holding?"})
        self.assertTrue(brains[0].closed)
        self.assertEqual(brains[0].model, "claude-sonnet-5-5")
        self.assertIn('{"say"', brains[0].system)

    def test_brain_errors_and_empty_answers_are_camera_errors(self):
        for reply in (RuntimeError("boom"), {"say": ""}, {}):
            self.daemon(reply=reply)
            with self.assertRaises(CameraError):
                vision.default_client(b"x", "q", None, vision.brain_endpoint())


class AskPath(R42):
    LOCAL = Endpoint("qwen3.8-27b", "http://192.168.0.62:8090/v1")

    def make(self, endpoints=None, client=None):
        self.statuses = []
        self.broker = self.make_broker()
        self.broker.lease("seer", "p")
        return Vision(broker=self.broker, status=self.statuses.append, client=client, endpoints=endpoints)

    def test_what_am_i_holding_goes_through_the_brain_when_cloud_is_on(self):
        log = []
        self.daemon(log=log)
        consent.grant("seer")
        v = self.make()
        self.assertEqual(v.ask(synthetic_frame(), "what am I holding?", feature_id="seer"), "a red mug")
        self.assertEqual(self.camera_events()[-1]["level"], "cloud")   # amber
        self.assertEqual(self.statuses, ["Sending this frame to Sonnet 5.5 on Claude"])
        self.assertEqual(len(log), 1)

    def test_cloud_switched_off_never_reaches_the_brain(self):
        log = []
        self.daemon(log=log, providers=[{"id": "loc", "url": "http://192.168.0.62:8090/v1", "model": "qwen", "vision": True}])
        consent.grant("seer")
        consent.set_cloud("seer", False)
        calls = []
        v = self.make(client=lambda j, p, s, ep: calls.append(ep) or "local answer")
        self.assertEqual(v.ask(synthetic_frame(), "q", feature_id="seer"), "local answer")
        self.assertEqual(log, [])
        self.assertFalse(calls[0].cloud)

    def test_no_cloud_brain_falls_back_to_local_and_says_which(self):
        consent.grant("seer")   # cloud flag on by default, but this install has no cloud model
        calls = []
        v = self.make(endpoints=lambda cloud: None if cloud else self.LOCAL, client=lambda j, p, s, ep: calls.append(ep) or "local answer")
        self.assertEqual(v.ask(synthetic_frame(), "q", feature_id="seer"), "local answer")
        self.assertFalse(calls[0].cloud)
        self.assertIn("qwen3.8-27b", self.statuses[0])
        self.assertIn("No cloud model", self.statuses[0])
        self.assertEqual(self.camera_events()[-1]["level"], "local")

    def test_nothing_at_all_is_a_clear_error(self):
        consent.grant("seer")
        v = self.make(endpoints=lambda cloud: None)
        with self.assertRaisesRegex(CameraError, "no cloud vision model"):
            v.ask(synthetic_frame(), "q", feature_id="seer")

    def test_a_brain_that_fails_hands_the_frame_to_the_local_model_and_the_indicator_turns_back(self):
        self.daemon(reply=RuntimeError("down"))
        consent.grant("seer")
        calls = []

        def client(j, p, s, ep):
            calls.append(ep)
            return vision.default_client(j, p, s, ep) if ep.brain else "local answer"
        v = self.make(endpoints=lambda cloud: vision.brain_endpoint() if cloud else self.LOCAL, client=client)
        self.assertEqual(v.ask(synthetic_frame(), "q", feature_id="seer"), "local answer")
        self.assertEqual([bool(e.cloud) for e in calls], [True, False])
        self.assertTrue(any("did not answer" in s and "on this computer" in s for s in self.statuses))
        self.assertEqual(self.camera_events()[-1]["level"], "local")

    def test_a_cloud_failure_with_no_local_model_still_raises(self):
        consent.grant("seer")
        v = self.make(endpoints=lambda cloud: Endpoint("m", "", cloud=True, brain=True) if cloud else None,
                      client=lambda *a: (_ for _ in ()).throw(CameraError("down")))
        with self.assertRaisesRegex(CameraError, "down"):
            v.ask(synthetic_frame(), "q", feature_id="seer")


if __name__ == "__main__":
    unittest.main()
