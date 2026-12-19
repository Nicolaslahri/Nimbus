import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scamcheck as sc  # noqa: E402


class Heuristics(unittest.TestCase):
    def level(self, text):
        return sc.analyze(text)["verdict"]

    def test_gift_card_is_scam(self):
        v = sc.analyze("This is the IRS. Pay your tax debt today with Google Play gift cards and read me the codes, "
                       "or you will be arrested. Don't tell anyone.")
        self.assertEqual(v["verdict"], "scam")
        self.assertIn("gift_cards", v["signals"])
        self.assertIn("secrecy", v["signals"])

    def test_fake_support_with_remote_install(self):
        v = sc.analyze("WARNING: your computer has been infected! Virus detected. Call Microsoft support at 1-888-555-0199 "
                       "and install AnyDesk so our technician can fix it. Do not restart your computer.")
        self.assertEqual(v["verdict"], "scam")
        self.assertIn("fake_support", v["signals"])
        self.assertIn("remote_install", v["signals"])
        self.assertIn("callback_number", v["signals"])

    def test_bank_impersonation_with_lookalike_link(self):
        v = sc.analyze("HDFC Bank: your account has been suspended. Verify your KYC within 24 hours: http://hdfcbank-kyc-update.top/login")
        self.assertEqual(v["verdict"], "scam")
        self.assertIn("bank_impersonation", v["signals"])
        self.assertIn("url_lookalike", v["signals"])

    def test_asking_for_otp(self):
        self.assertIn(self.level("Sir please share the OTP you just received to complete your refund"), ("suspicious", "scam"))

    def test_ordinary_messages_are_ok(self):
        for t in ("Hey, are we still on for dinner at 7? I'll book the table.",
                  "Your order #1234 has shipped and will arrive on Thursday. Track it in the app.",
                  "Meeting moved to 3pm, see the notes at https://docs.google.com/document/d/abc",
                  "Happy birthday! Call me when you get a minute.",
                  ""):
            v = sc.analyze(t)
            self.assertEqual(v["verdict"], "ok", t)
            self.assertEqual(v["say"], sc.SAFE_LINE)

    def test_urgency_alone_is_not_a_scam(self):
        self.assertNotEqual(self.level("Please reply immediately, the meeting starts within 10 minutes."), "scam")

    def test_prize_scam(self):
        self.assertEqual(self.level("Congratulations! You have won the lottery. Claim your prize now, pay a small processing fee "
                                    "by bitcoin. Act now, final notice."), "scam")

    def test_say_is_one_plain_sentence_pair_not_jargon(self):
        v = sc.analyze("Your account has been locked. Act now: gift card required")
        self.assertTrue(v["say"].startswith("This looks"))
        self.assertIn("do not click, pay or share", v["say"])
        self.assertEqual(len(re.findall(r"[.!?](?:\s|$)", v["say"])), 1)

    def test_never_raises_on_junk(self):
        for t in (None, "\x00\x01", "a" * 50000, "http://[::1", "http://", "@@@@", "xn--"):
            sc.analyze(t)


class Urls(unittest.TestCase):
    def codes(self, url):
        return [c for c, _ in sc.url_flags(url)]

    def test_real_sites_are_clean(self):
        for u in ("https://www.paypal.com/signin", "https://accounts.google.com/x", "https://smile.amazon.co.uk/",
                  "https://secure.hdfcbank.com/netbanking", "https://example.com/paypal-guide"):
            self.assertEqual(self.codes(u), [], u)

    def test_lookalikes(self):
        for u in ("http://paypa1.com/login", "https://www.paypal.com.secure-login.xyz/", "http://arnazon.com",
                  "https://appleid-verify.com", "http://micr0soft-support.net", "https://login.netflix.com.account-update.io"):
            self.assertIn("url_lookalike", self.codes(u), u)

    def test_other_tricks(self):
        self.assertIn("url_userinfo", self.codes("http://www.paypal.com@evil.example.net/"))
        self.assertIn("url_ip", self.codes("http://192.168.4.7/login"))
        self.assertIn("url_shortener", self.codes("https://bit.ly/3xYz"))
        self.assertIn("url_punycode", self.codes("https://xn--pypal-4ve.com"))
        self.assertIn("url_tld", self.codes("https://my-parcel.top/track"))

    def test_registrable_domain(self):
        self.assertEqual(sc.registrable("login.secure.paypal.com"), "paypal.com")
        self.assertEqual(sc.registrable("www.bank.co.uk"), "bank.co.uk")
        self.assertEqual(sc.registrable("localhost"), "localhost")

    def test_extract_urls_ignores_emails(self):
        us = sc.extract_urls("mail me at bob@example.com or visit www.paypa1.com/x and https://good.org.")
        self.assertIn("www.paypa1.com/x", us)
        self.assertIn("https://good.org", us)
        self.assertNotIn("bob@example.com", us)


