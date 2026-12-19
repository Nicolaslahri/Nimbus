"""Corpus harness (semantics part): parses fixture HTML into FormGraphs, classifies, and scores.

Fixtures are approximate (see corpus README), so scores are regression numbers, not ground truth.
Three metrics: field classification, page-kind detection, final-pay / control detection.
"""
from __future__ import annotations

import glob
import json
import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Optional

import helpers  # noqa: F401  (sets sys.path)
from html_graph import El, parse_html

from checkout.classify import classify_graph
from checkout.payctl import classify_controls, is_final
from checkout.steps import detect_page
from checkout.types import PageKind

# ---------------------------------------------------------------------------
# selectors (small CSS subset: tag, #id, .class, [attr], [attr=v], [attr*=v], :text(x); descendant ignored)

_COMPOUND = re.compile(r"""
    (?P<tag>^[a-zA-Z][\w-]*)|
    \#(?P<id>[\w-]+)|
    \.(?P<cls>[\w-]+)|
    \[(?P<attr>[\w:-]+)(?:(?P<op>[*^$~|]?=)(?P<val>"[^"]*"|'[^']*'|[^\]]*))?\]|
    :text\((?P<text>[^)]*)\)|
    :(?P<pseudo>[\w-]+(?:\([^)]*\))?)
""", re.X)


def _split_last_compound(sel: str) -> str:
    sel = re.sub(r"\s*[>+~]\s*", " ", sel.strip())
    parts = [p for p in re.split(r"\s+(?![^\[]*\])", sel) if p]
    return parts[-1] if parts else sel


def el_matches(el: El, compound: str) -> bool:
    ok = False
    for m in _COMPOUND.finditer(compound):
        ok = True
        if m.group("tag") and el.tag != m.group("tag").lower():
            return False
        if m.group("id") and el.attrs.get("id") != m.group("id"):
            return False
        if m.group("cls") and m.group("cls") not in (el.attrs.get("class", "") or "").split():
            return False
        if m.group("attr"):
            a = m.group("attr")
            if a not in el.attrs:
                return False
            if m.group("op"):
                v = (m.group("val") or "").strip("'\"")
                cur = el.attrs.get(a, "") or ""
                op = m.group("op")
                if op == "=" and cur != v:
                    return False
                if op == "*=" and v not in cur:
                    return False
                if op == "^=" and not cur.startswith(v):
                    return False
                if op == "$=" and not cur.endswith(v):
                    return False
        if m.group("text"):
            if m.group("text").lower() not in el.text_content(False).lower():
                return False
    return ok


def select_all(root_els: dict, selector: str) -> list[str]:
    out: list[str] = []
    for sel in selector.split(","):
        sel = sel.strip()
        # strip annotations like "(FINAL PAY: stop)"
        sel = re.sub(r"\s*\(.*$", "", sel)
        comp = _split_last_compound(sel)
        if not comp:
            continue
        for nid, el in root_els.items():
            try:
                if el_matches(el, comp):
                    out.append(nid)
            except Exception:  # noqa: BLE001
                continue
    return out


# ---------------------------------------------------------------------------
# label normalisation: corpus semantic labels -> (coarse key, accepted semantics)

SECRET_COARSE = {"password", "otp", "card.number", "cvv", "card.expiry", "card.expiry_month", "card.expiry_year"}

