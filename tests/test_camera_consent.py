import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
from pathlib import Path
import stat
import sys
import unittest

from camera import consent
from camera.errors import CameraError
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase
from tests.winpaths import assert_mode  # noqa: E402


class Consent(CamCase):
    def path(self):
        return os.environ["NIMBUS_CAMERA_CONSENT"]

    def test_default_is_nothing_granted(self):
        self.assertFalse(consent.is_granted("look-at-this"))
        self.assertFalse(consent.cloud_allowed("look-at-this"))
        self.assertEqual(consent.all_features(), {})
        self.assertFalse(consent.hard_off())
        self.assertFalse(os.path.exists(self.path()))  # reading creates nothing

    def test_grant_and_revoke_persist(self):
        consent.grant("a")
        self.assertTrue(consent.is_granted("a"))
        consent._reset_cache()  # a fresh process reads the file
        self.assertTrue(consent.is_granted("a"))
        consent.revoke("a")
        consent._reset_cache()
        self.assertFalse(consent.is_granted("a"))

    @unittest.skipIf(sys.platform == "win32", "posix modes")
    def test_file_is_mode_600_and_atomic(self):
        consent.grant("a")
        assert_mode(self, self.path(), 0o600)
        self.assertEqual([n for n in os.listdir(self.tmp) if n.endswith(".tmp")], [])
        self.assertEqual(json.loads(Path(self.path()).read_text(encoding="utf-8"))["version"], 1)

    def test_corrupt_file_means_nothing_granted(self):
        for junk in ("{not json", "[]", '"x"', '{"features": 5}', '{"features": {"a": {"enabled": "yes"}}}', ""):
            with self.subTest(junk=junk):
                Path(self.path()).write_text(junk, encoding="utf-8")
                consent._reset_cache()
                self.assertFalse(consent.is_granted("a"))
                self.assertFalse(consent.cloud_allowed("a"))

    def test_corrupt_file_can_be_written_over(self):
        Path(self.path()).write_text("{broken", encoding="utf-8")
        consent._reset_cache()
        consent.grant("a")
        consent._reset_cache()
        self.assertTrue(consent.is_granted("a"))

    def test_cloud_needs_consent_and_a_notice_naming_model_and_host(self):
        with self.assertRaises(CameraError):
            consent.set_cloud("a", True, ack={"model": "m", "host": "h"})  # feature not granted
        consent.grant("a")
        for bad in (None, "", {"model": "m"}, ("m", ""), {"host": "h"}, "m h"):
            with self.subTest(ack=bad), self.assertRaises(CameraError):
                consent.set_cloud("a", True, ack=bad)
        self.assertFalse(consent.cloud_allowed("a"))
        consent.set_cloud("a", True, ack={"model": "gpt-x", "host": "api.example.com"})
        self.assertTrue(consent.cloud_allowed("a"))
        saved = json.loads(Path(self.path()).read_text(encoding="utf-8"))["features"]["a"]
        self.assertEqual(saved["cloud_ack"]["host"], "api.example.com")
        self.assertEqual(saved["cloud_ack"]["model"], "gpt-x")
        consent.set_cloud("a", False)  # turning it off needs no notice
        self.assertFalse(consent.cloud_allowed("a"))

    def test_revoking_also_turns_cloud_off(self):
        consent.grant("a")
        consent.set_cloud("a", True, ("m", "h"))
        consent.revoke("a")
        consent.grant("a")
        self.assertFalse(consent.cloud_allowed("a"))

    def test_hand_edited_cloud_flag_without_enabled_is_ignored(self):
        Path(self.path()).write_text(json.dumps({"version": 1, "features": {"a": {"enabled": False, "cloud_frames": True}}}), encoding="utf-8")
        consent._reset_cache()
        self.assertFalse(consent.cloud_allowed("a"))

    def test_forget_all_keeps_hard_off(self):
        consent.grant("a")
        consent.set_hard_off(True)
        consent.forget_all()
        self.assertFalse(consent.is_granted("a"))
        self.assertTrue(consent.hard_off())
        self.assertEqual(consent.all_features(), {})

    def test_listeners_hear_changes_and_a_bad_one_does_not_block(self):
        heard = []
        consent.add_listener(lambda fid: 1 / 0)
        consent.add_listener(heard.append)
        consent.grant("a")
        consent.revoke("a")
        consent.forget_all()
        self.assertEqual(heard, ["a", "a", None])

    def test_all_features_hides_the_acknowledgement(self):
        consent.grant("a")
        consent.set_cloud("a", True, ("m", "h"))
        self.assertEqual(set(consent.all_features()["a"]), {"enabled", "cloud_frames", "granted_at"})


if __name__ == "__main__":
    unittest.main()
