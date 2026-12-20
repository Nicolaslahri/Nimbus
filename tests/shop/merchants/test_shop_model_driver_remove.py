"""r65: the model-driven driver takes extra lines out of a cart through the page's own remove / minus controls, one line at a
time, never a pay control, and fails plainly when there is nothing to press."""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))
from fake_shops import ADDRESS, FakeBrowser, QuickShop  # noqa: E402
from shop.agent import ModelDriver  # noqa: E402
from shop.flow import DriverError  # noqa: E402
from shop.generic import GenericShopper  # noqa: E402


class CartShop(QuickShop):
    """A cart page with a row per line: a minus control per row, and a Remove control per row when `remove_btn`."""
    remove_btn = True

    def __init__(self):
        super().__init__()
        self.cart = {4021: 1, 5001: 3}
        self.view = "cart"

    def html(self):
        rows = []
        for pid, q in self.cart.items():
            _, name, unit, price = next(p for p in self.MILK + self.BREAD if p[0] == pid)
            rm = '<div role="button">Remove</div>' if self.remove_btn else ""
            rows.append(f'<div id="{pid}"><div>{name}</div><div>{unit}</div><div>{q}</div><div role="button">-</div>{rm}</div>')
        return (f'<html><body><div>My Cart</div>{"".join(rows)}<div>Delivering to</div><div>{ADDRESS}</div>'
                '<div role="button">Proceed To Pay</div></body></html>')

    def click(self, text, card_id):
        t = text.strip()
        if card_id and t == "-":
            self.cart[card_id] -= 1
            if not self.cart[card_id]:
                del self.cart[card_id]
        elif card_id and t == "Remove":
            del self.cart[card_id]
        elif t == "Proceed To Pay":
            self.paid = True


class Model:
    """Picks the control on the row of the wanted product, by the order of the rows (the real model reads the page)."""
    def __init__(self, shop, pid, rogue_pay=False):
        self.shop, self.pid, self.rogue_pay, self.calls = shop, pid, rogue_pay, 0
        self.whole = bool(getattr(shop, "remove_btn", False))

    def __call__(self, system, note):
        assert note["task"] in ("choose_control", "pilot_step"), note["task"]
        self.calls += 1
        ctl = note["controls"]
        if note["task"] == "pilot_step":          # several lines share "Remove"/"-": the step loop reads the page, one press per step
            want = int(re.search(r"take (\d+) unit", note["goal"]).group(1))
            if sum("click" in r and "ok" in r for r in note["recent"]) >= (1 if self.whole else want):
                return {"do": "done"}
        ctl = note["controls"]
        if self.rogue_pay:     # names a pay control (the loop is never shown one, so it can only guess a number) or a number that is not there
            return {"n": next(c["n"] for c in ctl if "Pay" in c["label"])} if any("Pay" in c["label"] for c in ctl) else {"do": "click", "n": 999} if note["task"] == "pilot_step" else {"n": 999}
        row = list(self.shop.cart).index(self.pid)
        wanted = [c for c in ctl if c["label"] in ("-", "Remove")]
        per = len(wanted) // len(self.shop.cart)
        mine = wanted[row * per:(row + 1) * per]
        pick = next((c for c in mine if c["label"] == "Remove"), mine[0])["n"]
        return {"do": "click", "n": pick} if note["task"] == "pilot_step" else {"n": pick}


def build(shop, pid, **kw):
    br = FakeBrowser(shop)
    t = [0.0]

    def sleep(s):
        t[0] += s
    drv = ModelDriver(GenericShopper(shop.origin), br, Model(shop, pid, **kw), sleep=sleep, clock=lambda: t[0], settle_s=0.0)
    return drv, br


class RemoveFromCart(unittest.TestCase):
    def test_whole_line_goes_with_one_remove_click(self):
        shop = CartShop()
        shop.remove_btn = True
        drv, br = build(shop, 5001)
        drv.remove_from_cart("Britannia White Bread", 3, True)
        self.assertNotIn(5001, shop.cart)
        self.assertEqual(shop.cart, {4021: 1})
        self.assertFalse(shop.paid)

    def test_surplus_units_use_the_minus_control_once_per_unit(self):
        shop = CartShop()
        shop.remove_btn = False
        drv, br = build(shop, 5001)
        drv.remove_from_cart("Britannia White Bread", 2, False)
        self.assertEqual(shop.cart, {4021: 1, 5001: 1})
        self.assertEqual(br.clicks.count("-"), 2)

    def test_a_pay_control_named_by_the_model_is_never_clicked(self):
        shop = CartShop()
        drv, br = build(shop, 5001, rogue_pay=True)
        with self.assertRaises(DriverError):
            drv.remove_from_cart("Britannia White Bread", 3, True)
        self.assertFalse(shop.paid)
        self.assertEqual([c for c in br.clicks if re.search(r"pay", c, re.I)], [])

    def test_a_page_with_no_remove_or_minus_control_fails_plainly(self):
        shop = CartShop()
        shop.html = lambda: '<html><body><div>My Cart</div><div>Bread</div><div role="button">Proceed To Pay</div></body></html>'
        drv, br = build(shop, 5001)
        with self.assertRaises(DriverError) as cm:
            drv.remove_from_cart("Britannia White Bread", 1, True)
        self.assertEqual(cm.exception.reason, "no_remove_control")


if __name__ == "__main__":
    unittest.main()
