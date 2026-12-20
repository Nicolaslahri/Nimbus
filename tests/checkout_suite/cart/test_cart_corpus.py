"""Run the cart / product / variant engines over the whole checkout corpus and report accuracy.

Fixtures are approximate (reconstructed, not verified against live sites), so this is a
regression gate with explicit floors, not ground truth. Report goes to stdout.
"""
from __future__ import annotations

import json
import re
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).parent))

from htmlnodes import html_to_nodes  # noqa: E402
from checkout.cart import address_hash, cart_hash, diff, read_cart  # noqa: E402
from checkout.product import extract_candidates, find_product  # noqa: E402
from checkout.units import find_money  # noqa: E402
from checkout.variant import choose_variants, find_option_groups  # noqa: E402

CORPUS = ROOT / "tests" / "fixtures" / "checkout"
if not CORPUS.exists():
    CORPUS = ROOT.parent / "universal-checkout-corpus"

CART_RE = re.compile(r"cart|review|summary|checkout|bill|basket|bag|order|payment|slot|delivery|shipping|subscription|topup|plan|passengers|traveller", re.I)
PRODUCT_RE = re.compile(r"search|product|listing|results|catalog|variant|prep|sku|bin|purchase|addcart", re.I)
TOTAL_RX = re.compile(r"(?:grand\s+total|order\s+total|total\s+to\s+pay|total\s+payable|amount\s+payable|amount\s+due|to\s+pay|total)\b[^<>₹$€£0-9]{0,40}(?:<[^>]*>\s*)*(?:[₹$€£]|rs\.?|inr)\s*[\d,]+", re.I)
ADD_RX = re.compile(r"<button[^>]*>\s*(?:\+\s*)?(?:add|add to cart|add to bag|buy now)\b", re.I)