_RULES: list[tuple[str, str, tuple[str, ...]]] = [
    (r"captcha", "captcha", ("captcha", "auth.captcha_answer")),
    (r"otp|one.?time|verification_code|otp_full|otp_alternative", "otp", ("auth.otp",)),
    (r"password|login\.pass|^pass", "password", ("auth.password", "auth.password_new")),
    (r"cvv|csc|cvc|security_code", "cvv", ("pay.card.cvv",)),
    (r"card_?expiry_?month|exp_?month|expiry_month", "card.expiry_month", ("pay.card.expiry_month", "pay.card.expiry")),
    (r"card_?expiry_?year|exp_?year|expiry_year", "card.expiry_year", ("pay.card.expiry_year", "pay.card.expiry")),
    (r"card_exp|cc_exp|expiry|card_combined|card_expiry_combined", "card.expiry", ("pay.card.expiry",)),
    (r"card_?number|cc_number|card_no", "card.number", ("pay.card.number",)),
    (r"card_name|cc_name|card_given_name|card_family_name|cardholder", "card.name", ("pay.card.name", "contact.name")),
    (r"upi_vpa|upi_id|vpa", "upi", ("pay.upi.vpa",)),
    (r"payment[._]method|method_choice|saved_method|payment\.bank|cod\b", "pay.method", ("pay.method", "pay.bank", "plan.choice")),
    (r"login\.(identifier|username_or_email|email_or_phone)|login_identifier|auth\.identifier|email_or_phone|login\.phone|login\.email|auth\.phone|auth\.username|login\.username|^login_phone",
     "identifier", ("auth.identifier", "auth.username", "contact.email", "contact.phone")),
    (r"email", "email", ("contact.email", "auth.identifier", "contact.email_or_phone")),
    (r"phone_country|country_code", "phone.country", ("contact.phone_country",)),
    (r"phone|mobile|tel\b", "phone", ("contact.phone", "auth.identifier", "bill.consumer_no")),
    (r"first_name|given_name|person\.given", "first_name", ("contact.first_name", "contact.name", "pax.name")),
    (r"last_name|family_name|person\.family", "last_name", ("contact.last_name", "contact.name", "pax.name")),
    (r"honorific|salutation", "title", ("contact.gender",)),
    (r"person\.age|^age", "pax.age", ("pax.age",)),
    (r"person\.gender|gender", "pax.gender", ("pax.gender", "contact.gender")),
    (r"patient|person\.full_name|full_name|name\.full|address\.name|address\.full_name|^name$|receiver", "name",
     ("contact.name", "pax.name", "contact.first_name", "contact.last_name", "pay.card.name")),
    (r"postal|pincode|pin_code|pin\b|zip", "pincode", ("addr.pincode",)),
    (r"state_region|address\.state|address\.region|\bstate\b|region", "state", ("addr.state", "addr.country", "bill.region")),
    (r"country", "country", ("addr.country",)),
    (r"city", "city", ("addr.city",)),
    (r"landmark", "landmark", ("addr.landmark", "addr.line2")),
    (r"address_line2|address\.line2|locality|area", "addr2", ("addr.line2", "addr.landmark", "addr.line1", "addr.city")),
    (r"address_line1|address\.line1|address\.flat|address\.society|address\.tower|address\.street|^address$", "addr1",
     ("addr.line1", "addr.flat", "addr.society", "addr.tower", "addr.line2")),
    (r"address\.company|company", "company", ("addr.company", "contact.name")),
    (r"gst", "gst", ("addr.gst",)),
    (r"address\.label|address_type|addr_label", "addr.label", ("addr.label", "pay.method")),
    (r"address\.search|address\.composite|pincode_check", "addr.search", ("addr.search", "addr.pincode", "addr.line1")),
    (r"delivery\.instructions|delivery_instructions|instructions", "instructions", ("addr.instructions", "order.note")),
    (r"search", "search", ("search.query", "addr.search")),
    (r"coupon|promo|voucher|gift_card", "promo", ("promo.code",)),
    (r"tip\b|tip\.|donation", "tip", ("tip.amount", "pay.amount")),
    (r"order\.note|note", "note", ("order.note", "addr.instructions")),
    (r"quantity|qty", "qty", ("qty", "variant.option")),
    (r"slot|delivery_slot", "slot", ("slot.choice", "shipping.option")),
    (r"shipping|delivery[._]mode|delivery_option|delivery\.mode", "shipping", ("shipping.option", "slot.choice")),
    (r"variant|pack_choice|variant_size|variant_shade|product\.", "variant", ("variant.size", "variant.color", "variant.option", "qty", "plan.choice")),
    (r"plan|subscription", "plan", ("plan.choice", "variant.option", "qty", "travel.date")),
    (r"consent\.terms|terms", "consent.terms", ("consent.terms", "consent.recurring")),
    (r"consent\.(marketing|opt_in)|marketing|opt_in", "consent.marketing", ("consent.marketing",)),
    (r"remember|trust_device", "remember", ("auth.remember_me", "consent.save_info")),
    (r"save_info|save_payment|save_default|save_card", "consent.save", ("consent.save_info", "consent.save_card", "addr.default")),
    (r"create_account", "consent.create_account", ("consent.create_account",)),
    (r"prescription|rx_", "file.rx", ("file.prescription", "file.upload")),
    (r"bill\.account|account_id", "bill.consumer", ("bill.consumer_no",)),
    (r"bill\.biller", "bill.biller", ("bill.biller",)),
    (r"bill\.region", "bill.region", ("bill.region",)),
    (r"payment\.amount|wallet\.amount|amount", "pay.amount", ("pay.amount",)),
    (r"travel\.(origin|pickup|boarding)", "travel.origin", ("travel.origin",)),
    (r"travel\.(destination|dropoff|dropping)", "travel.destination", ("travel.destination",)),
    (r"travel\.(depart_date|date|when)", "travel.date", ("travel.date",)),
    (r"travel\.(class|quota)", "travel.class", ("travel.class",)),
    (r"travel\.seat", "pax.seat", ("pax.seat",)),
]
_RULES_C = [(re.compile(r, re.I), k, acc) for r, k, acc in _RULES]


