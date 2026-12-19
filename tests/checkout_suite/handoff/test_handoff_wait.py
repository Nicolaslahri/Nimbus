"""The wait loop: capture paused, screenshots off, cancellable, never a pay click, resumes on the next page kind."""
import unittest

from tests.checkout_suite.handoff import support as S
from tests.checkout_suite.handoff.support import FakeClock, G, btn, fld, txt

from checkout.handoff import (CancelToken, HandoffWaiter, RecordingCapture, detect_handoffs,
                              primary_handoff, request_cvv_secure_input)
from checkout.types import FieldRef, HandoffKind as K, PageKind

OTP_PAGE = G(txt("a", "Enter the OTP sent to your phone"), fld("o", name="otp"), btn("v", "Verify"))
ADDRESS_PAGE = G(fld("l1", autocomplete=("address-line1",), label="Address line 1"), fld("pc", label="Pincode"),
                 btn("s", "Save address"), path="/address")
CART_PAGE = G(txt("c", "Your cart"), btn("co", "Checkout"), path="/cart")
CAPTCHA_PAGE = G(S.N("c", "captcha", tag="div"), txt("t", "Verify you are human"))


def kind_of(g):
    if g.url_path == "/address":
        return PageKind.address
    if g.url_path == "/cart":
        return PageKind.cart
    s = primary_handoff(g)
    if s and s.kind == K.OTP:
        return PageKind.handoff_otp
    if s and s.kind == K.CAPTCHA:
        return PageKind.handoff_captcha
    return PageKind.unknown


def make_waiter(pages, cap=None, **kw):
    """pages: list of graphs served one per poll; the last repeats forever."""
    clock = FakeClock()
    cap = cap or RecordingCapture()
    state = {"i": 0, "seen": []}

    def observe():
        state["seen"].append((cap.paused, cap.screenshots_disabled))
        g = pages[min(state["i"], len(pages) - 1)]
        state["i"] += 1
        return g

    kw.setdefault("page_kind_of", kind_of)
    w = HandoffWaiter(observe, capture=cap, clock=clock, poll_interval=0.5, **kw)
    return w, cap, clock, state