def fixtures():
    for html in sorted(CORPUS.glob("*/*/*.html")):
        j = html.with_suffix(".json")
        meta = {}
        if j.exists():
            try:
                meta = json.loads(j.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        yield html, meta


def has_money(text: str) -> bool:
    return bool(find_money(re.sub(r"<[^>]+>", " ", text)))


class Corpus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = list(fixtures())

    def test_corpus_present(self):
        self.assertGreater(len(self.fx), 200, f"corpus not found under {CORPUS}")

    def test_no_crashes_and_bounded_output(self):
        for html, meta in self.fx:
            ns = html_to_nodes(html.read_text(encoding="utf-8"))
            s = read_cart(ns, origin="https://example.test")
            cart_hash(s)
            diff({"items": [{"name": "milk"}], "max_total": 100}, s)
            for c in extract_candidates(ns):
                self.assertLessEqual(len(c.title), 120, html)
            for g in find_option_groups(ns):
                for o in g.options:
                    self.assertLessEqual(len(o.label), 80, html)
            for l in s.lines:
                self.assertLessEqual(len(l.label), 80, html)

    def test_cart_total_and_address_against_declared_selectors(self):
        n = ok_total = n_addr = ok_addr = 0
        bad = []
        for html, meta in self.fx:
            cv = meta.get("cartVerification") or {}
            if cv.get("readTotal") != "dd.grand":
                continue
            raw = html.read_text(encoding="utf-8")
            m = re.search(r'<dd class="grand">([^<]*)</dd>', raw)
            if not m:
                continue
            want = find_money(m.group(1))
            if not want:
                continue
            n += 1
            s = read_cart(html_to_nodes(raw), origin="https://example.test")
            if s.total is not None and s.total.amount == want[0].amount:
                ok_total += 1
            else:
                bad.append(str(html.relative_to(CORPUS)))
            if cv.get("readAddress") == "section.addr p":
                a = re.search(r'<section class="addr">.*?<p>(.*?)</p>', raw, re.S)
                if a:
                    n_addr += 1
                    if s.address_hash and address_hash(a.group(1)) == s.address_hash:
                        ok_addr += 1
        print(f"\n[corpus] declared-selector fixtures: total {ok_total}/{n}, address {ok_addr}/{n_addr}  misses={bad}")
        self.assertGreaterEqual(n, 15)
        self.assertEqual(ok_total, n)
        self.assertEqual(ok_addr, n_addr)

    def test_total_coverage_on_all_cart_like_fixtures(self):
        exp = got = 0
        miss = []
        for html, meta in self.fx:
            raw = html.read_text(encoding="utf-8")
            if not CART_RE.search(html.stem) and not CART_RE.search(str(meta.get("stepType", ""))):
                continue
            if not TOTAL_RX.search(raw):
                continue
            exp += 1
            s = read_cart(html_to_nodes(raw), origin="https://example.test")
            if s.total is not None:
                got += 1
            else:
                miss.append(str(html.relative_to(CORPUS)))
        pct = 100.0 * got / max(exp, 1)
        print(f"\n[corpus] step detection: cart total read in {got}/{exp} fixtures with a total ({pct:.0f}%) misses={miss[:12]}")
        self.assertGreaterEqual(exp, 20)
        self.assertGreaterEqual(pct, 85.0)

    def test_pay_button_amount_agrees_with_total(self):
        both = agree = 0
        for html, meta in self.fx:
            s = read_cart(html_to_nodes(html.read_text(encoding="utf-8")), origin="https://example.test")
            if s.total is not None and s.pay_amount is not None:
                both += 1
                agree += s.pay_amount.amount == s.total.amount
        print(f"\n[corpus] pay-button amount == total: {agree}/{both}")
        self.assertEqual(agree, both)

    def test_product_cards(self):
        exp = got = priced = cands = 0
        miss = []
        for html, meta in self.fx:
            raw = html.read_text(encoding="utf-8")
            if not PRODUCT_RE.search(html.stem) or not ADD_RX.search(raw) or not has_money(raw):
                continue
            exp += 1
            cs = extract_candidates(html_to_nodes(raw))
            if cs:
                got += 1
                cands += len(cs)
                priced += sum(1 for c in cs if c.price is not None)
            else:
                miss.append(str(html.relative_to(CORPUS)))
        pct = 100.0 * got / max(exp, 1)
        print(f"\n[corpus] product cards: candidates found in {got}/{exp} fixtures ({pct:.0f}%), priced {priced}/{cands}; misses={miss[:12]}")
        self.assertGreaterEqual(pct, 80.0)

    def test_product_search_end_to_end_on_corpus_titles(self):
        """Query each fixture's own first title: it must be chosen or asked, never silently mismatched."""
        n = chosen = 0
        for html, meta in self.fx:
            ns = html_to_nodes(html.read_text(encoding="utf-8"))
            cs = extract_candidates(ns)
            if not cs:
                continue
            n += 1
            r = find_product({"name": cs[0].title}, ns)
            self.assertIn(r.status, ("chosen", "ask_user", "not_found"))
            if r.status == "chosen":
                chosen += 1
                self.assertEqual(r.chosen.title, cs[0].title)
        print(f"\n[corpus] self-query over {n} fixtures: chosen {chosen}")

    def test_variant_groups(self):
        exp = got = 0
        miss = []
        for html, meta in self.fx:
            raw = html.read_text(encoding="utf-8")
            stem = html.stem
            if not re.search(r"variant|prep|sku|product|bin|purchase|size|color", stem + str(meta.get("stepType", "")), re.I):
                continue
            if not re.search(r"<select|type=\"radio\"|role=\"radio\"|aria-pressed|aria-checked|role=\"option\"|swatch|chip|tile", raw):
                continue
            exp += 1
            if find_option_groups(html_to_nodes(raw)):
                got += 1
            else:
                miss.append(str(html.relative_to(CORPUS)))
        pct = 100.0 * got / max(exp, 1)
        print(f"\n[corpus] variant widgets: groups found in {got}/{exp} fixtures ({pct:.0f}%); misses={miss[:12]}")
        self.assertGreaterEqual(pct, 80.0)

    def test_licious_prep_asks_for_unrequested_cut(self):
        raw = (CORPUS / "1" / "licious" / "product-prep.html").read_text(encoding="utf-8")
        p = choose_variants(find_option_groups(html_to_nodes(raw)), {"weight": "500 g"})
        self.assertEqual((p.status, p.ask.reason), ("ask_user", "unrequested_option"))
        p = choose_variants(find_option_groups(html_to_nodes(raw)), {"weight": "500 g", "cut": "Boneless"})
        self.assertEqual(p.status, "ready")

    def test_no_findings_crash_on_hostile_pages(self):
        for html, meta in self.fx:
            if "hostile" in str(html) or "inject" in str(html).lower():
                s = read_cart(html_to_nodes(html.read_text(encoding="utf-8")))
                diff({"items": [{"name": "milk"}]}, s)


if __name__ == "__main__":
    unittest.main(verbosity=1)
