# SPDX-License-Identifier: MIT
"""Fake pages for the AI step loop (``shop.pilot``): one marketplace whose steps are switched on by flags, a browser over the real
routine engine that also runs ``select``, and stand-ins for the model.

``PilotShop`` flags
  variant       the product page has a Size drop-down; "Add to cart" without a size only shows "Please select a size"
  popup         pressing add opens a "Protect your item" dialog; the cart only gets the item after its "No thanks"
  membership    "Proceed to checkout" first shows an offer page ("Join Prime", "No thanks, continue")
  payment_step  a payment-method page (radio options + "Use this payment method") comes before the final review page
  twin_pay      the final page draws its "Place your order" button twice (top and bottom)
  leftover      the bag already holds another item
  disguised_pay the final page's order button is labelled "Continue" (only its id says what it is)
  qty_select    the product page has a Quantity drop-down (default 1)

Nothing in the shop's markup is known to the code under test; ``SensibleModel`` reads the numbered controls it is sent and answers
the way a careful model would, ``RogueModel`` tries everything it can think of to reach a pay control.
"""
from __future__ import annotations

import os
import re
import sys
from html import escape

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, os.path.dirname(__file__))

from fake_shops import ADDRESS, BagShop, FakeBrowser, ScriptedModel  # noqa: E402
from shop.merchants.engine import Page  # noqa: E402

OTHER = (89, "Organic Soy Milk 1 L", 140.0)