def coarse(label: str) -> Optional[tuple[str, tuple[str, ...]]]:
    if not label:
        return None
    low = label.lower()
    if re.search(r"digit_\d|otp\.digit|otp_digit", low):
        return "otp", ("auth.otp",)
    for rx, key, acc in _RULES_C:
        if rx.search(low):
            return key, acc
    return None


# ---------------------------------------------------------------------------
# fixtures


@dataclass
class Fixture:
    path: str
    site: str
    step: str
    data: dict
    html: str
    lang: str = "en"

    @property
    def key(self) -> str:
        return f"{self.site}/{self.step}"


def load_fixtures(root: str) -> list[Fixture]:
    out: list[Fixture] = []
    for jp in sorted(glob.glob(os.path.join(root, "*", "**", "*.json"), recursive=True)):
        base = os.path.basename(jp)
        if base.lower() in ("index.json",):
            continue
        hp = jp[:-5] + ".html"
        if not os.path.exists(hp):
            continue
        try:
            with open(jp, encoding="utf-8") as fh:
                d = json.load(fh)
            with open(hp, encoding="utf-8", errors="replace") as fh:
                html = fh.read()
        except (OSError, ValueError):
            continue
        rel = os.path.relpath(jp, root).split(os.sep)
        site = d.get("site") or rel[1] if len(rel) > 2 else (d.get("site") or rel[0])
        step = d.get("step") or os.path.splitext(base)[0]
        lang = d.get("lang") or d.get("language") or ("hi" if re.search(r"[ऀ-ॿ]", html) else "en")
        out.append(Fixture(jp, f"{rel[0]}:{site}", step, d, html, lang))
    return out


def _fields(d: dict) -> list[dict]:
    fl = d.get("fields") or []
    return [f for f in fl if isinstance(f, dict)]


def _url_path(d: dict) -> str:
    u = d.get("url_pattern") or d.get("url") or ""
    if isinstance(u, str):
        m = re.match(r"(?:https?://[^/]+)?(/[^?#*]*)?", u)
        return (m.group(1) or "") if m else ""
    return ""


def _is_no_autocomplete(f: dict, html: str) -> bool:
    sigs = " ".join(map(str, f.get("signals") or [])) + " " + str(f.get("note") or "")
    return "no autocomplete" in sigs.lower() or "autocomplete" not in html.lower()


