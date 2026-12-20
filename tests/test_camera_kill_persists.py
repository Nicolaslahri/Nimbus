import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
import json
import pathlib
import re
import unittest
from unittest import mock

from camera import consent, kill, ledger, router, settings_api
from camera import features as feat
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E402
from camera_testkit import CamCase

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _flag():
    return json.load(open(consent.paths.consent_path(), encoding="utf-8")).get("hard_off")


class KillSwitchIsOnlyTheUsers(CamCase):
    def test_fresh_install_and_boot_never_trip_it(self):
        self.assertFalse(kill.is_tripped())
        with mock.patch.object(feat, "discover", return_value=[]):
            router.boot()
            settings_api.state()
        self.assertFalse(kill.is_tripped())

    def test_a_tripped_switch_survives_boot_state_reads_and_restart(self):
        kill.trip("settings")
        consent._reset_cache()                      # a daemon restart (an update) re-reads the file
        with mock.patch.object(feat, "discover", return_value=[]):
            router.boot()
            settings_api.state()
        self.assertTrue(kill.is_tripped())
        self.assertEqual(consent.hard_off_info()["by"], "settings")

    def test_a_cleared_switch_stays_cleared_after_restart(self):
        kill.trip("phrase")
        kill.clear(confirmed=True)
        consent._reset_cache()
        with mock.patch.object(feat, "discover", return_value=[]):
            router.boot()
        self.assertFalse(kill.is_tripped())
        self.assertFalse(_flag())

    def test_forget_all_and_feature_grants_do_not_move_it(self):
        kill.trip("user")
        consent.grant("gesture-keys")
        consent.forget_all()
        self.assertTrue(kill.is_tripped())
        self.assertEqual(consent.hard_off_info()["by"], "user")
        kill.clear(confirmed=True)
        consent.grant("gesture-keys")
        consent.forget_all()
        self.assertFalse(kill.is_tripped())

    def test_a_corrupt_or_old_file_means_not_tripped_and_audit_fields_are_optional(self):
        open(consent.paths.consent_path(), "w").write(json.dumps({"version": 1, "features": {}, "hard_off": True}))
        consent._reset_cache()
        self.assertTrue(kill.is_tripped())          # a file from before the audit fields: still honoured
        open(consent.paths.consent_path(), "w").write("{nope")
        consent._reset_cache()
        self.assertFalse(kill.is_tripped())

    def test_the_self_test_never_touches_the_real_switch_either_way(self):
        for start in (False, True):
            consent.set_hard_off(start, by="user")
            before = open(consent.paths.consent_path(), "rb").read()
            res = ledger.run_selftest()
            self.assertTrue(res["passed"], res)
            self.assertEqual(open(consent.paths.consent_path(), "rb").read(), before)
            self.assertEqual(kill.is_tripped(), start)

    def test_the_self_test_skips_when_it_cannot_isolate_itself(self):
        consent.set_hard_off(True, by="user")
        before = open(consent.paths.consent_path(), "rb").read()
        with mock.patch.object(ledger, "_isolated", return_value=False):
            res = ledger.run_selftest()
        self.assertFalse(res["passed"])
        self.assertEqual(open(consent.paths.consent_path(), "rb").read(), before)
        self.assertTrue(kill.is_tripped())

    def test_explicit_actions_still_work_and_are_recorded(self):
        self.assertTrue(router.route("camera off", sync=True))
        self.assertEqual(consent.hard_off_info()["by"], "phrase")
        settings_api.handle({"op": "clear", "confirmed": True})
        self.assertFalse(kill.is_tripped())
        settings_api._last_clear = -1e9   # a kill within a second of "turn back on" is treated as a double click
        settings_api.handle({"op": "kill", "source": "camera-page"})
        self.assertEqual(consent.hard_off_info()["by"], "settings:camera-page")


class OnlyExplicitCallersCanFlipIt(unittest.TestCase):
    """Static guard: nothing outside the kill module changes the flag, and trip/clear are only called from the user's
    entry points (phrase router, Settings op, and the isolated self test)."""

    def _py(self):
        for p in ROOT.rglob("*.py"):
            rel = p.relative_to(ROOT).as_posix()
            if rel.startswith(("tests/", ".git/", "phone/")):
                continue
            yield rel, p.read_text(encoding="utf-8", errors="replace")

    def test_set_hard_off_is_only_called_by_kill(self):
        hits = {rel for rel, s in self._py() if re.search(r"consent\.set_hard_off\(", s)}
        self.assertEqual(hits, {"camera/kill.py"})

    def test_trip_and_clear_have_only_the_expected_callers(self):
        hits = {rel for rel, s in self._py() if re.search(r"\bkill\.(trip|clear)\(", s)}
        self.assertEqual(hits, {"camera/router.py", "camera/settings_api.py", "camera/ledger.py"})

    def test_no_installer_or_updater_touches_the_switch(self):
        for rel in ("windows/install.ps1", "windows/get.ps1", "install.sh", "get.sh", "updater.py", "nimbusd_boot.py", "setup_checks.py"):
            p = ROOT / rel
            if p.exists():
                self.assertNotRegex(p.read_text(encoding="utf-8", errors="replace"), r"hard_off|camera_consent|kill\.(trip|clear)", rel)


if __name__ == "__main__":
    unittest.main()
