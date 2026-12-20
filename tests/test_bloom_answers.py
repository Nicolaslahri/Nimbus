"""The Answers and Panels bloom states (r31-design-1) through the real stage in the Windows QML host with a mock bridge:
a daemon event comes in, the right beat is shown, the panel body draws its data, and a panel's own buttons answer."""
import json
import time

from tests import win_bloom_harness as W


class Answers(W.Host):
    def beat(self, ev, data, wait=420):
        self.bridge.feed(ev, data)
        W.spin(wait)
        return json.loads(self.js("JSON.stringify(root.bloomStageForTests().beat)")[0])

    def panel_height(self):
        return float(self.js("root.bloomStageForTests().pillItem.panelItem.implicitHeight")[0])

    def test_panels_draw_their_data(self):
        cases = [
            ("a-comparison", dict(type="table", title="Compare", columns=["Price", "Battery"], verdict="The Air wins.", csv="a",
                                   rows=[dict(name="ThinkPad", cells=["$1,649", "14 h"], winner=False), dict(name="MacBook Air", cells=["$1,299", "18 h"], winner=True)],
                                   losers=[1], loser_names=["ThinkPad"])),
            ("colours", dict(type="palette", title="Palette", source="screen", colors=[dict(hex="#0b1020"), dict(hex="#83e4fa"), dict(hex="#ffe1a3")])),
            ("sticky-notes", dict(type="sticky", palette=dict(yellow="#ffd27a"), notes=[dict(id="a", title="Shoot list", color="yellow", text="", items=[dict(t="Tidepool", done=True)])])),
            ("camera-check", dict(type="camcheck", headline="You look good for the call", ok=True, tips=[], previewing=False, preview="", rows=[dict(id="l", label="Light", value="Even", ok=True)])),
            ("a-new-widget", dict(type="widget", mode="preview", id="w", items=[dict(id="w", title="Pomodoro", accent="#83e4fa", blocks=[dict(type="pomodoro", label="Focus", round=2, cycles=4, remaining=1104, total=1500, running=False)], error="")])),
            ("marking-up-a-screenshot", dict(type="shot", path="/tmp/none.png", annotate=True)),
        ]
        for want, card in cases:
            b = self.beat("card", card)
            self.assertEqual(b["id"], want)
            self.assertGreater(self.panel_height(), 40, want)
            self.assertTrue(self.js("root.bloomStageForTests().pillItem.shown")[0], want)

    def test_the_screenshot_pad_answers_undo_and_cancel(self):
        self.beat("card", dict(type="shot", path="/tmp/none.png", annotate=True))
        self.js("root.bloomStageForTests().pillItem.panelAct('undo')")        # nothing drawn yet: nothing happens, nothing breaks
        self.assertTrue(self.js("root.card !== null")[0])
        self.js("root.bloomStageForTests().runAct({ k: 'panel', d: { op: 'cancel' } })")      # Cancel: the card is dismissed, nothing is saved
        W.spin(150)
        self.assertTrue(self.js("root.card === null")[0])
        self.assertEqual([m for m in self.bridge.sent if m.get("what") == "shot_annotate"], [])

    def test_a_gesture_flash_is_a_beat(self):
        b = self.beat("gesture", dict(state="flash", caption="Thumbs up: confirmed", tone="ok"), 200)
        self.assertEqual((b["id"], b["text"], b["scene"]), ("a-gesture", "Thumbs up: confirmed", "complete"))
        b = self.beat("gesture", dict(state="flash", caption="Fist: stopped", tone="danger"), 200)
        self.assertEqual(b["scene"], "fault")

    def test_an_order_waits_for_pay_and_pay_goes_through_shop_confirm(self):
        card = dict(id="c1", task="t", merchant="Blue Tokai", origin="https://bluetokai.com", total=1180, currency="INR", cart_hash="h",
                    lines=[dict(name="Arabica beans", qty=2, unit_price=490, line_total=980)], fees=[dict(label="Delivery", amount=200)], discounts=[],
                    address_display="Home", payment_hint="Visa ending 6411", slot_or_eta="Thursday", needs_extra_confirm=False, reasons=[], findings=[],
                    expires_at=time.time() + 100, first_time_merchant=False)
        b = self.beat("confirm_card", card)
        self.assertEqual((b["id"], b["panel"], b["label"]), ("an-order-to-confirm", "order", "Order from Blue Tokai?"))
        self.assertEqual([a["t"] for a in b["acts"]], ["Review cart", "Cancel", "Pay ₹1,180"])
        self.assertGreater(self.panel_height(), 100)
        W.spin(800)                                                              # the card's arm delay
        n = len(self.bridge.sent)
        self.js("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Pay ₹1,180'))")
        W.spin(200)
        sent = [m for m in self.bridge.sent[n:] if m.get("cmd") == "shop.confirm"]
        self.assertEqual(len(sent), 1)
        self.assertEqual((sent[0]["id"], sent[0]["ok"], sent[0]["action"], sent[0]["cart_hash"]), ("c1", True, "pay", "h"))

    def test_pay_is_refused_while_the_card_is_arming(self):
        card = dict(id="c2", task="t", merchant="Shop", origin="https://s.example", total=100, currency="INR", cart_hash="h", lines=[], fees=[], discounts=[],
                    address_display="", payment_hint="UPI", slot_or_eta="", needs_extra_confirm=False, reasons=[], findings=[], expires_at=time.time() + 100)
        self.beat("confirm_card", card, 60)
        n = len(self.bridge.sent)
        self.js("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Pay ₹100'))")
        W.spin(100)
        self.assertEqual([m for m in self.bridge.sent[n:] if m.get("cmd") == "shop.confirm"], [])

    def test_cancel_denies_the_order(self):
        card = dict(id="c3", task="t", merchant="Shop", origin="https://s.example", total=100, currency="INR", cart_hash="h", lines=[], fees=[], discounts=[],
                    address_display="", payment_hint="UPI", slot_or_eta="", needs_extra_confirm=False, reasons=[], findings=[], expires_at=time.time() + 100)
        self.beat("confirm_card", card)
        n = len(self.bridge.sent)
        self.js("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Cancel'))")
        W.spin(200)
        sent = [m for m in self.bridge.sent[n:] if m.get("cmd") == "shop.confirm"]
        self.assertEqual([(m["ok"], m["action"]) for m in sent], [(False, "deny")])

    def test_close_the_losers_asks_first(self):
        tbl = dict(type="table", title="Compare", columns=["Price"], verdict="v", csv="a", losers=[7], loser_names=["Old"],
                   rows=[dict(name="New", cells=["$1"], winner=True), dict(name="Old", cells=["$2"], winner=False)])
        self.beat("card", tbl)
        n = len(self.bridge.sent)
        self.js("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Close the losers'))")
        W.spin(250)
        self.assertEqual([m for m in self.bridge.sent[n:] if m.get("what") == "tabs_close_losers"], [])      # nothing closed yet
        b = json.loads(self.js("JSON.stringify(root.bloomStageForTests().beat)")[0])
        self.assertEqual(b["id"], "comparison-close")
        self.js("root.bloomStageForTests().runAct(root.bloomStageForTests().actByName('Yes, close 1'))")
        W.spin(200)
        sent = [m for m in self.bridge.sent[n:] if m.get("what") == "tabs_close_losers"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["arg"], {"ids": [7], "confirmed": True})


if __name__ == "__main__":
    import unittest
    unittest.main()