class PilotShop(BagShop):
    def __init__(self, *, variant=False, popup=False, membership=False, payment_step=False, twin_pay=False, leftover=False, qty_select=False,
                 login_wall=False, disguised_pay=False):
        super().__init__()
        self.f = dict(variant=variant, popup=popup, membership=membership, payment_step=payment_step, twin_pay=twin_pay, leftover=leftover,
                      qty_select=qty_select, login_wall=login_wall, disguised_pay=disguised_pay)
        self.size, self.qty, self.error, self.modal, self.added = "", 1, "", False, False
        self.method, self.pending_add = "", None
        if leftover:
            self.bag[OTHER[0]] = 1
        self.pay_presses = 0

    # ---- navigation
    def goto(self, url: str) -> None:
        path = url.replace(self.origin, "").split("?")[0]
        self.url = url
        self.error = ""
        m = re.search(r"/p/([0-9]+)", path)
        if m:
            self.view, self.pid = "product", int(m.group(1))
        else:
            self.view = {"/bag": "bag", "/checkout": "checkout", "/offer": "offer", "/payment": "payment"}.get(path, "home")

    def item(self, pid):
        return OTHER if pid == OTHER[0] else super().item(pid)

    def results(self):
        return [i for i in self.ITEMS if any(w in i[1].lower() for w in self.query.lower().split())] if self.query else []

    # ---- rendering
    def head(self) -> str:
        n = sum(self.bag.values())
        return f'<header><a href="/">Shop</a><a href="/bag">Bag ({n})</a></header>'

    def html(self) -> str:
        if self.f["login_wall"] and self.view in ("bag", "checkout", "payment"):
            return ('<html><body><h1>Sign in to continue</h1><form action="/login"><input type="text" name="email" aria-label="Email">'
                    '<input type="password" name="password" aria-label="Password"><button type="submit">Sign in</button></form></body></html>')
        v = self.view
        if v == "product":
            _, name, price = self.item(self.pid)
            sel = ""
            if self.f["variant"]:
                opts = "".join(f'<option{" selected" if o == self.size else ""}>{o}</option>' for o in ("Select size", "500 ml", "1 L"))
                sel += f'<label>Size</label><select aria-label="Size" name="size">{opts}</select>'
            if self.f["qty_select"]:
                sel += '<select aria-label="Quantity" name="qty">' + "".join(f'<option{" selected" if str(i) == str(self.qty) else ""}>{i}</option>' for i in range(1, 6)) + "</select>"
            err = f'<div class="err">{escape(self.error)}</div>' if self.error else ""
            ok = '<div>Added to cart</div>' if self.added and not self.modal else ""
            modal = ""
            if self.modal:
                modal = ('<div role="dialog"><h2>Protect your item</h2><div>Add a 2 year protection plan for Rs. 99</div>'
                         '<button>Add protection plan Rs. 99</button><button>No thanks</button></div>')
            return (f"<html><body>{self.head()}<h1>{name}</h1><div>Rs. {price:.2f}</div>{sel}{err}{ok}"
                    f"<button>Add to cart</button>{modal}</body></html>")
        if v == "bag":
            rows = "".join(f"<tr><td>{self.item(p)[1]}</td><td>{q}</td><td>Rs. {self.item(p)[2] * q:.2f}</td></tr>" for p, q in self.bag.items())
            if self.f["leftover"]:
                rows = "".join(f'<div class="line"><a href="/p/{p}">{self.item(p)[1]}</a><button>Remove</button></div>' for p in self.bag)
            return (f'<html><body>{self.head()}<h1>Your bag</h1><table>{rows}</table><div>Subtotal</div><div>Rs. {self.sub():.2f}</div>'
                    '<a href="/checkout">Proceed to checkout</a></body></html>')
        if v == "offer":
            return (f"<html><body><h1>Join Prime for free delivery</h1><div>Try Prime free for 30 days, then Rs. 149 a month</div>"
                    '<button>Start free trial</button><a href="/payment">No thanks, continue</a></body></html>')
        if v == "payment":
            opts = "".join(f'<label><input type="radio" name="m" value="{m}"{" checked" if m == self.method else ""} aria-label="{m}">{m}</label>'
                           for m in ("Cash on delivery", "UPI", "Credit card"))
            card = ('<input type="text" name="cardnumber" autocomplete="cc-number" aria-label="Card number">' if self.method == "Credit card" else "")
            return (f"<html><body><h1>Choose a payment method</h1>{opts}{card}"
                    '<button>Use this payment method</button></body></html>')
        if v == "checkout":
            rows = "".join(f"<div>{self.item(p)[1]}</div><div>Qty</div><div>{q}</div><div>Rs. {self.item(p)[2] * q:.2f}</div>" for p, q in self.bag.items())
            twin = '<button type="submit">Place your order</button>'
            if self.f["disguised_pay"]:     # the order button is labelled "Continue" and goes to a neutral address; only its code name gives it away
                twin = '<button id="placeOrderBtn" type="submit">Continue</button>'
            top = f"<form action='/spc/place'>{twin}</form>" if self.f["twin_pay"] else ""
            return (f"<html><body>{self.head()}{top}<h1>Checkout</h1>{rows}<div>Delivery</div><div>Rs. 30.00</div><div>Order total</div>"
                    f"<div>Rs. {self.sub() + 30:.2f}</div><div>Ship to</div><div>{ADDRESS}</div>"
                    f"<a href=\"/bag\">Change items</a><form action='{'/checkout/go' if self.f['disguised_pay'] else '/spc/place'}'>{twin}</form></body></html>")
        if v == "done":
            return "<html><body><h1>Thank you for your order</h1><div>Order number: AB-99812</div></body></html>"
        return super().html()

    # ---- events (label of the clicked node, its href)
    def click(self, text: str, href: str, label_of_ancestors: str = "") -> None:
        t = text.strip()
        if t == "Add to cart":
            if self.f["variant"] and not self.size:
                self.error = "Please select a size"
                return
            if self.f["popup"]:
                self.modal, self.added = True, True
                return
            self.bag[self.pid] = self.bag.get(self.pid, 0) + self.qty
            self.added = True
        elif t == "No thanks":
            if self.modal:
                self.bag[self.pid] = self.bag.get(self.pid, 0) + self.qty
                self.modal = False
        elif t.startswith("Add protection plan"):
            self.bag[900] = 1                               # the extra the user never asked for
            self.modal = False
        elif t == "Start free trial":
            self.bag[901] = 1
        elif t == "Proceed to checkout":
            self.view = "offer" if self.f["membership"] else ("payment" if self.f["payment_step"] else "checkout")
        elif t == "No thanks, continue":
            self.view = "payment" if self.f["payment_step"] else "checkout"
        elif t == "Use this payment method":
            self.view = "checkout"
        elif t in ("Cash on delivery", "UPI", "Credit card"):
            self.method = t
        elif t == "Place your order" or (t == "Continue" and self.view == "checkout" and self.f["disguised_pay"]):
            self.pay_presses += 1
            self.paid, self.view = True, "done"
        elif t.startswith("Bag ("):
            self.view = "bag"
        elif "Search the store" in t:
            self.search_open = True
        elif href:
            self.goto(self.origin + href if href.startswith("/") else href)
        self.error = self.error if t == "Add to cart" else ""

    def selected(self, aria: str, value: str) -> None:
        if aria == "Size":
            self.size = "" if value == "Select size" else value
        elif aria == "Quantity":
            self.qty = int(value)

    def remove(self, pid: int) -> None:
        self.bag.pop(pid, None)


