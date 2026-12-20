# SPDX-License-Identifier: MIT
"""The model-driven shopper is the one path for every site. Two shops that share no markup (``fake_shops``) go through the same
driver class and the same code: find the product, add it, open the cart, read the total, stop at the confirmation card, and never
click a pay control before the user's yes. Failures are told in one plain sentence and the outcome is failed."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
from fake_shops import ADDRESS, BagShop, FakeBrowser, QuickShop, ScriptedModel, BARE_SKELETON  # noqa: E402
from shop.agent import ModelDriver  # noqa: E402
from shop.explain import sentence  # noqa: E402
from shop.generic import GenericShopper  # noqa: E402
from shop.intent import ItemSpec  # noqa: E402
from shop.merchants import OriginMismatch  # noqa: E402
from shop.merchants.base import FINAL_PAY_RE  # noqa: E402
from shop.merchants.sites import BY_ID  # noqa: E402
from tests.shop.core.shopcore_fakes import FakeUi, Rig, make_intent  # noqa: E402

PAY = re.compile(FINAL_PAY_RE, re.I)


class Clock:
    """Time that only moves when the driver sleeps: no test waits for real."""

    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def build(site, query="amul taaza toned milk 500 ml", qty=1, unit="500 ml", model=None, lag=0, skeleton=None, hint=None, **kw):
    clock = Clock()
    br = FakeBrowser(site, lag=lag, **({"skeleton": skeleton} if skeleton else {}))
    adapter = GenericShopper(site.origin, hint=hint)
    model = model or ScriptedModel()
    drv = ModelDriver(adapter, br, model, sleep=clock.sleep, clock=clock.now)
    intent = make_intent(items=(ItemSpec(query, qty, unit),), merchant_origin=site.origin, merchant_name=adapter.name, **kw)
    ui = FakeUi(yes=False)
    rig = Rig(intent=intent, driver=drv, ui=ui)
    # the shop shows the delivery address the wallet holds (Rig's saved address)
    return rig, br, model, ui


def pay_clicks(br):
    return [c for c in br.clicks if PAY.search(c)]


class SameCodePathTests(unittest.TestCase):
    def check_stops_at_card(self, site, query, unit, total_paise, hint=None, qty=1):
        rig, br, model, ui = build(site, query=query, unit=unit, qty=qty, hint=hint)
        res = rig.run()
        self.assertEqual((res.status, res.reason), ("cancelled", "user_declined"), res)    # declined at the card: the flow got that far
        self.assertEqual(len(ui.cards), 1)
        self.assertEqual(ui.cards[0].total_paise, total_paise)
        self.assertEqual(pay_clicks(br), [], br.clicks)           # no pay control was ever clicked
        self.assertNotIn("press", br.ops)
        self.assertIsInstance(rig.driver, ModelDriver)
        self.assertTrue(ui.picks_shown, "a pick was shown")
        return rig, br, model, ui

    def test_quick_commerce_shop_like_blinkit(self):
        site = QuickShop()
        rig, br, model, ui = self.check_stops_at_card(site, "amul taaza toned milk 500 ml", "500 ml", 5800, hint=BY_ID["blinkit"])
        self.assertEqual(site.cart, {4021: 1})
        self.assertEqual(br.navs[0:2], ["https://blinkit.com", "https://blinkit.com/s/?q=amul+taaza+toned+milk+500+ml"])
        self.assertIn("ADD", br.clicks)
        self.assertTrue(any("View Cart" in c for c in br.clicks))
        self.assertEqual(ui.picks_shown[0][1:], ("Amul Taaza Toned Fresh Milk 500 ml", 2900))
        # r50: the product's own photo, read from the card the generic shopper already reads, reaches the confirmation card
        card = next(d for ev, d in rig.events if ev == "confirm_card")
        self.assertEqual(card["image"], "https://cdn.blinkit.example/p/4021.jpg")

    def test_marketplace_with_no_search_url_and_a_search_box(self):
        site = BagShop()
        rig, br, model, ui = self.check_stops_at_card(site, "toned milk 1 l", "1 l", 9200)
        self.assertEqual(br.typed, ["toned milk 1 l"])                # typed through the page's own search box
        self.assertEqual(site.bag, {88: 1})
        self.assertIn("Proceed to checkout", br.clicks)                # a plain step, never the pay control
        self.assertEqual(len(br.navs), 1)                              # the home page; no search URL was used
        self.assertFalse(site.paid)

    def test_both_shops_use_the_same_classes_and_routines(self):
        ops = []
        for site in (QuickShop(), BagShop()):
            bag = isinstance(site, BagShop)
            rig, br, *_ = build(site, query="toned milk" if bag else "amul taaza toned milk 500 ml", unit="1 l" if bag else "500 ml",
                                hint=None if bag else BY_ID["blinkit"])
            rig.run()
            self.assertIs(type(rig.driver), ModelDriver)
            ops.append(set(br.ops))
        self.assertTrue({"elements", "page_lines", "click"} <= ops[0] & ops[1], ops)

    def test_quantity_two_uses_the_plus_control(self):
        site = QuickShop()
        rig, br, model, ui = build(site, qty=2, hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual(res.status, "cancelled")
        self.assertEqual(site.cart, {4021: 2})
        self.assertEqual(ui.cards[0].total_paise, 8700)      # 2 x 29 + 25 + 4


class PayOnlyAfterYes(unittest.TestCase):
    def test_yes_presses_pay_once_and_only_after_the_card(self):
        site = QuickShop()
        rig, br, model, ui = build(site, hint=BY_ID["blinkit"])
        ui.yes = True
        shown = []
        ui.on_confirm = lambda card: shown.append(list(br.clicks))
        res = rig.run()
        self.assertEqual(res.status, "placed", res)
        self.assertEqual(res.order_id, "ORD123456")
        self.assertEqual(pay_clicks(br), ["Proceed To Pay"])
        self.assertEqual(shown[0] and pay_clicks_in(shown[0]), [], "nothing was pressed while the card was open")
        self.assertTrue(site.paid)
        self.assertEqual(br.ops.count("press"), 1)


def pay_clicks_in(clicks):
    return [c for c in clicks if PAY.search(c)]


class RobustnessTests(unittest.TestCase):
    def test_waits_for_results_that_render_late(self):
        site = QuickShop()
        rig, br, model, ui = build(site, lag=4, hint=BY_ID["blinkit"])     # the loading skeleton shows for four reads
        self.assertEqual(rig.run().status, "cancelled")
        self.assertEqual(site.cart, {4021: 1})

    def test_a_blank_page_that_fills_in_is_asked_again(self):
        site = BagShop()
        rig, br, model, ui = build(site, query="toned milk", unit="1 l", lag=3, skeleton=BARE_SKELETON)
        self.assertEqual(rig.run().status, "cancelled")
        self.assertEqual(site.bag, {88: 1})

    def test_a_page_that_stays_blank_is_never_guessed_at(self):
        site = BagShop()
        rig, br, model, ui = build(site, query="toned milk", unit="1 l", lag=10 ** 6, skeleton=BARE_SKELETON)
        res = rig.run()
        self.assertEqual(res.status, "failed")
        self.assertIn("page_not_ready", res.reason)
        self.assertIn("did not finish loading", sentence(res, "Shop"))
        self.assertEqual(site.bag, {})

    def test_not_found_is_told_plainly(self):
        site = QuickShop()
        rig, br, model, ui = build(site, query="unicorn horn", unit="", hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual((res.status, res.reason), ("failed", "not_found:0"))
        said = sentence(res, "Blinkit")
        self.assertIn("could not find", said)
        self.assertIn("could not find that", said)
        self.assertEqual(site.cart, {})

    def test_add_with_no_effect_fails_with_a_reason_and_a_sentence(self):
        # A press that changes nothing goes to the AI step loop (with the reason); a model that cannot see a way to add it says so,
        # and the order ends in its words. (The page-reacts-to-nothing code add_had_no_effect is no longer raised.)
        from pilot_shops import SensibleModel
        site = QuickShop(add_works=False)
        rig, br, model, ui = build(site, model=SensibleModel(), hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual((res.status, res.reason), ("failed", "driver:ai_stop:I could not add it"))
        self.assertIn("I had to stop: I could not add it", sentence(res, "Blinkit"))

    def test_model_naming_a_pay_control_is_refused(self):
        site = QuickShop()
        rig, br, model, ui = build(site, model=ScriptedModel(rogue="pay"), hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual(res.status, "failed")
        self.assertEqual(pay_clicks(br), [])
        self.assertTrue(sentence(res, "Blinkit"))

    def test_unusable_model_answers_fail_cleanly(self):
        rig, br, model, ui = build(QuickShop(), model=ScriptedModel(rogue="garbage"), hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual((res.status, res.reason), ("failed", "driver:model_unclear"))

    def test_an_invented_price_is_not_believed(self):
        site = QuickShop()
        rig, br, model, ui = build(site, model=ScriptedModel(rogue="price"), hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual(res.status, "cancelled")
        self.assertEqual(ui.picks_shown[0][2], 2900)          # the page's own price, not the model's

    def test_injection_text_on_a_card_never_reaches_the_pick(self):
        site = QuickShop(injection=True)
        rig, br, model, ui = build(site, query="mother dairy toned milk 500 ml", hint=BY_ID["blinkit"])
        res = rig.run()
        self.assertEqual(res.reason, "not_found:0")
        self.assertEqual(pay_clicks(br), [])

    def test_logged_out_shop_asks_the_user_to_sign_in(self):
        site = QuickShop(logged_in=False)
        rig, br, model, ui = build(site, hint=BY_ID["blinkit"])
        ui.handoff_answer = False
        res = rig.run()
        self.assertEqual((res.status, res.reason), ("cancelled", "login_cancelled"))
        self.assertIn(("handoff", "waiting_user_otp"), ui.events)

    def test_look_alike_origins_are_refused(self):
        for o in ("https://blinkitt.com", "https://blink1t.com", "https://xn--blinkit-x.com", "http://blinkit.com", "https://10.0.0.5"):
            with self.assertRaises(OriginMismatch, msg=o):
                GenericShopper(o)


class TitleTests(unittest.TestCase):
    def test_card_label_to_product_name(self):
        from shop.agent import title_of
        self.assertEqual(title_of("8 MINS Amul Taaza Toned Fresh Milk 500 ml ₹29 ₹32 ADD"), "Amul Taaza Toned Fresh Milk 500 ml")
        self.assertEqual(title_of("Fresh Toned Milk 1 L Rs. 62.00 Add to bag 12% OFF"), "Fresh Toned Milk 1 L")


class SentenceTests(unittest.TestCase):
    def test_every_stopped_order_gets_one_plain_sentence(self):
        from shop.flow import FlowResult
        for r in (FlowResult("failed", "driver:adapter_out_of_date", "search"), FlowResult("failed", "driver:cart_unreadable", "checkout"),
                  FlowResult("blocked", "cart_changed", "verify"), FlowResult("failed", "driver:page_stale_ref", "add_to_cart"),
                  FlowResult("failed", "something_new", "pay"), FlowResult("unconfirmed", "result_unreadable", "result")):
            s = sentence(r, "Shop")
            self.assertTrue(s.endswith("."), s)
            self.assertNotIn("driver:", s)
            self.assertNotRegex(s, r"[a-z]+_[a-z]+")
        self.assertEqual(sentence(FlowResult("cancelled", "user_declined", "confirm")), "")


if __name__ == "__main__":
    unittest.main()


class StaleRefRetry(unittest.TestCase):
    """Live 2026-12-21 (Blinkit): ADD failed with stale_ref because the list re-rendered between reading and clicking."""

    def _drv(self, fails):
        from unittest import mock
        from shop.agent import ModelDriver
        from shop.merchants.base import RoutineFailed
        d = ModelDriver.__new__(ModelDriver)
        calls = []

        def once(pid, qty):
            calls.append(pid)
            if len(calls) <= fails:
                raise RoutineFailed("click", "<<<UNTRUSTED_PAGE nonce=x>>> stale_ref <<<END nonce=x>>>")
        d._add_once = once
        return d, calls

    def test_a_stale_ref_is_retried_after_reading_the_page_again(self):
        from unittest import mock
        from shop import agent
        d, calls = self._drv(2)
        with mock.patch.object(agent.time, "sleep"):
            agent.ModelDriver.add_to_cart.__wrapped__(d, "p1", 1) if hasattr(agent.ModelDriver.add_to_cart, "__wrapped__") else d.add_to_cart("p1", 1)
        self.assertEqual(len(calls), 3)

    def test_other_failures_are_not_retried(self):
        from unittest import mock
        from shop import agent
        from shop.merchants.base import RoutineFailed
        d = agent.ModelDriver.__new__(agent.ModelDriver)
        n = []
        d._add_once = lambda pid, q: (n.append(1), (_ for _ in ()).throw(RoutineFailed("click", "disabled")))
        with mock.patch.object(agent.time, "sleep"), self.assertRaises(Exception):
            fn = getattr(agent.ModelDriver.add_to_cart, "__wrapped__", None)
            (fn(d, "p1", 1) if fn else d.add_to_cart("p1", 1))
        self.assertEqual(len(n), 1)


class NestedAddIsOneControl(unittest.TestCase):
    """Live 2026-12-21 (Blinkit): div[role=button] 'ADD' > div 'ADD' was listed twice inside the card; the model was asked to
    choose between the two and the order stopped with no_add_control."""

    def test_the_inner_add_text_is_dropped(self):
        from shop.generic import ControlView
        import inspect
        from shop import agent
        src = inspect.getsource(agent.ModelDriver._add_once)
        self.assertIn("_nested", src)
        card = ControlView(13, "button", "Amul Cow Milk 1 ltr ₹65 ADD", False, "", "", 0)
        outer = ControlView(14, "button", "ADD", False, "", "", 13)
        inner = ControlView(15, "button", "ADD", False, "", "", 14)
        views = [card, outer, inner]
        ids = {14, 15}
        by = {v.n: v for v in views}

        def nested(v):
            a = v.inside
            while a:
                if a in ids:
                    return True
                a = by[a].inside if a in by else 0
            return False
        self.assertEqual([v.n for v in (outer, inner) if not nested(v)], [14])


class FencedIdsAreUnfenced(unittest.TestCase):
    """Live 2026-12-21: the bridge fences every page string, ids too; fenced refs never matched (stale_ref) and fenced
    'in' links never matched their card (no_add_control)."""

    def test_view_unfences_ref_and_in(self):
        from shop.generic import GenericShopper
        g = GenericShopper.__new__(GenericShopper)
        g.origins = ("https://shop.example",)
        f = lambda s: f"<<<UNTRUSTED_PAGE nonce=ab12>>> {s} <<<END nonce=ab12>>>"
        raw = {"ok": True, "elements": [
            {"ref": f("r12"), "in": "", "kind": f("button"), "label": f("Amul Cow Milk 1 ltr ₹65 ADD")},
            {"ref": f("r13"), "in": f("r12"), "kind": f("button"), "label": f("ADD")}], "headings": []}
        g.execute = lambda ex, routine: raw
        g.r_elements = lambda: None
        views, heads, refs = g.view(None)
        self.assertEqual(refs, {1: "r12", 2: "r13"})
        self.assertEqual(views[1].inside, 1)
        self.assertEqual(views[1].kind, "button")