class Combine(unittest.TestCase):
    def test_model_cannot_clear_a_local_scam(self):
        local = sc.analyze("Pay with gift cards now or be arrested. Don't tell anyone.")
        v = sc.combine(local, {"verdict": "ok", "answer": "Looks fine."})
        self.assertEqual(v["verdict"], "scam")

    def test_model_can_raise(self):
        local = sc.analyze("Hi, this is your cousin, can you help me out?")
        v = sc.combine(local, {"verdict": "scam", "answer": "A stranger is pretending to be family. Do not send money."})
        self.assertEqual(v["verdict"], "scam")
        self.assertEqual(v["say"], "A stranger is pretending to be family.")

    def test_model_sentence_trimmed_to_one(self):
        v = sc.combine(sc.analyze("ok"), {"verdict": "suspicious", "answer": "First. Second sentence here."})
        self.assertEqual(v["say"], "First.")

    def test_garbage_model_ignored(self):
        local = sc.analyze("hello")
        self.assertEqual(sc.combine(local, {"verdict": "banana"}), local)
        self.assertEqual(sc.combine(local, None), local)

    def test_check_survives_dead_model(self):
        def boom(text, image):
            raise OSError("down")
        v = sc.check("Pay with gift cards now or you will be arrested", None, ask=boom)
        self.assertEqual(v["verdict"], "scam")

    def test_screenshot_text_gets_local_rules_too(self):
        ask = lambda text, image: {"verdict": "ok", "answer": "Looks normal.",  # noqa: E731
                                   "text": "Your computer is infected. Call Microsoft support and install AnyDesk."}
        v = sc.check("", b"png", ask=ask)
        self.assertEqual(v["verdict"], "scam")

    def test_nothing_to_check(self):
        self.assertEqual(sc.check("", None, ask=None)["verdict"], "none")

    def test_card_shape(self):
        c = sc.card_for(sc.analyze("Pay with gift cards now or you will be arrested"))
        self.assertEqual((c["type"], c["level"]), ("scam", "scam"))
        self.assertTrue(c["tip"])
        ok = sc.card_for(sc.analyze("see you at 7"))
        self.assertEqual(ok["level"], "ok")
        self.assertNotIn("tip", ok)


class RunCheck(unittest.TestCase):
    def test_clipboard_source(self):
        with mock.patch.object(sc, "read_clipboard", return_value="Your account is locked, verify at http://paypa1.com"):
            r = sc.run_check("clipboard", ask=None)
        self.assertEqual(r["card"]["level"], "scam")
        self.assertEqual(r["say"], r["card"]["text"])

    def test_empty_clipboard_asks_to_copy(self):
        with mock.patch.object(sc, "read_clipboard", return_value=""):
            r = sc.run_check("clipboard")
        self.assertEqual(r["card"]["level"], "none")

    def test_auto_prefers_selection_then_clipboard_without_model(self):
        with mock.patch.object(sc, "MODEL", None), mock.patch.object(sc, "read_selection", return_value=""), \
                mock.patch.object(sc, "read_clipboard", return_value="Pay with gift cards or be arrested"), \
                mock.patch.object(sc, "capture_screen") as cap:
            r = sc.run_check("auto")
        cap.assert_not_called()
        self.assertEqual(r["card"]["level"], "scam")

    def test_auto_screenshots_when_a_model_exists(self):
        ask = mock.Mock(return_value={"verdict": "ok", "answer": "It is a normal page."})
        with mock.patch.object(sc, "read_selection", return_value=""), \
                mock.patch.object(sc, "capture_screen", return_value=b"png"):
            r = sc.run_check("auto", ask=ask)
        ask.assert_called_once()
        self.assertEqual(r["card"]["level"], "ok")
        self.assertEqual(r["say"], "It is a normal page.")

    def test_phrases(self):
        self.assertEqual(sc.source_of("is this selected message a scam"), "selection")
        self.assertEqual(sc.source_of("is what i copied a scam"), "clipboard")
        self.assertEqual(sc.source_of("is this page a scam"), "screen")
        self.assertEqual(sc.source_of("is this a scam"), "auto")

    def test_quick_rule(self):
        import quick
        self.assertEqual(quick.match("is this a scam")[1]["do"], "scam_check")
        self.assertEqual(quick.match("Nimbus, is this email legit?")[1]["do"], "scam_check")
        for t in ("is this song good", "is it real", "is the weather real", "what time is it"):
            m = quick.match(t)
            self.assertFalse(m and m[1]["do"] == "scam_check", t)


PROCS = [(1, "systemd"), (200, "firefox"), (310, "AnyDesk.exe"), (311, "anydesk"), (400, "TeamViewer_Service.exe"),
         (401, "teamviewerd"), (500, "QuickAssist.exe"), (600, "rustdesk")]