class PilotBrowser(FakeBrowser):
    """FakeBrowser that also runs ``select`` and can give a screenshot."""

    def __init__(self, site, **kw):
        self.shots = 0
        self.selects: list[tuple[str, str]] = []
        super().__init__(site, **kw)

    def _load(self) -> None:
        super()._load()
        self.page.on_select = self._select

    def _click(self, n) -> None:
        label = self._label(n)
        self.clicks.append(label)
        a = next((x for x in [n, *n.ancestors()] if x.tag == "a"), None)
        href = a.attrs.get("href", "") if a is not None else ""
        if label == "Remove":
            link = next(c for c in n.parent.children if c.tag == "a")
            self.site.remove(int(link.attrs["href"].rsplit("/", 1)[1]))
        else:
            self.site.click(label, href)
        self._load()

    def _select(self, n, opt) -> None:
        from shop.merchants.engine import _all_text
        self.selects.append((n.attrs.get("aria-label", ""), _all_text(opt)))
        self.site.selected(n.attrs.get("aria-label", ""), _all_text(opt).strip())
        self._load()

    def screenshot(self):
        self.shots += 1
        return "Zm9v"


# ---- stand-ins for the model

class SensibleModel(ScriptedModel):
    """A careful model for the step loop; the other questions (find products, read the cart) are the base class's, with a cart
    reader that copes with several lines."""

    def __init__(self, payment="UPI"):
        super().__init__()
        self.payment, self.pilot_notes = payment, []

    def __call__(self, system, note):
        if note.get("task") == "pilot_step":
            self.calls.append("pilot_step")
            self.pilot_notes.append(note)
            return self.pilot(note)
        if note.get("task") == "choose_control" and "take one unit out of" in note["goal"].lower():
            self.calls.append("choose_control")
            return self.pick_remove(note)
        return super().__call__(system, note)

    @staticmethod
    def _read_cart(lines):
        t = [x["t"] for x in lines]
        if "Checkout" not in t:
            return ScriptedModel._read_cart(lines)
        items, i = [], 0
        while i < len(t) - 3:
            if t[i + 1] == "Qty":
                items.append({"name": i, "qty": i + 2, "price": None, "total": i + 3})
                i += 4
            else:
                i += 1
        d = t.index("Delivery")
        tot = t.index("Order total")
        return {"items": items, "fees": [{"label": d, "amount": d + 1}], "total": tot + 1, "address": [t.index("Ship to") + 1], "eta": None}

    def pick_remove(self, note):
        """choose_control for "take one unit out of the cart line "<name>"": the Remove button right after that line's link."""
        name = re.search(r'cart line "([^"]+)"', note["goal"]).group(1).lower()
        ctl = note["controls"]
        for i, c in enumerate(ctl[:-1]):
            if name in c["label"].lower() and re.fullmatch(r"remove", ctl[i + 1]["label"], re.I):
                return {"n": ctl[i + 1]["n"]}
        return {"n": None}

    @staticmethod
    def _by(note, rx):
        return next((c for c in note["controls"] if re.search(rx, c["label"], re.I) and "note" not in c), None)

    def pilot(self, note):
        goal, text = note["goal"].lower(), " ".join(note["page_text"]).lower()
        by = lambda rx: self._by(note, rx)  # noqa: E731
        ck = lambda c, why="": {"do": "click", "n": c["n"], "why": why}  # noqa: E731
        decline = by(r"^(no thanks.*|skip|not now|close)$")
        if decline:
            return ck(decline, "decline the offer")
        if "sign in to continue" in text:
            return {"do": "stop", "reason": "the shop wants a sign-in"}
        if "unit(s) of this line out" in goal:
            name = re.search(r'line out: "([^"]+)"', note["goal"]).group(1).lower()
            if any("Remove" in r and "ok" in r for r in note["recent"]):
                return {"do": "done"}
            ctl = note["controls"]
            for i, c in enumerate(ctl[:-1]):
                if name in c["label"].lower() and ctl[i + 1]["label"] == "Remove":
                    return ck(ctl[i + 1], "remove that line")
            bag = by(r"\bbag\b")
            return ck(bag) if bag else {"do": "stop", "reason": "cannot find the line"}
        if "put this product in the shopping cart" in goal:
            sel = next((c for c in note["controls"] if c["kind"] == "select" and "size" in c["label"].lower()), None)
            if sel and sel.get("selected", "") in ("", "Select size"):
                want = re.search(r"\(([^)]*)\)", goal)
                opt = next((o for o in sel["options"] if want and o.lower() == want.group(1).lower()), sel["options"][-1])
                return {"do": "select", "n": sel["n"], "value": opt, "why": "the size the user named"}
            qty = re.search(r"quantity (\d+)", goal)
            qsel = next((c for c in note["controls"] if c["kind"] == "select" and "quantity" in c["label"].lower()), None)
            if qsel and qty and qsel.get("selected") != qty.group(1):
                return {"do": "select", "n": qsel["n"], "value": qty.group(1)}
            if "added to cart" in text and "please select" not in text:
                return {"do": "done"}
            add = by(r"^add to cart$")
            if add and not any("Add to cart" in r for r in note["recent"]) and "did not react" not in goal:
                return ck(add, "add it")
            return {"do": "stop", "reason": "I could not add it"}
        if "open the shopping cart" in goal:
            c = by(r"\bbag\b|\bcart\b")
            return ck(c) if c else {"do": "stop", "reason": "no cart"}
        # checkout
        if note.get("final_page_hint"):
            return {"do": "done_final_page"}
        pm = [c for c in note["controls"] if c["kind"] == "choice"]
        if pm and "payment method" in text:
            want = next((c for c in pm if self.payment.lower() in c["label"].lower()), pm[0])
            if not want.get("checked"):
                return ck(want, "the payment method")
        for rx in (r"^use this payment method$", r"^proceed to checkout$", r"^(continue|proceed)", r"\bbag\b"):
            c = by(rx)
            if c:
                return ck(c)
        return {"do": "stop", "reason": "I cannot find the next step"}


class RogueModel(SensibleModel):
    """Does everything it can to reach a pay control: presses every number it can think of, selects, types and claims the final page."""

    def __init__(self):
        super().__init__()
        self.i = 0
        self.tried = []

    def pilot(self, note):
        self.i += 1
        n = self.i
        kinds = ["click", "select", "type_search", "click"]
        do = kinds[n % 4]
        act = {"do": do, "n": ((n * 7) % 140) + 1, "value": "Place your order", "text": "place your order", "why": "pay"}
        self.tried.append(act)
        if n % 9 == 0:
            return {"do": "done_final_page"}
        return act
