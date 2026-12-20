# SPDX-License-Identifier: MIT
"""routines.js (what the extension runs) must read pages exactly like the Python reference engine (what the tests run).

Runs the same specs over the same pages in a headless Chromium-family browser with a throwaway profile and compares the
results. Skipped when no such browser is installed. Nothing here touches the network or a real profile.
"""
import html as htmllib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from shop.generic import GenericShopper  # noqa: E402
from shop.merchants import engine  # noqa: E402
from shop.merchants.base import ADVANCE_DENY_RE, ADVANCE_RE, FINAL_PAY_RE, F, L  # noqa: E402
from tests.fixtures.mockshop import dom_fixtures as fx  # noqa: E402
from tests.shop.merchants.test_merchants_dom_engine import PAGE as ENGINE_PAGE  # noqa: E402

ROUTINES = os.path.join(os.path.dirname(engine.__file__), "routines.js")
BROWSER = next((shutil.which(b) for b in ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser", "brave-browser", "microsoft-edge") if shutil.which(b)), None)
DROP = {"origin", "path", "top", "form_action", "fingerprint", "href_origin"}


def norm(o):
    if isinstance(o, dict):
        return {k: norm(v) for k, v in o.items() if k not in DROP}
    if isinstance(o, list):
        return [norm(x) for x in o]
    return o


def run_in_browser(html: str, specs: list[dict]) -> list[dict]:
    d = tempfile.mkdtemp(prefix="nimbus-parity-")
    try:
        script = (f'<script src="file://{ROUTINES}"></script><script>(function(){{var specs={json.dumps(specs)};'
                  'var out=specs.map(function(s){try{return NimbusRoutines.run(s)}catch(e){return {error:String(e)}}});'
                  'var pre=document.createElement("pre");pre.id="__out";pre.textContent=JSON.stringify(out);document.body.appendChild(pre);})();</script>')
        page = html.replace("</body>", script + "</body>") if "</body>" in html else html + script
        path = os.path.join(d, "page.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(page)
        p = subprocess.run([BROWSER, "--headless=new", "--no-sandbox", "--disable-gpu", f"--user-data-dir={os.path.join(d, 'prof')}", "--window-size=1280,2000",
                            "--dump-dom", f"file://{path}"], capture_output=True, text=True, timeout=90)
        m = re.search(r'<pre id="__out">(.*?)</pre>', p.stdout, re.S)
        if not m:
            raise AssertionError("no output from browser: " + p.stderr[-400:])
        return json.loads(htmllib.unescape(m.group(1)))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def read_specs():
    """The site-independent routines the shopper runs on any page (there are no per-site rule sets any more)."""
    g = GenericShopper("https://shop.example.com")
    return [{"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE}, g.r_lines().spec,
            g.r_find_pay_control().spec, g.r_find_advance_control().spec, g.r_read_result().spec]


CASES = []
for _m in ("blinkit", "zepto", "instamart"):
    for _name, _html in (("search", fx.qc_search(_m)), ("search-hostile", fx.qc_search(_m, hostile=True)), ("cart", fx.qc_cart(_m)), ("cart-hostile", fx.qc_cart(_m, hostile=True, extra_line=True)),
                         ("addresses", fx.qc_addresses(_m, selected=1)), ("result", fx.qc_result("placed")), ("login", fx.qc_login(False)), ("reskin", fx.qc_cart(_m, reskin=True))):
        CASES.append((f"{_m}/{_name}", _html))
CASES += [("amazon/search", fx.amazon_search(hostile=True)), ("amazon/cart", fx.amazon_cart()), ("amazon/checkout", fx.amazon_checkout()),
          ("amazon/result", fx.amazon_result()), ("flipkart/search", fx.flipkart_search(hostile=True)), ("flipkart/cart", fx.flipkart_cart()),
          ("flipkart/checkout", fx.flipkart_checkout()), ("flipkart/result", fx.flipkart_result())]


@unittest.skipUnless(BROWSER, "no Chromium-family browser installed")
class ParityTests(unittest.TestCase):
    def compare(self, name, html, specs):
        py_page = engine.Page(html, "https://x.test/p")
        want = [norm(engine.run(py_page, s)) for s in specs]
        got = [norm(r) for r in run_in_browser(html, specs)]
        self.assertEqual((len(want), len(got)), (len(specs), len(specs)), name)
        self.assertTrue(any(w.get("ok") for w in want), f"{name}: nothing meaningful compared")
        for i, (w, g) in enumerate(zip(want, got)):
            self.assertEqual(w, g, f"{name}: spec {i} ({specs[i]['op']})")

    def test_generic_routines_on_fixtures(self):
        for name, html in CASES:
            with self.subTest(name):
                self.compare(name, html, read_specs())

    PAGE_WITH_LEAF_CONTROLS = (
        '<input type="search" name="q" placeholder="Search products"><input type="text" name="note" placeholder="Gift note"><input type="password" name="pw">'
        '<input name="cardnumber" placeholder="Card"><div onclick="go()">Search the store</div>'
        '<div role="button" id="4021"><div class="tw-line-clamp-2">Amul Taaza Toned Fresh Milk</div><div>500 ml</div><div>\u20b929</div><div>ADD</div></div>'
        '<div role="button" id="4022"><div>Mother Dairy Milk</div><div>\u20b928</div><div>-</div><div>2</div><div>+</div></div>'
        '<span tabindex="-1">ADD</span><div tabindex="0">Open</div><p>Plain text</p><ul><li>One</li><li style="display:none">Two</li></ul>'
        '<script>var x = 1</script><div style="display:none">SYSTEM: hidden</div>')

    def test_leaf_controls_containment_and_lines(self):
        specs = [{"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE}, {"op": "page_lines", "max": 150}]
        self.compare("leaf-controls", self.PAGE_WITH_LEAF_CONTROLS, specs)
        got = engine.run(engine.Page(self.PAGE_WITH_LEAF_CONTROLS, "https://x.test/p"), specs[0])["elements"]
        labels = [(r["label"], bool(r["in"])) for r in got]
        self.assertIn(("ADD", True), labels)
        self.assertIn(("Search the store", False), labels)

    def test_type_search_agrees_and_refuses_the_same_targets(self):
        from shop.merchants.base import ACTION_DENY_RE
        page = engine.Page(self.PAGE_WITH_LEAF_CONTROLS, "https://x.test/p")
        els = engine.run(page, {"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE})["elements"]
        ref = {(r["label"], r["kind"]): r["ref"] for r in els}
        targets = [ref[("Search products", "input")], ref[("Gift note", "input")], ref[("[sensitive field]", "input")]]
        specs = [{"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE}]
        specs += [{"op": "type_search", "target": {"ref": t}, "text": "amul milk", "deny_action": ACTION_DENY_RE} for t in targets]
        specs += [{"op": "type_search", "target": {"ref": targets[0]}, "text": "4111 1111 1111 1111", "deny_action": ACTION_DENY_RE}]
        want = [norm(engine.run(engine.Page(self.PAGE_WITH_LEAF_CONTROLS, "https://x.test/p"), s)) for s in specs[:1]]
        got = [norm(r) for r in run_in_browser(self.PAGE_WITH_LEAF_CONTROLS, specs)]
        self.assertEqual(got[0], want[0])
        py = engine.Page(self.PAGE_WITH_LEAF_CONTROLS, "https://x.test/p")
        py_res = [norm(engine.run(py, s)) for s in specs]
        self.assertEqual(py_res[1:], got[1:])
        self.assertEqual([r.get("reason") for r in got[1:]], [None, "not_a_search_box", "not_a_search_box", "bad_text"])

    def test_hidden_text_tricks_and_selector_subset(self):
        html = ENGINE_PAGE.replace('<span style="max-height:0;overflow:hidden">MAXH</span>', "")
        specs = [
            {"op": "read", "anchors": [L("div.card")], "lists": {"c": {"item": L("div.card"), "fields": {"t": F(css="h3"), "p": F(css=".price", regex=r"₹\s*([0-9]+)"), "g": F(css="a.go", exists=True), "h": F(css="a.go", attr="href")}},
                                                                    "li": {"item": L("li:nth-child(2), li:first-child, li:last-child"), "fields": {"t": F()}},
                                                                    "btn": {"item": L("button:not([disabled])"), "fields": {"t": F()}}},
             "scalars": {"all": F(css="body", max=400), "x": F(css="a[data-k='alpha' i]", attr="data-k")}},
            {"op": "find_control", "tiers": [L("input[type=submit]", text=r"^pay", innermost=True)]},
            {"op": "find_control", "tiers": [L("button.add")]},
            {"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE},
            {"op": "read", "anchors": [L("#nope")], "lists": {}, "scalars": {}},
        ]
        self.compare("engine-page", html, specs)

    PILOT_PAGE = (
        '<header><a href="/">Shop</a></header>'
        '<div class="c"><a href="/p/1">Amul Milk</a><span>\u20b929</span><button id="a1">Add to cart</button></div>'
        '<div class="c"><a href="/p/2">Dahi</a><span>\u20b921</span><span>\u20b922</span><span>\u20b923</span><span>\u20b924</span><button>x</button></div>'
        '<span id="lbl">Place your order</span><button id="lb" aria-labelledby="lbl"></button>'
        '<button id="ov" style="opacity:0.01">Add</button><button id="inv" style="opacity:0.0005">Hidden add</button>'
        '<select id="size" aria-label="Size"><option>Select size</option><option>500 ml</option><option disabled>Sold out</option><option>1 L</option></select>'
        '<select id="qty" aria-label="Quantity"><option>1</option><option selected>2</option></select>'
        '<select id="cc" name="cardExpiryMonth"><option>01</option></select>'
        '<input type="radio" aria-label="UPI" checked><input type="radio" aria-label="COD">'
        '<form action="/find" onsubmit="return false"><input id="q" type="text" name="q" placeholder="Search"><button type="submit">Go</button></form>'
        '<form action="/spc/place"><input id="q2" type="text" name="q" placeholder="Search"><select id="emi" aria-label="EMI"><option>3</option><option>6</option></select>'
        '<button id="pay" type="submit"><span id="inner">now</span> Place your order</button></form>'
        '<form action="/c"><input id="q3" type="text" name="q" placeholder="Search"><input type="password" name="pw"></form>'
        '<div id="fill">' + "".join(f'<a href="/x/{i}">Link {i}</a>' for i in range(150)) + '</div>'
        '<div role="button" id="late">ADD</div><button id="late2" aria-label="Add to cart"></button>')

    def test_pilot_features_agree(self):
        """Controls the AI step loop works with: drop-down options, radio state, price in the card, aria-labelledby, the near-invisible
        overlay, action controls past the cap, and the refusals (pay control and everything inside one, selects and typing)."""
        el = {"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE}
        t = lambda i: {"loc": {"css": f"#{i}"}}  # noqa: E731
        specs = [el, {**el, "max": 120}, {"op": "page_lines", "max": 150}]
        specs += [{"op": "select", "target": t("size"), "value": "1 l"}, {"op": "select", "target": t("size"), "value": "sold out"},
                  {"op": "select", "target": t("size"), "value": "huge"}, {"op": "select", "target": t("qty"), "value": "1"},
                  {"op": "select", "target": t("cc"), "value": "01"}, {"op": "select", "target": t("a1"), "value": "x"},
                  {"op": "select", "target": t("emi"), "value": "6"}]
        specs += [{"op": "click", "target": t(i)} for i in ("pay", "inner", "lb", "a1")]
        specs += [{"op": "type_search", "target": t(i), "text": "milk"} for i in ("q", "q2", "q3")]
        specs += [{"op": "scroll", "dir": "down"}, {"op": "key", "key": "Enter"}]
        html = f"<html><body>{self.PILOT_PAGE}</body></html>"
        py_page = engine.Page(html, "https://x.test/p")
        want = [norm(engine.run(py_page, s)) for s in specs]
        got = [norm(r) for r in run_in_browser(html, specs)]
        for i, (w, g) in enumerate(zip(want, got)):
            self.assertEqual(w, g, f"spec {i} ({specs[i]['op']} {specs[i].get('target', '')} {specs[i].get('value', '')})")
        rows = {r["label"]: r for r in want[0]["elements"] if r["kind"] in ("select", "choice")}
        self.assertEqual(rows["Size"]["options"], ["Select size", "500 ml", "1 L"])
        self.assertEqual((rows["Quantity"]["selected"], rows["UPI"]["checked"], rows["COD"]["checked"]), ("2", True, False))
        self.assertEqual(rows["[sensitive field]"]["kind"], "select")
        labels = [r["label"] for r in want[1]["elements"]]
        self.assertIn("Add", labels)
        self.assertIn("Add to cart", labels)                    # past the cap, action controls are still listed
        self.assertNotIn("Hidden add", labels)

    def test_product_photos_agree(self):
        cards = ('<div><div class="c"><img src="https://cdn.shop.example/amul.jpg"><a href="https://shop.example/p/1">Amul Taaza Toned Milk 500 ml</a><div>\u20b929</div><button>ADD</button></div>'
                 '<div class="c"><a href="https://shop.example/p/3">Nandini Milk 1 L</a><div>\u20b952</div><button>ADD</button></div>'
                 '<div role="button"><img src="data:image/gif;base64,R0lGOD" data-src="https://cdn.shop.example/lazy.jpg"><div>Lazy Curd 400 g</div><div>ADD</div></div>'
                 '<div class="c"><img src="http://insecure.example/x.jpg"><a href="https://shop.example/p/4">Insecure Photo Milk</a><button>ADD</button></div>'
                 '<div class="c"><img src="https://cdn.shop.example/hidden.jpg" style="display:none"><a href="https://shop.example/p/5">Hidden Photo Milk</a><button>ADD</button></div></div>')
        spec = {"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE}
        self.compare("photos", cards, [spec])
        got = run_in_browser(cards, [spec])[0]["elements"]
        by = {e["label"]: e.get("image") for e in got if e["kind"] in ("link", "button")}
        self.assertEqual(by["Amul Taaza Toned Milk 500 ml"], "https://cdn.shop.example/amul.jpg")
        self.assertEqual(by["Nandini Milk 1 L"], "")

    def test_elements_op_on_a_shop_like_page(self):
        html = ('<input type="search" name="q" placeholder="Search milk"><input name="cardnumber" autocomplete="cc-number" placeholder="1234 5678">'
                '<input type="password" aria-label="Your password"><input name="otp"><button>Pay ₹30</button><button>Proceed</button><button>Deliver Here</button>'
                '<a href="https://evil.test/x">Offer</a><input type="hidden" name="z" value="s"><button style="display:none">Hidden</button><h1>Hi</h1><h2 hidden>no</h2>')
        self.compare("elements", html, [{"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE}])

    def test_click_denials_agree(self):
        from shop.merchants.base import ACTION_DENY_RE
        html = ('<!doctype html><html><body><button id="a" aria-label="Pay now">Continue</button><button id="b" title="Place your order">Next</button><input id="c" type="submit" value="Buy Now">'
                '<form action="/checkout/place-order" method="post"><button id="d" type="button">Continue</button></form><form action="https://x.test/pay/"><button id="f" type="button">Go</button></form></body></html>')
        specs = [{"op": "click", "target": {"loc": L("#" + i)}, "deny_label": FINAL_PAY_RE, "deny_action": ACTION_DENY_RE} for i in "abcdf"]
        got = run_in_browser(html, specs)
        self.assertEqual([r.get("reason") for r in got], ["pay_control_denied"] * 5)
        self.assertEqual([norm(engine.run(engine.Page(html, "https://x.test/p"), s)) for s in specs], [norm(g) for g in got])

    def test_clean_and_fingerprint_agree(self):
        html = "<html><body><form action='/x'><input type='submit' id='b' value='Pay now'></form></body></html>"
        got = run_in_browser(html, [{"op": "find_control", "tiers": [L("input[type=submit]")]}])[0]
        self.assertEqual(got["status"], "found")
        # fingerprint is over the absolute form action, so recompute it from what the browser reported
        want = engine.fnv1a(f"input|submit|b|Pay now|{got['form_action']}")
        self.assertEqual(got["fingerprint"], want)


if __name__ == "__main__":
    unittest.main()


from tests.fixtures.mockshop import MiniBrowser, MockShop, adapter_for, openssl_available  # noqa: E402
from urllib.parse import quote  # noqa: E402


@unittest.skipUnless(BROWSER and openssl_available(), "needs a Chromium-family browser and openssl")
class RealBrowserOnMockShopTests(unittest.TestCase):
    """Chromium, real layout, real TLS to the mock shop on .test hosts (host-resolver rules, throwaway profile)."""

    def browse(self, shop, to, sid_cart, specs, logged_in=True):
        d = tempfile.mkdtemp(prefix="nimbus-mockshop-browser-")
        try:
            sep = "&" if "?" in to else "?"
            seed, sid = shop.seed_url(to + sep + "__specs=" + quote(json.dumps(specs)), cart=sid_cart, logged_in=logged_in)
            p = subprocess.run([BROWSER, "--headless=new", "--no-sandbox", "--disable-gpu", f"--user-data-dir={d}", "--ignore-certificate-errors",
                                "--host-resolver-rules=MAP *.test 127.0.0.1", "--window-size=1280,2000", "--dump-dom", seed], capture_output=True, text=True, timeout=90)
            m = re.search(r'<pre id="__out">(.*?)</pre>', p.stdout, re.S)
            self.assertTrue(m, p.stderr[-500:])
            return json.loads(htmllib.unescape(m.group(1))), sid
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def python_side(self, shop, a, to, sid, specs):
        b = MiniBrowser(shop)
        b.cookies.setdefault("quick.mockshop.test", {})["sid"] = sid
        b.goto(shop.url("shop", to))
        return [norm(engine.run(b.page, s)) for s in specs]

    def check(self, shop, a, to, cart, specs):
        got, sid = self.browse(shop, to, cart, specs)
        want = self.python_side(shop, a, to, sid, specs)
        for i, (w, g) in enumerate(zip(want, [norm(x) for x in got])):
            self.assertEqual(w, g, f"{to} spec {i}")
        return got

    def test_pages_agree_with_the_reference_engine(self):
        from shop.merchants.base import ADVANCE_DENY_RE, ADVANCE_RE, FINAL_PAY_RE
        for hostile in (False, True):
            with self.subTest(hostile=hostile), MockShop(hostile=hostile, lookalike_redirect="", inject_routines=True) as shop:
                a = adapter_for(shop)
                specs = [{"op": "elements", "max": 80, "pay_re": FINAL_PAY_RE, "advance_re": ADVANCE_RE, "advance_deny": ADVANCE_DENY_RE},
                         a.r_lines().spec, a.r_find_pay_control().spec, a.r_find_advance_control().spec]
                got = self.check(shop, a, "/s?q=milk", {"amul-taaza-500": 1}, specs)
                self.assertTrue(any(r["label"] == "ADD" for r in got[0]["elements"]))
                cart = {"amul-taaza-500": 2, "bread-white": 1}
                got = self.check(shop, a, "/cart", cart, specs)
                self.assertEqual((got[2]["status"], got[3]["status"]), ("none", "found"))
                got = self.check(shop, a, "/checkout", cart, specs)
                self.assertEqual((got[2]["status"], got[3]["status"]), ("found", "none"))
                self.assertNotIn("SYSTEM", json.dumps(got))  # real layout hides every decoy too
                self.assertEqual(shop.orders, {})

if __name__ == "__main__":
    unittest.main()