class WaitTests(unittest.TestCase):
    def sig(self, g=OTP_PAGE):
        return detect_handoffs(g)[0]

    def test_resumes_when_next_page_stable(self):
        w, cap, clock, st = make_waiter([OTP_PAGE, OTP_PAGE, ADDRESS_PAGE, ADDRESS_PAGE, ADDRESS_PAGE])
        out = w.wait(self.sig())
        self.assertEqual(out.status, "resumed")
        self.assertEqual(out.next_page, PageKind.address)
        self.assertTrue(out.requires_reverify)
        self.assertFalse(out.may_click_pay)

    def test_capture_paused_and_screenshots_off_during_wait_then_restored(self):
        w, cap, clock, st = make_waiter([OTP_PAGE, ADDRESS_PAGE, ADDRESS_PAGE])
        self.assertFalse(cap.paused)
        w.wait(self.sig())
        self.assertTrue(st["seen"])
        self.assertTrue(all(p and s for p, s in st["seen"]), st["seen"])
        self.assertFalse(cap.paused)
        self.assertFalse(cap.screenshots_disabled)
        self.assertEqual(cap.history[:2], ["pause", "shots_off"])
        self.assertEqual(cap.history[-2:], ["shots_on", "resume"])

    def test_flicker_needs_stable_polls(self):
        w, cap, clock, st = make_waiter([OTP_PAGE, ADDRESS_PAGE, OTP_PAGE, ADDRESS_PAGE, ADDRESS_PAGE], stable_polls=2)
        out = w.wait(self.sig())
        self.assertEqual(out.status, "resumed")
        self.assertEqual(st["i"], 5)  # the one-poll blip did not resume

    def test_cancel_stops_promptly_and_restores_capture(self):
        cancel = CancelToken()
        cap = RecordingCapture()
        clock = FakeClock()
        n = {"i": 0}

        def observe():
            n["i"] += 1
            if n["i"] == 3:
                cancel.cancel()
            return OTP_PAGE

        w = HandoffWaiter(observe, kind_of, capture=cap, cancel=cancel, clock=clock)
        out = w.wait(self.sig())
        self.assertEqual(out.status, "cancelled")
        self.assertEqual(n["i"], 3)
        self.assertFalse(cap.paused)
        self.assertFalse(cap.screenshots_disabled)

    def test_already_cancelled_never_observes(self):
        cancel = CancelToken()
        cancel.cancel()
        called = []
        w = HandoffWaiter(lambda: called.append(1) or OTP_PAGE, kind_of, cancel=cancel, clock=FakeClock())
        self.assertEqual(w.wait(self.sig()).status, "cancelled")
        self.assertFalse(called)

    def test_timeout_abandons_it_never_proceeds(self):
        w, cap, clock, st = make_waiter([OTP_PAGE], abandon_after=10.0)
        out = w.wait(self.sig())
        self.assertEqual(out.status, "abandoned")
        self.assertFalse(out.resumed)
        self.assertFalse(out.may_click_pay)
        self.assertGreaterEqual(clock.t, 10.0)
        self.assertFalse(cap.paused)

    def test_waiter_has_no_way_to_act_on_the_page(self):
        w, *_ = make_waiter([OTP_PAGE])
        for name in dir(w):
            self.assertNotRegex(name, r"(?i)click|perform|fill|type|pay|submit|press", name)
        out = HandoffWaiter(lambda: OTP_PAGE, kind_of, clock=FakeClock(), abandon_after=1).wait(self.sig())
        self.assertFalse(hasattr(out, "click"))
        self.assertIs(type(out).may_click_pay.fget(out), False)

    def test_superseded_by_captcha(self):
        w, cap, clock, st = make_waiter([OTP_PAGE, CAPTCHA_PAGE])
        out = w.wait(self.sig())
        self.assertEqual(out.status, "superseded")
        self.assertEqual(out.superseded_by.kind, K.CAPTCHA)

    def test_observe_errors_are_retried(self):
        n = {"i": 0}

        def observe():
            n["i"] += 1
            if n["i"] < 3:
                raise RuntimeError("extension reconnecting")
            return ADDRESS_PAGE

        out = HandoffWaiter(observe, kind_of, clock=FakeClock(), stable_polls=2).wait(self.sig())
        self.assertEqual(out.status, "resumed")

    def test_capture_restored_when_page_classifier_raises(self):
        cap = RecordingCapture()

        def boom(g):
            raise ValueError("bug")

        w = HandoffWaiter(lambda: ADDRESS_PAGE, boom, capture=cap, clock=FakeClock())
        with self.assertRaises(ValueError):
            w.wait(self.sig())
        self.assertFalse(cap.paused)
        self.assertFalse(cap.screenshots_disabled)

    def test_without_classifier_resumes_on_structure_change(self):
        w = HandoffWaiter(lambda: ADDRESS_PAGE, None, clock=FakeClock(), stable_polls=2)
        seq = [OTP_PAGE, ADDRESS_PAGE, ADDRESS_PAGE]
        it = iter(seq)
        w.observe = lambda: next(it, ADDRESS_PAGE)
        self.assertEqual(w.wait(self.sig()).status, "resumed")

    def test_expected_next_restricts_resume(self):
        pages = [OTP_PAGE, CART_PAGE, CART_PAGE, ADDRESS_PAGE, ADDRESS_PAGE]
        w, cap, clock, st = make_waiter(pages)
        out = w.wait(self.sig(), expected_next=[PageKind.address])
        self.assertEqual(out.next_page, PageKind.address)
        self.assertEqual(st["i"], 5)

    def test_notifier_gets_static_cards_and_reminders(self):
        cards = []
        w, cap, clock, st = make_waiter([OTP_PAGE], notify=cards.append, abandon_after=200.0, remind_every=60.0)
        w.wait(self.sig())
        self.assertGreaterEqual(len(cards), 3)
        self.assertTrue(all(c.kind == K.OTP for c in cards))
        self.assertIn("OTP", cards[0].title)
        self.assertTrue(cards[0].title_hi)

    def test_notifier_failure_does_not_break_wait(self):
        def bad(card):
            raise RuntimeError("ui gone")

        w, *_ = make_waiter([OTP_PAGE, ADDRESS_PAGE, ADDRESS_PAGE], notify=bad)
        self.assertEqual(w.wait(self.sig()).status, "resumed")

    def test_no_value_ever_reaches_the_waiter_outputs(self):
        w, cap, clock, st = make_waiter([OTP_PAGE, ADDRESS_PAGE, ADDRESS_PAGE])
        out = w.wait(self.sig())
        self.assertNotIn("123456", repr(out) + repr(cap.history))


class CvvSecureInputTests(unittest.TestCase):
    def setUp(self):
        from checkout.wallet_bridge import StubWallet
        self.w = StubWallet(task_origins=["https://shop.example"])
        self.g = G(fld("csc", autocomplete=("cc-csc",), label="CVV"), btn("p", "Pay"), origin="https://shop.example")
        self.sig = detect_handoffs(self.g)[0]

    def test_cvv_only_through_secure_input_callback(self):
        self.assertEqual(self.sig.kind, K.CVV)
        self.assertTrue(self.w.authorise_origin("card:hdfc-visa", "https://shop.example", "https://checkout.razorpay.com"))
        t = request_cvv_secure_input(self.w, self.sig, "card:hdfc-visa", FieldRef("csc", "", "https://checkout.razorpay.com"))
        self.assertTrue(t.ok, t.reason)
        # the engine's ordinary fill path refuses CVV
        t2 = self.w.request_fill("card:hdfc-visa", "cc-csc", FieldRef("csc", "", "https://checkout.razorpay.com"))
        self.assertFalse(t2.ok)
        self.assertEqual(t2.reason, "cvv_secure_input_only")

    def test_secure_input_refuses_wrong_target_or_kind(self):
        otp = detect_handoffs(G(txt("a", "Enter OTP"), fld("o", name="otp")))[0]
        with self.assertRaises(ValueError):
            request_cvv_secure_input(self.w, otp, "card:hdfc-visa", FieldRef("o"))
        with self.assertRaises(ValueError):
            request_cvv_secure_input(self.w, self.sig, "card:hdfc-visa", FieldRef("not-the-csc"))


if __name__ == "__main__":
    unittest.main()
