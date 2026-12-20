"""r29d: 'Start us' opened Spotify and ticked (a 2-letter loose match inside 'music player'); 'open milk from Blinkit'
died with 'the last step failed' because the wallet was locked and nobody said so."""
import unittest
from unittest import mock

import desktop
import nimbusd


class Bridge:
    up = False


class OpenJunk(unittest.TestCase):
    APPS = [("spotify", ["spotify", "spotify", "spotify", "music player"]), ("org.gnome.Nautilus", ["org.gnome.nautilus", "nautilus", "files"])]

    def cmd(self, target):
        with mock.patch.object(desktop, "WIN", False), mock.patch.object(desktop.sys, "platform", "linux"), \
                mock.patch.object(desktop, "desktop_apps", return_value=self.APPS):
            return desktop.open_command(target)

    def test_two_letter_scrap_matches_nothing(self):
        for t in ("us", "it", "me"):
            with self.assertRaises(ValueError, msg=t):
                self.cmd(t)

    def test_real_loose_names_still_open(self):
        self.assertEqual(self.cmd("music player"), "gtk-launch 'spotify'")
        self.assertEqual(self.cmd("spot"), "gtk-launch 'spotify'")

    def test_start_us_fast_path_runs_an_open_that_fails(self):
        with mock.patch.object(desktop, "desktop_apps", return_value=self.APPS):
            say, acts = nimbusd.fast_path("Start us", Bridge())
        self.assertEqual(acts, [{"do": "open", "target": "us"}])

    def test_open_action_raises_cannot_do(self):
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.text, t.dry, t.hands, t.d, t.lctx = "start us", False, mock.Mock(), mock.MagicMock(), None
        t.cmd_delete, t.cmd_key, t.stopped = None, "", False
        with mock.patch.object(nimbusd, "open_command", side_effect=ValueError("no app")), \
                mock.patch.object(nimbusd.lh, "gate", return_value="ok"), \
                mock.patch.object(nimbusd.PROFILES, "blocked", return_value=""), \
                mock.patch.object(t, "seen_action", return_value={}, create=True):
            with self.assertRaises(nimbusd.CannotDo) as c:
                t.act({"do": "open", "target": "us"}, [])
        self.assertIn("could not find", c.exception.say)
        self.assertNotIsInstance(c.exception, nimbusd.TellUser)


class ShopOrder(unittest.TestCase):
    def test_open_and_order_go_to_the_same_flow(self):
        for phrase in ("open milk from Blinkit", "order milk from Blinkit", "Order milk from blinkit please"):
            say, acts = nimbusd.fast_path(phrase, Bridge())
            self.assertEqual(acts, [{"do": "shop_order", "text": "order milk from Blinkit"}], phrase)
            self.assertIn("confirmation card", say)

    def test_say_reads_plainly_and_pay_phrases_go_to_the_model(self):
        say, _ = nimbusd.fast_path("buy milk from amazon", Bridge())
        self.assertTrue(say.startswith("Starting an order for milk on Amazon.in."), say)
        self.assertNotIn("Starting a Amazon", say)
        for phrase in ("order milk from blinkit and pay", "open it", "open this"):
            got = nimbusd.fast_path(phrase, Bridge())
            self.assertFalse(got and got[1] and got[1][0]["do"] in ("shop_order", "open"), phrase)

    def test_not_a_shop_is_left_alone(self):
        got = nimbusd.fast_path("open milk from the fridge", Bridge())
        self.assertFalse(got and got[1] and got[1][0]["do"] == "shop_order")

    def _task(self, err):
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.d = mock.Mock()
        t.d.shop.start.side_effect = RuntimeError(err)
        t.dry = False
        return t

    def test_locked_wallet_is_a_failure_with_the_reason(self):
        with self.assertRaises(nimbusd.CannotDo) as c:
            self._task("wallet: locked").shop_order({"text": "order milk from Blinkit"})
        self.assertIn("wallet is locked", c.exception.say)
        self.assertNotIn("wallet: locked", c.exception.say)

    def test_other_reasons_are_plain(self):
        with self.assertRaises(nimbusd.CannotDo) as c:
            self._task("no saved address called home: add it in the wallet first").shop_order({"text": "order milk from Blinkit"})
        self.assertTrue(c.exception.say.startswith("No saved address called home"))


