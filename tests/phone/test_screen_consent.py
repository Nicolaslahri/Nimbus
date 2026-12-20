"""Screen-view consent: opt-in default off, corrupt file, kill switch, indicator fail-closed, approvals (part 10)."""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from phone import consent  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.d.name, "phone_consent.json")
        self._old = os.environ.get("NIMBUS_PHONE_CONSENT")
        os.environ["NIMBUS_PHONE_CONSENT"] = self.path
        consent.reset_cache()

    def tearDown(self):
        if self._old is None:
            os.environ.pop("NIMBUS_PHONE_CONSENT", None)
        else:
            os.environ["NIMBUS_PHONE_CONSENT"] = self._old
        consent.reset_cache()
        self.d.cleanup()


class Setting(Base):
    def test_off_by_default(self):
        self.assertFalse(consent.is_allowed())

    def test_toggle_and_file_mode(self):
        consent.set_allowed(True)
        self.assertTrue(consent.is_allowed())
        if sys.platform != "win32":
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        consent.set_allowed(False)
        self.assertFalse(consent.is_allowed())

    def test_corrupt_file_means_not_allowed(self):
        with open(self.path, "w") as f:
            f.write("{not json")
        consent.reset_cache()
        self.assertFalse(consent.is_allowed())

    def test_odd_values_are_not_allowed(self):
        for v in ("yes", 1, "true", [True]):
            with open(self.path, "w") as f:
                json.dump({"screen_view_allowed": v}, f)
            consent.reset_cache()
            self.assertFalse(consent.is_allowed(), v)

    def test_other_process_edit_is_seen(self):
        consent.set_allowed(True)
        with open(self.path, "w") as f:
            json.dump({"screen_view_allowed": False}, f)
        os.utime(self.path, ns=(1, 2_000_000_000))  # different mtime
        self.assertFalse(consent.is_allowed())


class Kill(Base):
    def test_trip_blocks_and_withdraws_opt_in(self):
        consent.set_allowed(True)
        seen = []
        consent.add_listener(seen.append)
        try:
            consent.trip()
        finally:
            consent.remove_listener(seen.append)
        self.assertEqual(seen, [True])
        self.assertTrue(consent.is_tripped())
        self.assertFalse(consent.is_allowed())

    def test_clear_needs_confirmation_and_does_not_regrant(self):
        consent.set_allowed(True)
        consent.trip()
        with self.assertRaises(consent.ConsentError):
            consent.clear()
        with self.assertRaises(consent.ConsentError):
            consent.clear(confirmed="yes")
        consent.clear(confirmed=True)
        self.assertFalse(consent.is_tripped())
        self.assertFalse(consent.is_allowed())  # the user must opt in again

    def test_trip_survives_restart(self):
        consent.trip()
        consent.reset_cache()
        self.assertTrue(consent.is_tripped())

    def test_bad_listener_does_not_stop_others(self):
        got = []
        consent.add_listener(lambda a: 1 / 0)
        consent.add_listener(got.append)
        try:
            consent.trip()
        finally:
            consent._listeners.clear()
        self.assertEqual(got, [True])

    def test_phrases(self):
        for t in ("stop screen view", "Nimbus, stop screen sharing", "turn screen sharing off", "kill the screen view",
                  "hey nimbus please stop the screen view.", "turn off screen view"):
            self.assertTrue(consent.is_kill_phrase(t), t)
        for t in ("stop the music", "turn the screen brightness down", "screen view of the document", "", None):
            self.assertFalse(consent.is_kill_phrase(t), t)


class IndicatorTests(Base):
    def test_payload_live_and_off(self):
        on = consent.indicator_payload({"device": "d1", "name": "Pixel", "fps": 1.0, "since_ms": 5, "max_s": 600})
        self.assertTrue(on["active"])
        self.assertEqual((on["level"], on["name"], on["kind"]), ("screen", "Pixel", "screen"))
        off = consent.indicator_payload(None)
        self.assertFalse(off["active"])
        self.assertEqual((off["level"], off["device"], off["fps"]), ("off", None, 0))

    def test_killed_forces_off(self):
        p = consent.indicator_payload({"device": "d1", "name": "x", "fps": 1}, killed=True)
        self.assertFalse(p["active"])
        self.assertTrue(p["killed"])

    def test_strict_fails_closed(self):
        with self.assertRaises(consent.ConsentError):
            consent.Indicator(None).push({}, strict=True)

        def boom(ev, data):
            raise RuntimeError("x")
        with self.assertRaises(consent.ConsentError):
            consent.Indicator(boom).push({}, strict=True)
        self.assertFalse(consent.Indicator(boom).push({}, strict=False))

    def test_event_name(self):
        got = []
        ind = consent.Indicator(lambda ev, d: got.append((ev, d)))
        self.assertTrue(ind.push({"active": True}))
        self.assertEqual(got, [("phone_indicator", {"active": True})])


class ApprovalTests(Base):
    def make(self, **kw):
        self.t = [100.0]
        return consent.Approvals(clock=lambda: self.t[0], **kw)

    def test_only_pc_can_answer(self):
        a = self.make()
        r = a.create("d1", "Pixel")
        for by in ("phone", "d1", "", None):
            with self.assertRaises(consent.ConsentError):
                a.answer(r["id"], True, by)
        self.assertEqual(a.answer(r["id"], True, "pc")["device"], "d1")
        with self.assertRaises(consent.ConsentError):
            a.answer(r["id"], True, "pc")  # single use

    def test_expiry_and_cooldown(self):
        a = self.make(ttl_s=60, cooldown_s=30)
        r = a.create("d1", "P")
        self.t[0] += 61
        self.assertEqual([x["id"] for x in a.expire()], [r["id"]])
        with self.assertRaises(consent.ConsentError):
            a.create("d1", "P")  # cooling down
        self.t[0] += 31
        a.create("d1", "P")

    def test_deny_starts_cooldown(self):
        a = self.make(cooldown_s=30)
        r = a.create("d1", "P")
        a.answer(r["id"], False, "pc")
        with self.assertRaises(consent.ConsentError):
            a.create("d1", "P")

    def test_one_pending_per_device_and_cap(self):
        a = self.make(max_pending=2)
        a.create("d1", "P")
        with self.assertRaises(consent.ConsentError):
            a.create("d1", "P")
        a.create("d2", "P")
        with self.assertRaises(consent.ConsentError):
            a.create("d3", "P")

    def test_name_is_capped(self):
        self.assertEqual(len(self.make().create("d", "x" * 500)["name"]), 48)


if __name__ == "__main__":
    unittest.main()
