"""r43a: an information question whose own handler fails answers in words; it never falls back to driving the screen."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import phone_link
import nimbusd


class Status(unittest.TestCase):
    def test_connected_question_has_a_quick_rule(self):
        for t in ("is my phone connected", "is my phone paired", "is my phone online"):
            self.assertEqual(phone_link.parse(t), {"do": "phone_status"}, t)

    def test_nearby_phrasings_stay_on_the_quick_route(self):
        import quick
        for t in ("is my phone connected?", "is my iphone paired?", "is my phone connected right now", "check my phone connection",
                  "can you check if my phone is connected", "is my phone connected to the wifi", "did my phone connect",
                  "are my phone and pc connected", "is my phone paired with nimbus"):
            self.assertEqual(quick.match(t)[1], {"do": "phone_status"}, t)
        for t in ("whats my phone battery at", "is my phone charging", "is my phone battery low", "how charged is my phone",
                  "is my phone dead", "what's my phone battery?"):
            self.assertEqual(quick.match(t)[1], {"do": "phone_battery"}, t)

    def test_read_only_rules_never_send(self):
        for t in ("is my phone connected", "is my phone charging", "send my phone a text hello", "is the phone on the table"):
            r = phone_link.parse(t)
            self.assertNotIn((r or {}).get("do"), ("phone_send", "phone_draft", "phone_clipboard"), t)

    def test_unlinked_phone_says_how_to_pair(self):
        with mock.patch.object(phone_link, "own_devices", return_value=[]), mock.patch.object(phone_link, "backends", return_value=[]):
            with self.assertRaises(phone_link.PhoneError) as c:
                phone_link.run_args({"do": "phone_battery"})
            self.assertEqual(str(c.exception), "Your phone isn't linked. Pair it in Settings > Phone.")
            with self.assertRaises(phone_link.PhoneError) as c:
                phone_link.run_args({"do": "phone_status"})
            self.assertIn("Settings > Phone", str(c.exception))

    def test_own_link_is_preferred_for_status(self):
        dev = [{"id": "d1", "name": "Pixel"}]
        with mock.patch.object(phone_link, "own_devices", return_value=dev), \
                mock.patch.object(phone_link, "backends", side_effect=AssertionError("KDE Connect must not be asked")):
            with mock.patch.object(phone_link, "own_online", lambda: ["d1"]):
                self.assertEqual(phone_link.run_args({"do": "phone_status"})["say"], "Yes, Pixel is connected.")
            with mock.patch.object(phone_link, "own_online", lambda: []):
                self.assertIn("paired but not connected", phone_link.run_args({"do": "phone_status"})["say"])

    def test_battery_with_own_link_only_is_honest(self):
        dev = [{"id": "d1", "name": "Pixel"}]
        with mock.patch.object(phone_link, "own_devices", return_value=dev), mock.patch.object(phone_link, "backends", return_value=[]):
            with self.assertRaises(phone_link.PhoneError) as c:
                phone_link.run_args({"do": "phone_battery"})
            self.assertIn("Pixel is linked to Nimbus", str(c.exception))
            self.assertNotIn("isn't linked", str(c.exception))


class Policy(unittest.TestCase):
    def test_info_actions_never_fall_back(self):
        for d in ("phone_battery", "phone_status", "agenda", "next_event", "mail", "weather", "system", "phone_notifs"):
            self.assertTrue(nimbusd.is_info_action({"do": "quick", "args": {"do": d}}), d)

    def test_screen_actions_keep_the_fallback(self):
        for a in ({"do": "open", "target": "x"}, {"do": "quick", "args": {"do": "window"}}, {"do": "quick", "args": {"do": "phone_send"}},
                  {"do": "click"}, {"do": "quick", "args": {"do": "phone_draft"}}):
            self.assertFalse(nimbusd.is_info_action(a), a)

    def test_plain_reason(self):
        e = phone_link.PhoneError("Your phone isn't linked. Pair it in Settings > Phone.")
        self.assertEqual(nimbusd.info_fail_plain(e), "Your phone isn't linked. Pair it in Settings > Phone.")
        self.assertTrue(nimbusd.info_fail_plain(ValueError("boom")).startswith("I couldn't get that"))
        self.assertTrue(nimbusd.info_fail_plain(OSError()).startswith("I couldn't get that"))


if __name__ == "__main__":
    unittest.main()