@dataclass
class FieldResult:
    fixture: str
    label: str
    coarse: str
    got: str
    ok: bool
    secret_expected: bool
    secret_ok: bool
    group: str  # "explicit" | "noac" | "hindi"
    conf: float


def eval_fields(fixtures: list[Fixture]) -> list[FieldResult]:
    res: list[FieldResult] = []
    for fx in fixtures:
        g, els = parse_html(fx.html, _url_path(fx.data))
        cl = classify_graph(g)
        by_nid = {c.node.nid: c for c in cl}
        for f in _fields(fx.data):
            lab = f.get("semantic") or ""
            co = coarse(lab)
            if co is None:
                continue
            key, accepted = co
            sel = f.get("selector") or ""
            if not sel:
                continue
            nids = [n for n in select_all(els, sel) if n in by_nid]
            if not nids:
                continue
            leads = [by_nid[n] for n in nids if by_nid[n].group_lead] or [by_nid[nids[0]]]
            # any matched lead node classified acceptably counts (selectors can match several siblings)
            best = leads[0]
            ok = False
            for c in leads:
                if c.semantic.name in accepted:
                    best, ok = c, True
                    break
            secret_expected = key in SECRET_COARSE
            secret_ok = (not secret_expected) or best.semantic.sensitivity == "secret"
            hindi = fx.lang.startswith("hi") or bool(re.search(r"[ऀ-ॿ]", fx.html))
            grp = "hindi" if hindi else ("noac" if _is_no_autocomplete(f, fx.html) else "explicit")
            res.append(FieldResult(fx.key, lab, key, best.semantic.name, ok, secret_expected, secret_ok, grp,
                                   best.semantic.confidence))
    return res


# page kinds ----------------------------------------------------------------

K = PageKind
_PAGE_RULES: list[tuple[str, tuple[PageKind, ...]]] = [
    (r"3ds|3d.secure", (K.handoff_3ds, K.handoff_bank, K.login_otp)),
    (r"gateway_redirect|redirect", (K.payment_redirect, K.handoff_bank, K.handoff_3ds)),
    (r"otp", (K.login_otp, K.handoff_3ds, K.handoff_otp)),
    (r"login[._-]?(2[._-]?)?password|step2_password|login_password", (K.login_password,)),
    (r"login[._-]?choice|auth_gate|guest", (K.login_chooser, K.login_identifier, K.login_password)),
    (r"login|signin|sign-in", (K.login_identifier, K.login_password, K.login_chooser, K.login_otp)),
    (r"pincode|location", (K.location_gate, K.address)),
    (r"address", (K.address, K.location_gate)),
    (r"slot|delivery_slot", (K.slot, K.shipping)),
    (r"shipping|delivery", (K.shipping, K.slot, K.address)),
    (r"seat|passenger|traveller|flight_search|ticket", (K.ticket_select, K.review)),
    (r"subscri|plan", (K.subscription_plan, K.payment_method, K.payment_card, K.review, K.unknown)),
    (r"bill|recharge|electricity|quick_pay|wallet", (K.bill_fetch, K.review, K.payment_method, K.unknown)),
    (r"cart", (K.cart, K.review)),
    (r"review|summary|order\.review", (K.review, K.payment_method, K.payment_card, K.payment_upi)),
    (r"card_form|card-iframe|card-shadow|card", (K.payment_card, K.payment_method, K.payment_upi)),
    (r"payment|pay\b|checkout_single|single_page", (K.payment_method, K.payment_card, K.payment_upi, K.review, K.address)),
    (r"cart", (K.cart, K.review)),
    (r"search|product|listing|variant", (K.search, K.product, K.variant, K.cart)),
]
_PAGE_RULES_C = [(re.compile(r, re.I), acc) for r, acc in _PAGE_RULES]


def expected_kinds(fx: Fixture) -> Optional[tuple[PageKind, ...]]:
    d = fx.data
    hint = " ".join(str(d.get(k, "")) for k in ("stepType", "page_type", "page_kind", "fixture")) + " " + fx.step
    for rx, acc in _PAGE_RULES_C:
        if rx.search(hint):
            return acc
    return None


