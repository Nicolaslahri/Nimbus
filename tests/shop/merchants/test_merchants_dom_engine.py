# SPDX-License-Identifier: MIT
"""DOM model, selector subset, visibility, routines (Python reference engine), and structural safety of the routine language."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from shop.merchants import all_adapters, engine  # noqa: E402
from shop.merchants.base import ADVANCE_DENY_RE, FINAL_PAY_RE, F, L  # noqa: E402
from shop.merchants.dom import SelectorError, parse_html, parse_selector, select_all, validate_selector, visible_text  # noqa: E402

PAGE = """<!doctype html><html><head><style>.sr{position:absolute;left:-9999px}.ghost{opacity:0}.z{font-size:0}#h{display:none}
.shrunk{width:0;height:0}</style></head><body>
<div id="a" class="card big"><h3>Milk <b>Pack</b></h3><span class="price">₹30</span><button class="add" disabled>ADD</button></div>
<div id="b" class="card"><h3>Bread</h3><span class="price">₹45</span><a href="/x" class="go" data-k="Alpha">Go</a><button type="submit" class="add">ADD</button></div>
<div class="sr">SR-TEXT</div><div class="ghost">GHOST</div><div class="z">ZERO</div><div id="h">HID</div><p hidden>HIDDEN-ATTR</p><p aria-hidden="true">ARIA</p>
<div style="visibility:hidden">VIS</div><div class="shrunk">SHRUNK</div><div style="clip:rect(0,0,0,0)">CLIP</div><div style="text-indent:-9999px">INDENT</div>
<div style="transform:scale(0)">SCALE</div><span style="max-height:0;overflow:hidden">MAXH</span>
<input type="hidden" name="t" value="secret"><!-- COMMENT --><script>var SCRIPT=1</script>
<ul><li class="i">one</li><li class="i">two</li><li class="i">three</li></ul>
<form action="/pay"><input type="submit" value="Pay now"></form></body></html>"""


class SelectorTests(unittest.TestCase):
    def setUp(self):
        self.doc = parse_html(PAGE)

    def ids(self, sel):
        return [n.attrs.get("id") or n.tag for n in select_all(self.doc.root, sel)]

    def test_basic_and_combinators(self):
        self.assertEqual(self.ids("#a"), ["a"])
        self.assertEqual(self.ids("div.card.big"), ["a"])
        self.assertEqual(self.ids("div.card > h3"), ["h3", "h3"])
        self.assertEqual(len(select_all(self.doc.root, "div.card h3, #b")), 3)
        self.assertEqual(len(select_all(self.doc.root, "li.i")), 3)

    def test_attributes(self):
        self.assertEqual(len(select_all(self.doc.root, "a[data-k=Alpha]")), 1)
        self.assertEqual(len(select_all(self.doc.root, "a[data-k='alpha' i]")), 1)
        self.assertEqual(len(select_all(self.doc.root, "a[href^=\"/\"]")), 1)
        self.assertEqual(len(select_all(self.doc.root, "a[href$=x]")), 1)
        self.assertEqual(len(select_all(self.doc.root, "div[class*=ard]")), 2)
        self.assertEqual(len(select_all(self.doc.root, "div[class~=big]")), 1)
        self.assertEqual(len(select_all(self.doc.root, "[id]")) >= 3, True)

    def test_pseudo(self):
        self.assertEqual(len(select_all(self.doc.root, "li:first-child")), 1)
        self.assertEqual(len(select_all(self.doc.root, "li:last-child")), 1)
        self.assertEqual(len(select_all(self.doc.root, "li:nth-child(2)")), 1)
        self.assertEqual(len(select_all(self.doc.root, "li:not(.nope)")), 3)
        self.assertEqual(len(select_all(self.doc.root, "button:not([disabled])")), 1)

    def test_unsupported_syntax_is_refused(self):
        for bad in ("div:has(a)", "a + b", "a ~ b", "p::before", "li:nth-child(2n)", "x:hover", "", "a,,b", "a[", ":not(a b)", "div\\:x"):
            with self.assertRaises(SelectorError, msg=bad):
                validate_selector(bad)

    def test_visibility_tricks(self):
        hidden = ["SR-TEXT", "GHOST", "ZERO", "HID", "HIDDEN-ATTR", "ARIA", "VIS", "SHRUNK", "CLIP", "INDENT", "SCALE", "MAXH", "COMMENT", "SCRIPT", "secret"]
        text = visible_text(self.doc, self.doc.root)
        for h in hidden:
            self.assertNotIn(h, text, h)
        for ok in ("Milk Pack", "₹30", "Bread", "ADD", "one two three"):
            self.assertIn(ok, text)

    def test_visible_text_spacing(self):
        d = parse_html("<div><span>a</span><span>b</span></div><div>c</div><p>d<br>e</p>")
        self.assertEqual(visible_text(d, d.root), "ab c d e")


class RoutineTests(unittest.TestCase):
    def page(self, html=PAGE, url="https://x.test/p"):
        return engine.Page(html, url)

    def test_clean_strips_controls_and_bidi_and_truncates(self):
        self.assertEqual(engine.clean("a\u200bb\u202ec\x00d  e"), "abcd e")
        self.assertEqual(len(engine.clean("x" * 1000)), engine.MAX_TEXT)
        self.assertEqual(len(engine.clean("x" * 1000, 50)), 50)
        self.assertEqual(engine.clean(None), "")

    def test_read_list_scalar_and_anchor(self):
        p = self.page()
        spec = {"op": "read", "anchors": [L("div.card")], "lists": {"c": {"item": L("div.card"), "fields": {
            "title": F(css="h3"), "price": F(css=".price", regex=r"₹\s*([0-9]+)"), "has_go": F(css="a.go", exists=True), "href": F(css="a.go", attr="href")}}},
            "scalars": {"first": F(css="h3")}}
        r = engine.run(p, spec)
        self.assertTrue(r["ok"])
        rows = r["lists"]["c"]
        self.assertEqual([x["title"] for x in rows], ["Milk Pack", "Bread"])
        self.assertEqual([x["price"] for x in rows], ["30", "45"])
        self.assertEqual([x["has_go"] for x in rows], [False, True])
        self.assertEqual(rows[1]["href"], "/x")
        self.assertEqual(r["scalars"]["first"], "Milk Pack")
        self.assertEqual(r["origin"], "https://x.test")

    def test_missing_anchor_reports_not_guesses(self):
        r = engine.run(self.page(), {"op": "read", "anchors": [L("div.card"), L("#nope")], "lists": {}, "scalars": {}})
        self.assertEqual((r["ok"], r["reason"], r["anchor"]), (False, "anchor_missing", 1))

    def test_absent_guard(self):
        r = engine.run(self.page(), {"op": "read", "anchors": [], "absent": [L("div.card")], "lists": {}, "scalars": {}})
        self.assertEqual(r["reason"], "unexpected_present")

    def test_results_are_bounded(self):
        html = "<ul>" + "".join(f"<li>item {i} {'x' * 900}</li>" for i in range(200)) + "</ul>"
        r = engine.run(self.page(html), {"op": "read", "anchors": [], "lists": {"l": {"item": L("li"), "fields": {"t": F(max=9999)}, "max": 5000}}, "scalars": {}})
        rows = r["lists"]["l"]
        self.assertEqual(len(rows), engine.MAX_LIST)
        self.assertTrue(all(len(x["t"]) <= engine.MAX_TEXT_CAP for x in rows))

    def test_hidden_text_is_never_returned(self):
        r = engine.run(self.page(), {"op": "read", "anchors": [], "lists": {}, "scalars": {"all": F(css="body", max=400)}})
        blob = json.dumps(r)
        for h in ("SR-TEXT", "GHOST", "ZERO", "HID", "ARIA", "SCRIPT", "COMMENT", "secret"):
            self.assertNotIn(h, blob)

    def test_click_requires_exactly_one_and_respects_disabled_and_deny(self):
        p = self.page()
        r = engine.run(p, {"op": "click", "target": {"loc": L("button.add")}})
        self.assertEqual((r["ok"], r["reason"]), (False, "ambiguous"))
        r = engine.run(p, {"op": "click", "target": {"loc": L("#a button")}})
        self.assertEqual(r["reason"], "disabled")
        r = engine.run(p, {"op": "click", "target": {"loc": L("form input")}, "deny_label": FINAL_PAY_RE})
        self.assertEqual(r["reason"], "pay_control_denied")
        self.assertEqual(p.clicks, [])
        r = engine.run(p, {"op": "click", "target": {"loc": L("a.go")}, "deny_label": FINAL_PAY_RE})
        self.assertTrue(r["ok"])
        self.assertEqual(len(p.clicks), 1)

    def test_click_denial_covers_every_name_and_the_form_action(self):
        from shop.merchants.base import ACTION_DENY_RE
        html = ('<button id="a" aria-label="Pay now">Continue</button><button id="b" title="Place your order">Next</button><input id="c" type="submit" value="Buy Now">'
                '<form action="/checkout/place-order" method="post"><button id="d">Continue</button></form><form action="/cart/add"><button id="e">ADD</button></form>'
                '<form action="https://x.test/pay/"><button id="f">Go</button></form>')
        p = self.page(html)
        for ident in "abcdf":
            r = engine.run(p, {"op": "click", "target": {"loc": L("#" + ident)}, "deny_label": FINAL_PAY_RE, "deny_action": ACTION_DENY_RE})
            self.assertEqual(r["reason"], "pay_control_denied", ident)
        r = engine.run(p, {"op": "click", "target": {"loc": L("#e")}, "deny_label": FINAL_PAY_RE, "deny_action": ACTION_DENY_RE})
        self.assertTrue(r["ok"])
        self.assertEqual(len(p.clicks), 1)

    def test_stale_ref_and_sub(self):
        p = self.page()
        r = engine.run(p, {"op": "click", "target": {"ref": "r99"}})
        self.assertEqual(r["reason"], "stale_ref")
        rows = engine.run(p, {"op": "read", "anchors": [], "lists": {"c": {"item": L("div.card"), "fields": {}}}, "scalars": {}})["lists"]["c"]
        r = engine.run(p, {"op": "click", "target": {"ref": rows[1]["ref"], "sub": L("button")}})
        self.assertTrue(r["ok"])

    def test_find_control_and_press_fingerprint(self):
        p = self.page()
        tiers = [L("input[type=submit]", text=r"^pay", innermost=True)]
        f = engine.run(p, {"op": "find_control", "tiers": tiers, "deny": None})
        self.assertEqual(f["status"], "found")
        self.assertTrue(f["form_action"].endswith("/pay"))
        bad = engine.run(p, {"op": "press", "ref": f["ref"], "fingerprint": "00000000", "tiers": tiers})
        self.assertEqual(bad["reason"], "fingerprint_changed")
        self.assertEqual(p.clicks, [])
        ok = engine.run(p, {"op": "press", "ref": f["ref"], "fingerprint": f["fingerprint"], "tiers": tiers})
        self.assertTrue(ok["ok"])
        self.assertEqual(len(p.clicks), 1)

    def test_press_refuses_when_control_changed_or_vanished(self):
        p = self.page()
        tiers = [L("input[type=submit]", text=r"^pay", innermost=True)]
        f = engine.run(p, {"op": "find_control", "tiers": tiers})
        form = select_all(p.doc.root, "form")[0]
        form.attrs["action"] = "https://evil.test/steal"
        r = engine.run(p, {"op": "press", "ref": f["ref"], "fingerprint": f["fingerprint"], "tiers": tiers})
        self.assertEqual(r["reason"], "fingerprint_changed")
        select_all(p.doc.root, "input[type=submit]")[0].attrs["value"] = "Donate"
        r = engine.run(p, {"op": "press", "ref": f["ref"], "fingerprint": f["fingerprint"], "tiers": tiers})
        self.assertEqual(r["reason"], "control_none")
        self.assertEqual(p.clicks, [])

    def test_find_control_ambiguous_and_none(self):
        p = self.page()
        self.assertEqual(engine.run(p, {"op": "find_control", "tiers": [L("button.add")]})["status"], "ambiguous")
        self.assertEqual(engine.run(p, {"op": "find_control", "tiers": [L("button.nothing")]})["status"], "none")
        self.assertEqual(engine.run(p, {"op": "find_control", "tiers": [L("button.add", text="^ADD$")], "deny": "ADD"})["status"], "none")

    def test_no_write_ops_exist(self):
        p = self.page()
        for op in ("type", "fill", "set_value", "eval", "navigate", "submit"):
            self.assertEqual(engine.run(p, {"op": op, "target": {"loc": L("input")}, "text": "x"})["reason"], "unknown_op")
        js = open(os.path.join(os.path.dirname(engine.__file__), "routines.js"), encoding="utf-8").read()
        import re
        # the only code that may write into a field is selectOp (an option of a plain drop-down) and typeSearch (search boxes
        # only); nothing else in the file does
        a, b = js.index("  const fold = "), js.index("  function run(spec, doc)")
        self.assertLess(js.index("  function selectOp("), js.index("  function typeSearch("))
        outside = js[:a] + js[b:]
        for bad in (r"\.value\s*=", r"dispatchEvent", r"execCommand", r"innerHTML", r"eval\(", r"new Function", r"XMLHttpRequest", r"fetch\(", r"postMessage"):
            self.assertIsNone(re.search(bad, outside), bad)
        for bad in (r"execCommand", r"innerHTML", r"eval\(", r"new Function", r"XMLHttpRequest", r"fetch\(", r"postMessage"):
            self.assertIsNone(re.search(bad, js), bad)


    CARDS = ('<div class="grid">'
             '<div class="c"><img src="https://cdn.shop.example/amul.jpg" alt="x"><a href="/p/1">Amul Taaza Toned Milk 500 ml</a><div>\u20b929</div><button>ADD</button></div>'
             '<div class="c"><img src="/rel/dairy.jpg"><a href="/p/2">Mother Dairy Milk 1 L</a><div>\u20b956</div><button>ADD</button></div>'
             '<div class="c"><a href="/p/3">Nandini Milk 1 L</a><div>\u20b952</div><button>ADD</button></div>'
             '<div role="button" id="9"><img src="data:image/gif;base64,R0lGOD" data-src="https://cdn.shop.example/lazy.jpg"><div>Lazy Curd 400 g</div><div>ADD</div></div>'
             '<div class="c"><img src="http://insecure.example/x.jpg"><a href="/p/4">Insecure Photo Milk</a><button>ADD</button></div>'
             '<div class="c"><img src="https://cdn.shop.example/hidden.jpg" style="display:none"><a href="/p/5">Hidden Photo Milk</a><button>ADD</button></div>'
             '</div>')

    def test_elements_op_returns_the_product_photo_of_the_card(self):
        """r50: the generic shopper reads a product's own image from the same control/card; https only; none when the card has none."""
        from shop.merchants.base import ADVANCE_RE
        r = engine.run(self.page(self.CARDS), {"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE})
        by = {e["label"]: e.get("image") for e in r["elements"] if e["kind"] in ("link", "button")}
        self.assertEqual(by["Amul Taaza Toned Milk 500 ml"], "https://cdn.shop.example/amul.jpg")
        self.assertEqual(by["Mother Dairy Milk 1 L"], "https://x.test/rel/dairy.jpg")      # a relative path on the page's own host
        self.assertEqual(by["Nandini Milk 1 L"], "")                                      # no photo: never a neighbour's
        self.assertEqual(by["Insecure Photo Milk"], "")                                   # http is refused
        self.assertEqual(by["Hidden Photo Milk"], "")                                     # a hidden image is not shown
        lazy = next(e for e in r["elements"] if "Lazy Curd" in e["label"])
        self.assertEqual(lazy["image"], "https://cdn.shop.example/lazy.jpg")              # data: placeholder skipped, data-src used
        self.assertTrue(all("image" not in e for e in r["elements"] if e["kind"] not in ("link", "button")))

    def test_elements_op_masks_sensitive_and_classifies(self):
        html = ('<input type="search" name="q" placeholder="Search milk"><input name="cardnumber" autocomplete="cc-number" placeholder="1234 5678">'
                '<input type="password" aria-label="Your password"><input name="otp"><button>Pay ₹30</button><button>Proceed</button><a href="https://evil.test/x">Offer</a>'
                '<input type="hidden" name="z" value="s"><button style="display:none">Hidden</button>')
        from shop.merchants.base import ADVANCE_RE
        r = engine.run(self.page(html), {"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE})
        els = r["elements"]
        self.assertEqual([e["label"] for e in els], ["Search milk", "[sensitive field]", "[sensitive field]", "[sensitive field]", "Pay ₹30", "Proceed", "Offer"])
        self.assertTrue(els[0]["search_box"])
        self.assertFalse(any(e["search_box"] for e in els[1:4]))
        self.assertEqual([e["class"] for e in els[4:6]], ["pay", "advance"])
        self.assertEqual(els[6]["href_origin"], "https://evil.test")


class AdapterRuleLintTests(unittest.TestCase):
    def test_every_selector_and_regex_is_in_the_shared_subset(self):
        # The only rule set left is the site-independent text rules of the generic shopper; they must stay in the subset both engines share.
        from shop.generic import GenericShopper
        from shop.merchants.base import _walk_regexes, _walk_selectors
        import re
        g = GenericShopper("https://shop.example.com")
        sels = list(_walk_selectors(g.rules))
        self.assertTrue(sels)
        for s in sels:
            parse_selector(s)
        for rx in _walk_regexes(g.rules):
            re.compile(rx)
            self.assertNotIn("(?<", rx)
            self.assertNotIn("(?P", rx)

    def test_named_shops_carry_no_rules_at_all(self):
        for a in all_adapters():
            self.assertEqual(a.rules, {}, a.id)
            self.assertFalse(hasattr(a, "verified"), a.id)

    def test_site_hints_are_exact_https_origins(self):
        for a in all_adapters():
            for o in a.origins + a.payment_iframe_origins:
                self.assertRegex(o, r"^https://[a-z0-9.\-]+(:[0-9]+)?$")
            self.assertTrue(a.search_url_tpl.startswith("https://") and "{q}" in a.search_url_tpl, a.id)


if __name__ == "__main__":
    unittest.main()