class Guard(unittest.TestCase):
    def test_detects_launches_not_background_daemons(self):
        f = sc.detect(PROCS)
        self.assertEqual(set(f), {"anydesk", "quickassist", "rustdesk"})
        self.assertEqual(sorted(f["anydesk"]["pids"]), [310, 311])
        self.assertEqual(sc.detect([(1, "TeamViewer.exe")]).get("teamviewer", {}).get("name"), "TeamViewer")

    def test_allow_list(self):
        self.assertNotIn("rustdesk", sc.detect(PROCS, {"rustdesk"}))

    def test_warns_once_then_again_after_relaunch(self):
        events, procs = [], [[(1, "init")]]
        g = sc.Guard(lambda ev, d: events.append((ev, d)), {}, procs=lambda: procs[0])
        self.assertEqual(g.tick(), [])
        procs[0] = [(1, "init"), (77, "AnyDesk")]
        first = g.tick()
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["type"], "scamguard")
        self.assertEqual(first[0]["pids"], [77])
        self.assertEqual(g.tick(), [])                   # same process, no nagging
        procs[0] = [(1, "init")]
        g.tick()
        procs[0] = [(1, "init"), (88, "AnyDesk")]
        self.assertEqual(len(g.tick()), 1)               # launched again: warn again

    def test_not_now_keeps_that_session_quiet(self):
        events, procs = [], [[(77, "anydesk")]]
        g = sc.Guard(lambda ev, d: events.append((ev, d)), {}, procs=lambda: procs[0])
        g.tick()
        g.ignore("anydesk")
        g.shown.clear()                                  # even if it were re-evaluated
        self.assertEqual(g.tick(), [])
        procs[0] = [(78, "anydesk")]                     # a new process is a new session
        self.assertEqual(len(g.tick()), 1)

    def test_config_allow(self):
        g = sc.Guard(lambda *a: None, {"scamcheck": {"allow": ["AnyDesk"]}}, procs=lambda: [(1, "anydesk")])
        self.assertEqual(g.tick(), [])

    def test_end_session_posix_terminates_pids(self):
        if sc.WIN:
            self.skipTest("posix path")
        killed = []
        with mock.patch.object(sc.os, "kill", side_effect=lambda pid, sig: killed.append((pid, sig))
                               if sig != 0 else (_ for _ in ()).throw(OSError())):
            msg = sc.end_session([77, 78], "anydesk")
        self.assertEqual({p for p, _ in killed}, {77, 78})
        self.assertIn("closed", msg)

    def test_end_session_windows_uses_taskkill(self):
        with mock.patch.object(sc, "WIN", True), mock.patch.object(sc.subprocess, "run",
                                                                   return_value=mock.Mock(returncode=0)) as run:
            sc.end_session([5], "quickassist")
        self.assertEqual(run.call_args[0][0][:2], ["taskkill", "/PID"])

    def test_end_session_failure_is_honest(self):
        with mock.patch.object(sc.os, "kill", side_effect=PermissionError()):
            self.assertIn("could not", sc.end_session([5]))

    def test_buttons_route_through_card_action(self):
        events = []
        g = sc.Guard(lambda ev, d: events.append((ev, d)), {}, procs=lambda: [(77, "anydesk")])
        g.tick()
        with mock.patch.object(sc, "GUARD", g), mock.patch.object(sc, "end_session", return_value="closed") as end:
            self.assertTrue(sc.card_action("scam_end", "anydesk"))
            end.assert_called_once_with([77], "anydesk")
            self.assertFalse(sc.card_action("copy", "x"))
        self.assertIn(("card", {"type": "cancelled", "id": ""}), events)

    def test_contact_draft_is_a_draft_only(self):
        cfg = {"scamcheck": {"trusted_contact": {"name": "Priya", "email": "priya@example.com", "phone": "+91 99999 99999"}}}
        events, copied, composed = [], [], []
        g = sc.Guard(lambda ev, d: events.append((ev, d)), cfg, procs=lambda: [(77, "anydesk")])
        cards = g.tick()
        self.assertTrue(cards[0]["contact"])
        d = g.notify_contact("anydesk", copy=copied.append, compose=lambda *a: composed.append(a))
        self.assertIn("AnyDesk", d["body"])
        self.assertEqual(copied, [d["body"]])
        self.assertEqual(composed[0][0], "priya@example.com")   # opens a compose window; nothing is sent
        self.assertTrue(any("press Send" in str(d) for ev, d in events if ev == "say"))

    def test_no_contact_configured(self):
        events = []
        g = sc.Guard(lambda ev, d: events.append((ev, d)), {}, procs=lambda: [(77, "anydesk")])
        self.assertFalse(g.tick()[0]["contact"])
        composed = []
        g.notify_contact("anydesk", copy=lambda t: None, compose=lambda *a: composed.append(a))
        self.assertEqual(composed, [])

    def test_guard_card_is_plain_language(self):
        c = sc.guard_card("anydesk", "AnyDesk", [1])
        self.assertIn("scammer", c["text"])
        self.assertNotIn("RAT", c["text"])

    def test_off_switch_and_mac(self):
        with mock.patch.object(sc, "GUARD", None):
            self.assertIsNone(sc.start_guard(lambda *a: None, {"scamcheck": {"guard": False}}))
            with mock.patch.object(sc, "MAC", True):
                self.assertIsNone(sc.start_guard(lambda *a: None, {}))


if __name__ == "__main__":
    unittest.main()