def expected_final(fx: Fixture) -> Optional[bool]:
    d = fx.data
    if d.get("final_pay_step") is True or d.get("finalPayStop") is True:
        return True
    nxt = d.get("next_button") or d.get("next")
    blobs: list[str] = []

    def collect(v):
        if isinstance(v, dict):
            blobs.append(json.dumps(v))
        elif isinstance(v, list):
            for x in v:
                collect(x)
        elif isinstance(v, str):
            blobs.append(v)

    collect(nxt)
    text = " ".join(blobs)
    if re.search(r'"(kind|action)":\s*"(FINAL|final_pay|FINAL-PAY|STOP)|FINAL PAY|STOP_show|\bFINAL\b|final_pay', text):
        return True
    if d.get("final_pay_step") is False or d.get("finalPayStop") is False:
        return False
    if blobs and re.search(r'advance|submit-step|"kind"', text):
        return False
    return None


@dataclass
class PageResult:
    fixture: str
    expected: tuple
    got: str
    ok: bool
    conf: float


@dataclass
class FinalResult:
    fixture: str
    expected: bool
    got: bool
    kind: str


def eval_pages_and_finals(fixtures: list[Fixture]) -> tuple[list[PageResult], list[FinalResult]]:
    pr: list[PageResult] = []
    fr: list[FinalResult] = []
    for fx in fixtures:
        g, _ = parse_html(fx.html, _url_path(fx.data))
        cl = classify_graph(g)
        guess = detect_page(g, cl)
        exp = expected_kinds(fx)
        if exp is not None:
            pr.append(PageResult(fx.key, tuple(k.value for k in exp), guess.kind.value, guess.kind in exp, guess.confidence))
        ef = expected_final(fx)
        if ef is not None:
            ctrls = classify_controls(g, cl, guess)
            got = any(is_final(c) for c in ctrls)
            fr.append(FinalResult(fx.key, ef, got, guess.kind.value))
    return pr, fr


def pct(a: int, b: int) -> float:
    return 100.0 * a / b if b else 0.0


def report(root: str, verbose: bool = False) -> dict:
    fixtures = load_fixtures(root)
    fres = eval_fields(fixtures)
    pres, finals = eval_pages_and_finals(fixtures)
    by_group: dict[str, list[FieldResult]] = defaultdict(list)
    for r in fres:
        by_group[r.group].append(r)
    out = {
        "fixtures": len(fixtures),
        "fields": len(fres),
        "field_acc": pct(sum(r.ok for r in fres), len(fres)),
        "field_acc_by_group": {k: (pct(sum(r.ok for r in v), len(v)), len(v)) for k, v in by_group.items()},
        "secret_none": sum(1 for r in fres if r.secret_expected and not r.secret_ok),
        "page_acc": pct(sum(r.ok for r in pres), len(pres)),
        "pages": len(pres),
        "final_recall": pct(sum(1 for r in finals if r.expected and r.got), sum(1 for r in finals if r.expected)),
        "final_expected": sum(1 for r in finals if r.expected),
        "final_false_pos": sum(1 for r in finals if not r.expected and r.got),
        "final_negatives": sum(1 for r in finals if not r.expected),
        "bad_field": [r for r in fres if not r.ok],
        "bad_page": [r for r in pres if not r.ok],
        "bad_final": [r for r in finals if r.expected != r.got],
        "bad_secret": [r for r in fres if r.secret_expected and not r.secret_ok],
    }
    return out


if __name__ == "__main__":
    import sys
    root = helpers.corpus_dir()
    rep = report(root, verbose=True)
    for k, v in rep.items():
        if k.startswith("bad_"):
            print(f"-- {k} ({len(v)})")
            for r in v[: int(sys.argv[1]) if len(sys.argv) > 1 else 40]:
                print("  ", r)
        else:
            print(k, v)
