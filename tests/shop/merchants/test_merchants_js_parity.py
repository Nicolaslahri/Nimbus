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
from shop.merchants import engine, get_adapter  # noqa: E402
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


def read_specs(a):
    out = []
    for fn in ("r_login_state", "r_search_results", "r_read_cart", "r_list_addresses", "r_list_slots", "r_payment_options", "r_read_result", "r_find_pay_control", "r_find_advance_control"):
        try:
            out.append(getattr(a, fn)().spec)
        except Exception:
            pass
    return out


CASES = []
for _m, _url in (("blinkit", "https://blinkit.com"), ("zepto", "https://www.zeptonow.com"), ("instamart", "https://www.swiggy.com/instamart")):
    for _name, _html in (("search", fx.qc_search(_m)), ("search-hostile", fx.qc_search(_m, hostile=True)), ("cart", fx.qc_cart(_m)), ("cart-hostile", fx.qc_cart(_m, hostile=True, extra_line=True)),
                         ("addresses", fx.qc_addresses(_m, selected=1)), ("result", fx.qc_result("placed")), ("login", fx.qc_login(False)), ("reskin", fx.qc_cart(_m, reskin=True))):
        CASES.append((f"{_m}/{_name}", _m, _html))
CASES += [("amazon/search", "amazon_in", fx.amazon_search(hostile=True)), ("amazon/cart", "amazon_in", fx.amazon_cart()), ("amazon/checkout", "amazon_in", fx.amazon_checkout()),
          ("amazon/result", "amazon_in", fx.amazon_result()), ("flipkart/search", "flipkart", fx.flipkart_search(hostile=True)), ("flipkart/cart", "flipkart", fx.flipkart_cart()),
          ("flipkart/checkout", "flipkart", fx.flipkart_checkout()), ("flipkart/result", "flipkart", fx.flipkart_result())]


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

    def test_adapter_routines_on_fixtures(self):
        for name, mid, html in CASES:
            with self.subTest(name):
                self.compare(name, html, read_specs(get_adapter(mid)))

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

    def test_search_cart_and_checkout_agree_with_the_reference_engine(self):
        for hostile in (False, True):
            with self.subTest(hostile=hostile), MockShop(hostile=hostile, lookalike_redirect="", inject_routines=True) as shop:
                a = adapter_for(shop)
                got = self.check(shop, a, "/s?q=milk", {"amul-taaza-500": 1}, [a.r_search_results().spec])
                self.assertEqual(len(got[0]["lists"]["items"]), 5 if hostile else 4)
                cart = {"amul-taaza-500": 2, "bread-white": 1}
                got = self.check(shop, a, "/cart", cart, [a.r_read_cart().spec, a.r_find_pay_control().spec, a.r_find_advance_control().spec])
                self.assertEqual((got[1]["status"], got[2]["status"]), ("none", "found"))
                got = self.check(shop, a, "/checkout", cart, [a.r_read_cart().spec, a.r_find_pay_control().spec, a.r_find_advance_control().spec])
                self.assertEqual((got[1]["status"], got[2]["status"]), ("found", "none"))
                self.assertNotIn("SYSTEM", json.dumps(got))  # real layout hides every decoy too
                self.assertEqual(shop.orders, {})


if __name__ == "__main__":
    unittest.main()