class ShopAnySite(unittest.TestCase):
    """Any shop or site the user names is shopped the same way; none is refused for lacking an adapter."""

    def link(self):
        link = nimbusd.ShopLink.__new__(nimbusd.ShopLink)
        return link

    def test_named_shops_bring_their_exact_origins_as_hints(self):
        for said, name, origin in (("blinkit", "Blinkit", "https://blinkit.com"), ("Zepto", "Zepto", "https://www.zeptonow.com"),
                                   ("swiggy instamart", "Swiggy Instamart", "https://www.swiggy.com"), ("amazon", "Amazon.in", "https://www.amazon.in"),
                                   ("amazon.in", "Amazon.in", "https://www.amazon.in"), ("flipkart", "Flipkart", "https://www.flipkart.com")):
            g = self.link()._resolve_merchant(said)
            self.assertEqual((g.name, g.origins[0]), (name, origin), said)

    def test_any_site_or_url_the_user_names(self):
        for said, origin in (("shop.example.com", "https://shop.example.com"), ("https://www.bigbasket.com/x?y=1", "https://www.bigbasket.com"),
                             ("nykaa", "https://www.nykaa.com"), ("big basket", "https://www.bigbasket.com")):
            g = self.link()._resolve_merchant(said)
            self.assertEqual(g.origins, (origin,), said)
            self.assertEqual(g.search_url_tpl, "")

    def test_look_alikes_and_unsafe_hosts_are_refused_in_plain_words(self):
        for said in ("blinkitt.com", "http://blinkit.com", "10.0.0.5", "xn--blinkit-x9a.com", "localhost"):
            with self.assertRaises(RuntimeError, msg=said) as c:
                self.link()._resolve_merchant(said)
            self.assertTrue(str(c.exception).startswith(("I will not shop on", "I don't know a shop")), str(c.exception))
        with self.assertRaises(RuntimeError):
            self.link()._resolve_merchant("")

    def test_fast_path_takes_a_named_site_too(self):
        say, acts = nimbusd.fast_path("buy a phone case on shop.example.com", Bridge())
        self.assertEqual(acts, [{"do": "shop_order", "text": "order a phone case from shop.example.com"}])
        self.assertIn("confirmation card", say)
        say, acts = nimbusd.fast_path("order milk from https://www.bigbasket.com/p please", Bridge())
        self.assertEqual(acts[0]["text"], "order milk from www.bigbasket.com")

    def test_a_stopped_order_is_always_said(self):
        from shop.flow import FlowResult
        said = []
        ui = nimbusd._ShopUi(mock.Mock(), "t1", "local", "Blinkit")
        with mock.patch.object(nimbusd, "emit", side_effect=lambda ev, d: said.append((ev, d))):
            ui.show_result(FlowResult("failed", "driver:add_had_no_effect", "add_to_cart"))
            ui.show_result(FlowResult("cancelled", "user_declined", "confirm"))
            ui.show_result(FlowResult("placed", "", "done", order_id="ORD123456"))
        spoken = [d for ev, d in said if ev == "say"]
        self.assertEqual(len(spoken), 2)
        self.assertIn("Blinkit", spoken[0])
        self.assertIn("did not react", spoken[0])
        self.assertTrue(spoken[1].startswith("Order placed"))

    def test_failure_card_has_a_plain_title_and_sentence_never_a_code(self):
        """r50: 'Payment did not complete' / 'driver:product_moved' for an order stopped before any payment."""
        import re
        from shop.explain import _WHAT, TITLE_PAYMENT, TITLE_STOPPED
        from shop.flow import FlowResult
        for reason in list(_WHAT) + ["driver:product_moved", "driver:weird_new_code", "not_found:0", "approval_refused:x", "page_blocked"]:
            for state in ("failed", "search", "add_to_cart", "verify", "confirm", "blocked"):
                for status in ("failed", "blocked"):
                    said = []
                    ui = nimbusd._ShopUi(mock.Mock(), "t1", "local", "Blinkit")
                    with mock.patch.object(nimbusd, "emit", side_effect=lambda ev, d: said.append((ev, d))):
                        ui.show_result(FlowResult(status, reason, state))
                    st = [d for ev, d in said if ev == "shop_state"][0]
                    self.assertFalse(re.search(r"driver:|[a-z]+_[a-z_]+", st["message"].replace("a safety rule stopped it", "")), st["message"])
                    self.assertTrue(st["message"].startswith("I stopped"), st["message"])
                    want = TITLE_PAYMENT if reason == "payment_failed" else TITLE_STOPPED
                    self.assertEqual(st["title"], want, (reason, state))
        said = []
        ui = nimbusd._ShopUi(mock.Mock(), "t1", "local", "Blinkit")
        with mock.patch.object(nimbusd, "emit", side_effect=lambda ev, d: said.append((ev, d))):
            ui.show_result(FlowResult("failed", "driver:product_moved", "failed"))
        st = [d for ev, d in said if ev == "shop_state"][0]
        self.assertEqual(st["title"], "Order stopped")
        self.assertIn("the product moved on the page", st["message"])
        self.assertNotIn("driver:", st["message"])
        self.assertIn("Nothing was bought", st["message"])

    def test_cancelled_and_cart_changed_texts_are_plain(self):
        from shop.flow import FlowResult
        said = []
        ui = nimbusd._ShopUi(mock.Mock(), "t1", "local", "Blinkit")
        with mock.patch.object(nimbusd, "emit", side_effect=lambda ev, d: said.append((ev, d))):
            ui.show_result(FlowResult("cancelled", "user_declined", "confirm"))
            ui.cart_changed((), ("cart_changed", "origin_mismatch"))
        states = [d for ev, d in said if ev == "shop_state"]
        self.assertEqual(states[0]["title"], "Stopped")
        self.assertNotIn("user_declined", states[0]["message"])
        self.assertEqual(states[1]["title"], "Order stopped")
        self.assertNotIn("origin_mismatch", states[1]["message"])
        self.assertNotIn("cart_changed", states[1]["message"].replace("The cart changed", ""))

    def test_a_payment_that_was_attempted_keeps_the_payment_title(self):
        from shop.explain import title
        from shop.flow import FlowResult
        self.assertEqual(title(FlowResult("failed", "payment_failed", "pay")), "Payment did not complete")
        self.assertEqual(title(FlowResult("unconfirmed", "x", "pay")), "Not sure it went through")


if __name__ == "__main__":
    unittest.main()
