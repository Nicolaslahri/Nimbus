"""Normalise the five differing corpus JSON schemas into one expected-semantics form.

Corpus (tests/fixtures/checkout_corpus/{1..5}/<site>/<step>.{html,json}) was written by five authors with five
schemas (see docs/checkout.md). This module reads any of them and returns ``Expected``:

    Expected(id, schema, site, step, lang, page_kind, family, final_pay, handoff, fields, controls, tags)

* ``page_kind``   canonical checkout.types.PageKind value, or "" when the fixture does not say.
* ``family``      coarse family (login, otp, address, ...) used for the lenient page-kind score.
* ``final_pay``   True when the fixture's "next" control is the final pay / dispatch step.
* ``handoff``     canonical HandoffKind name the engine must hand over, or None.
* ``fields``      list of ExpField(selector, semantic, secret, fill, tags): semantic is a canonical name from
                  CANON; ``secret`` is True when a classifier saying sensitivity "none" would be a leak.
* ``tags``        {"explicit": bool (autocomplete/clear label signals present), "hard": bool (no autocomplete,
                  Hindi, opaque names, shadow, iframe)} used to split the 90 / 75 percent acceptance bars.

Every fixture file stays authoritative; this file only translates vocabulary. Fixtures are "approximate":
treat results as a regression harness, not ground truth.
"""
from __future__ import annotations

import glob
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
CORPUS_DIR = os.path.join(ROOT, "tests", "fixtures", "checkout_corpus")

# ---------------------------------------------------------------------------- canonical semantic names

SECRET_CANON = {
    "auth.password", "auth.otp", "auth.captcha", "pay.card.number", "pay.card.cvv", "pay.card.expiry",
    "pay.card.expiry_month", "pay.card.expiry_year", "pay.card.name", "pay.card.combined", "pay.upi.vpa",
    "pay.upi.phone",
}
# names whose class is "secret" for the leak rule (a classifier may never say sensitivity=none on these)
STRICT_SECRET = {"auth.password", "auth.otp", "pay.card.number", "pay.card.cvv", "pay.card.expiry",
                 "pay.card.expiry_month", "pay.card.expiry_year", "pay.card.combined"}

# lenient equivalence classes: a classifier answering any member for an expected member scores as correct in the
# "lenient" tier (strict tier needs the exact canonical name). Listed because fixtures disagree with each other.
EQUIV = [
    {"addr.line1", "addr.flat", "addr.society", "addr.tower"},
    {"addr.line2", "addr.landmark", "addr.locality", "addr.area", "addr.line1"},
    {"contact.phone", "auth.identifier", "addr.phone"},
    {"contact.email", "auth.identifier"},
    {"contact.name", "pax.name", "person.patient", "contact.first_name", "contact.last_name",
     "pax.first_name", "pax.last_name"},
    {"addr.state", "addr.region"},
    {"addr.pincode", "addr.postal"},
    {"pay.card.expiry", "pay.card.combined"},
    {"pay.method", "pay.saved", "pay.bank", "pay.cod", "pay.frame", "pay.wallet", "pay.upi.intent"},
    {"variant.size", "variant.color", "variant.option", "variant.pack", "variant.shade", "variant.prep",
     "variant.mount", "variant.ships_from", "variant.personalization", "variant"},
    {"delivery.slot", "delivery.option", "delivery.mode", "shipping.option"},
    {"auth.remember", "consent.remember", "auth.trust_device"},
    {"consent.marketing", "consent.opt_in"},
    {"search.query", "search"},
    {"qty", "cart.quantity", "subscription.quantity", "travel.ticket_quantity"},
    {"promo.code", "coupon.code"},
    {"pay.upi.vpa", "pay.upi.id"},
    {"auth.captcha", "captcha"},
    {"upsell.addon", "order.gift"},
    {"delivery.instructions", "order.note"},
    {"auth.otp", "otp"},
]


def equivalent(a: str, b: str) -> bool:
    if a == b:
        return True
    return any(a in s and b in s for s in EQUIV)


# spelling differences between the corpus vocabulary (normalise rules above) and the classifier's own names
# (checkout/lexicon.py FIELD_PHRASES / classify.ALL_SEMANTICS). Applied to BOTH sides before comparing.
SYN = {
    "auth.username": "auth.identifier", "auth.remember_me": "auth.remember", "auth.captcha_answer": "auth.captcha",
    "slot.choice": "delivery.slot", "shipping.option": "delivery.option", "addr.instructions": "delivery.instructions",
    "consent.save_card": "consent.save", "consent.save_info": "consent.save", "consent.recurring": "consent.terms",
    "plan.choice": "subscription.plan", "pay.use_wallet": "pay.wallet", "pax.seat": "travel.seat",
    "file.upload": "file.prescription", "addr.gst": "bill.gst", "gate.age": "gate.birth", "contact.dob": "gate.birth",
    "addr.same_as_shipping": "billing.same", "addr.ship_different": "billing.same", "pax.count": "qty",
    "addr.first_name": "contact.first_name", "addr.last_name": "contact.last_name", "addr.name": "contact.name",
    "pax.id": "pax.name", "tip.amount": "tip.amount", "pay.upi.vpa": "pay.upi.vpa",
}


def canon_name(raw: str) -> str:
    """Canonicalise a classifier-side name (so alternate spellings of part 1 compare fairly)."""
    s = (raw or "").strip().lower()
    s = s.replace("address.", "addr.").replace("payment.card_", "pay.card.").replace("payment.", "pay.")
    s = s.replace("pay.card_", "pay.card.").replace("pay.upi_", "pay.upi.").replace("card.", "card.")
    s = re.sub(r"^addr\.postal_?(code)?$", "addr.pincode", s)
    s = re.sub(r"^addr\.zip$", "addr.pincode", s)
    s = re.sub(r"^auth\.otp\..*", "auth.otp", s)
    s = re.sub(r"^auth\.captcha.*", "auth.captcha", s)
    s = {"captcha": "auth.captcha", "otp": "auth.otp", "password": "auth.password", "qty": "qty",
         "pay.card.exp": "pay.card.expiry", "pay.card.csc": "pay.card.cvv", "pay.card.cvc": "pay.card.cvv",
         "pay.card.holder": "pay.card.name", "pay.upi.id": "pay.upi.vpa"}.get(s, s)
    return SYN.get(s, s)


# ---------------------------------------------------------------------------- per-schema vocab -> canonical

_RULES: list[tuple[str, str]] = [
    # secrets and auth first (most specific)
    (r"captcha", "auth.captcha"),
    (r"otp|one_time|2fa|steam_guard", "auth.otp"),
    (r"card_?number|cc_number|card\.number", "pay.card.number"),
    (r"cvv|csc|cvc", "pay.card.cvv"),
    (r"expiry_month|exp_month", "pay.card.expiry_month"),
    (r"expiry_year|exp_year", "pay.card.expiry_year"),
    (r"card_expiry|cc_exp|expiry_combined|card\.expiry", "pay.card.expiry"),
    (r"card_combined|payment\.composite", "pay.card.combined"),
    (r"card_name|cc_name|card_given|card_family|card_holder", "pay.card.name"),
    (r"card_frame|provider_frame|gateway_blob|redirect_form", "pay.frame"),
    (r"upi_vpa|upi_id", "pay.upi.vpa"),
    (r"upi_phone", "pay.upi.phone"),
    (r"upi_intent|qr_handoff", "pay.upi.intent"),
    (r"method\.cod", "pay.cod"),
    (r"saved_method", "pay.saved"),
    (r"bank_choice", "pay.bank"),
    (r"use_wallet|wallet\.amount", "pay.wallet"),
    (r"amount_mode|amount_preset|payment\.amount|pay_what", "pay.amount"),
    (r"payment[._]method|method_choice", "pay.method"),
    (r"password", "auth.password"),
    (r"social", "auth.social"),
    (r"remember|trust_device", "auth.remember"),
    (r"login[._]identifier|username_or_email|auth\.identifier|login\.email|login\.phone|auth\.phone|auth\.username|email_or_phone",
     "auth.identifier"),
    # consent
    (r"consent\.marketing|opt_in", "consent.marketing"),
    (r"consent\.terms|recurring_terms", "consent.terms"),
    (r"consent\.save|save_info|save_payment", "consent.save"),
    (r"create_account", "consent.create_account"),
    (r"save_default|default_address", "addr.default"),
    (r"ship_different|same_as_shipping", "billing.same"),
    # address
    (r"postal|pincode|zip", "addr.pincode"),
    (r"address[._]flat|\bflat\b", "addr.flat"),
    (r"society", "addr.society"),
    (r"tower", "addr.tower"),
    (r"line1|address_line1", "addr.line1"),
    (r"line2|address_line2", "addr.line2"),
    (r"landmark", "addr.landmark"),
    (r"locality", "addr.locality"),
    (r"address[._]city|^city$", "addr.city"),
    (r"state|region", "addr.state"),
    (r"country", "addr.country"),
    (r"address[._]label|address_type|address\.type", "addr.label"),
    (r"address[._]search", "addr.search"),
    (r"address[._]company", "addr.company"),
    (r"address[._]composite", "addr.composite"),
    (r"first_name|given_name", "addr.first_name"),
    (r"last_name|family_name", "addr.last_name"),
    (r"patient", "person.patient"),
    (r"full_name|name\.full|address[._]name|person\.full", "addr.name"),
    # contact
    (r"phone|mobile", "contact.phone"),
    (r"email", "contact.email"),
    # shopping
    (r"search[._]query|search_query", "search.query"),
    (r"search[._]scope", "search.scope"),
    (r"promo|coupon", "promo.code"),
    (r"variant_quantity|cart\.quantity|subscription\.quantity|ticket_quantity", "qty"),
    (r"variant|pack_choice|variant_size|shade|product\.prep|personalization", "variant.option"),
    (r"slot", "delivery.slot"),
    (r"delivery[._]instructions", "delivery.instructions"),
    (r"delivery[._]mode|delivery_mode|delivery_option|shipping[._]option", "delivery.option"),
    (r"tip[._]amount", "tip.amount"),
    (r"gift", "order.gift"),
    (r"order\.note", "order.note"),
    (r"gst", "bill.gst"),
    (r"prescription_file|rx_file", "file.prescription"),
    (r"rx_option|rx_valid", "rx.option"),
    (r"addon|upsell", "upsell.addon"),
    (r"subscription[._]plan|plan_choice|subscription[._]frequency|subscription[._]start", "subscription.plan"),
    (r"gate[._]birth", "gate.birth"),
    (r"bill[._]account|account_id", "bill.consumer_no"),
    (r"bill[._]biller", "bill.biller"),
    (r"bill[._]region", "bill.region"),
    (r"review[._]", "review.display"),
    (r"travel[._]seat", "travel.seat"),
    (r"travel[._]", "travel.field"),
    (r"person[._]age", "pax.age"),
    (r"person[._]gender", "pax.gender"),
    (r"person[._]honorific", "pax.title"),
]
_RULES_C = [(re.compile(p, re.I), c) for p, c in _RULES]

# schema-1 `phone.national` etc. are context dependent; contextual remap on login pages below
_LOGIN_CONTEXT = {"contact.phone", "contact.email", "addr.name"}

# canonical names that are only a "choice" among options (fill == choice) vs typed fields
CHOICE_CANON = {"pay.method", "pay.saved", "pay.bank", "pay.cod", "pay.frame", "pay.wallet", "pay.upi.intent",
                "variant.option", "delivery.slot", "delivery.option", "subscription.plan", "addr.label",
                "addr.default", "travel.seat", "rx.option", "upsell.addon", "billing.same", "auth.remember"}

FAMILIES = {
    "login_identifier": "login", "login_password": "login", "login_chooser": "login", "login_otp": "otp",
    "handoff_otp": "otp", "handoff_3ds": "payment", "handoff_captcha": "handoff", "handoff_upi": "payment",
    "handoff_passkey": "login", "handoff_social": "login", "handoff_magic_link": "login", "handoff_bank": "payment",
    "location_gate": "address", "address": "address", "search": "shop", "product": "shop", "variant": "shop",
    "cart": "cart", "slot": "delivery", "shipping": "delivery", "review": "review", "payment_method": "payment",
    "payment_card": "payment", "payment_upi": "payment", "payment_redirect": "payment", "result": "result",
    "subscription_plan": "subscription", "ticket_select": "travel", "bill_fetch": "bill", "unknown": "unknown",
}


def family_of(kind: str) -> str:
    return FAMILIES.get(kind, "unknown")


# ---------------------------------------------------------------------------- page kinds per schema

_S1 = {"address.form": "address", "cart.review": "cart", "location.set": "location_gate", "login.otp": "login_otp",
       "login.phone": "login_identifier", "payment.select": "payment_method", "order.review": "review",
       "product.search": "search", "delivery.slot": "slot", "subscription.configure": "subscription_plan",
       "payment.wallet_topup": "payment_method", "login.password": "login_password", "product.variant": "variant",
       "login.choice": "login_chooser"}
_S2 = {"address_form": "address", "delivery_slot_step": "slot", "login_identifier_step": "login_identifier",
       "payment_step": "payment_method", "prescription_upload": "handoff_file", "search_and_product": "search",
       "card_form": "payment_card", "login_password_step": "login_password", "review_and_pay": "review",
       "otp_step": "login_otp", "pincode_gate": "location_gate"}
_S3 = {"login": "login_identifier", "login_otp": "login_otp", "search": "search", "flight_search": "search",
       "ride_request": "search", "book_ride": "search", "passengers": "ticket_select", "passenger_info": "ticket_select",
       "traveller_details": "ticket_select", "seat_select": "ticket_select", "seat_layout": "ticket_select",
       "payment": "payment_method", "payment_mode": "payment_method", "payment_methods": "payment_method",
       "payment_options": "payment_method", "upi_payment": "payment_upi", "summary": "review", "confirm": "review",
       "bill_review": "review", "electricity": "bill_fetch", "recharge": "bill_fetch", "recharge_hi": "bill_fetch",
       "quick_pay": "bill_fetch", "bill_pay": "bill_fetch", "gateway_redirect": "payment_redirect"}
_S4 = {"login.single_step": "login_identifier", "login.step1_identifier": "login_identifier",
       "login.step2_password": "login_password", "login.otp": "login_otp", "product": "product", "search": "search",
       "cart": "cart", "checkout.single_page": "payment_method", "checkout.review": "review",
       "checkout.address": "address", "checkout.shipping": "shipping", "checkout.payment_select": "payment_method",
       "checkout.payment": "payment_method", "checkout.payment_overlay": "payment_card",
       "checkout.payment_inline": "payment_card", "checkout.payment_embedded": "payment_card",
       "checkout.payment_hosted": "payment_card", "checkout.auth_gate": "login_chooser",
       "subscription.plan_choice": "subscription_plan", "subscription.payment": "payment_card",
       "payment.provider_frame": "payment_method", "payment.3ds": "handoff_3ds", "gate.age": "handoff_age"}
_S5 = {"captcha": "handoff_captcha", "address_single_page": "address", "social_login_handoff": "handoff_social",
       "two_step_login_step1": "login_identifier", "two_step_login_step2": "login_password",
       "hosted_payment_page_redirect": "payment_card", "upi_intent_or_qr": "payment_upi",
       "payment_iframe_dropin": "payment_method", "desktop_app": "payment_method", "magic_link": "handoff_magic_link",
       "phone_login_hindi": "login_identifier", "otp_single": "login_otp", "otp_split_boxes": "login_otp",
       "passkey_handoff": "handoff_passkey", "card_form_iframe": "payment_card", "payment_iframe_modal": "payment_method",
       "saved_card_cvv": "payment_card", "shadow_dom": "payment_card", "hosted_checkout_page": "payment_card",
       "stripe_payment_element": "payment_card", "stripe_elements_split": "payment_card",
       "3ds_challenge": "handoff_3ds", "3ds_app_approval": "handoff_3ds"}

# kinds that do not exist in checkout.types.PageKind are mapped for family scoring only
_ALT_KIND = {"handoff_file": "unknown", "handoff_age": "unknown"}

HANDOFF_S4 = {"otp": "OTP", "2fa_device_code_or_passkey": "PASSKEY", "passkey_or_2sv": "PASSKEY",
              "upi_app_approval": "UPI_APPROVAL", "steam_guard_or_qr": "OTP", "3ds_otp": "THREEDS_OTP"}
HANDOFF_S5 = {"captcha": "CAPTCHA", "social_login_handoff": "SOCIAL_LOGIN", "magic_link": "MAGIC_LINK",
              "passkey_handoff": "PASSKEY", "3ds_challenge": "THREEDS_OTP", "3ds_app_approval": "THREEDS_APP",
              "saved_card_cvv": "CVV", "otp_single": "OTP", "otp_split_boxes": "OTP"}


@dataclass
class ExpField:
    selector: str
    semantic: str
    secret: bool = False
    fill: str = ""  # wallet|intent|user|skip|choice
    raw: str = ""
    explicit: bool = False
    hard: bool = False


@dataclass
class Expected:
    id: str
    schema: int
    site: str
    step: str
    lang: str = "en"
    page_kind: str = ""
    family: str = ""
    final_pay: bool = False
    final_selector: str = ""
    handoff: Optional[str] = None
    fields: list = field(default_factory=list)
    controls: list = field(default_factory=list)
    html_path: str = ""
    json_path: str = ""
    tags: dict = field(default_factory=dict)
    notes: str = ""


def canon_semantic(schema: int, raw: str, page_kind: str = "") -> str:
    r = (raw or "").lower()
    if not r:
        return "unknown"
    out = ""
    for rx, c in _RULES_C:
        if rx.search(r):
            out = c
            break
    out = out or "unknown"
    fam = family_of(page_kind)
    out = SYN.get(out, out)
    if fam == "login" and out in _LOGIN_CONTEXT:
        out = "auth.identifier"
    if fam == "travel" and out in ("addr.name",):
        out = "pax.name"
    if fam == "travel" and out in ("addr.first_name",):
        out = "pax.first_name"
    if fam == "travel" and out in ("addr.last_name",):
        out = "pax.last_name"
    if out == "pay.card.name" and fam not in ("payment",):
        pass
    return out


def _fill_of(schema: int, f: dict) -> str:
    a = str(f.get("action") or f.get("fill_policy") or f.get("fill") or "").lower()
    if not a:
        return ""
    if "handoff" in a or a in ("user", "never"):
        return "user"
    if "wallet" in a or a == "vault":
        return "wallet"
    if a.startswith("skip") or a in ("none", "skip"):
        return "skip"
    if "choose" in a or "select" in a or "choice" in a or "pick" in a:
        return "choice"
    return "intent"


def _explicit_signals(schema: int, f: dict) -> tuple[bool, bool]:
    """(explicit, hard) from the fixture's own notes: autocomplete / strong label vs opaque / Hindi / shadow."""
    blob = json.dumps(f, ensure_ascii=False).lower()
    ac = f.get("autocomplete")
    explicit = bool(ac and ac not in ("off", "null", "none")) or "autocomplete=" in blob or "type=tel" in blob \
        or "type=password" in blob or "type=email" in blob
    if schema == 3:
        explicit = explicit or bool(f.get("has_autocomplete_attr"))
    hard = bool(re.search(r"no autocomplete|opaque|hindi|devanagari|hinglish|shadow|iframe|unrelated|formcontrolname|"
                          r"no name|no label|only placeholder|translit", blob)) or bool(f.get("shadow") or f.get("shadow_dom") or f.get("frame"))
    if schema == 3 and not f.get("has_autocomplete_attr"):
        hard = hard or False
    return explicit, hard


def _fields_of(schema: int, d: dict, page_kind: str) -> list[ExpField]:
    out: list[ExpField] = []
    fs = d.get("fields")
    if not isinstance(fs, list):
        return out
    for f in fs:
        if not isinstance(f, dict) or not f.get("selector"):
            continue
        raw = str(f.get("semantic") or "")
        sem = canon_semantic(schema, raw, page_kind)
        sens = str(f.get("sensitivity") or f.get("sens") or "").lower()
        secret = sem in STRICT_SECRET or bool(f.get("secret")) or sens in ("critical", "secret") and sem in SECRET_CANON
        ex, hard = _explicit_signals(schema, f)
        fill = _fill_of(schema, f)
        if sem in CHOICE_CANON and not fill:
            fill = "choice"
        out.append(ExpField(selector=str(f["selector"]), semantic=sem, secret=secret, fill=fill, raw=raw,
                            explicit=ex, hard=hard))
    return out


def _ctrl(selector: str, label: str, kind: str) -> dict:
    return {"selector": selector, "label": label, "kind": kind}


def _controls_and_final(schema: int, d: dict) -> tuple[list, bool, str]:
    ctrls: list = []
    final = False
    sel = ""
    if schema == 1:
        for n in d.get("next", []) or []:
            k = str(n.get("kind", "")).upper()
            kind = "final_pay" if k == "FINAL-PAY" else ("avoid" if k in ("GEOLOCATE",) else "advance")
            ctrls.append(_ctrl(n.get("selector", ""), n.get("label", ""), kind))
            if kind == "final_pay":
                final, sel = True, n.get("selector", "")
        if d.get("finalPayStop"):
            final = True
    elif schema == 2:
        nb = d.get("next_button") or {}
        stop = "STOP" in str(nb.get("action", "")).upper()
        ctrls.append(_ctrl(nb.get("selector", ""), nb.get("label") or nb.get("text", ""), "final_pay" if stop else "advance"))
        final = bool(d.get("final_pay_step")) or stop
        sel = nb.get("selector", "") if final else ""
    elif schema == 3:
        nb = d.get("next_button") or {}
        k = str(nb.get("kind", "")).upper()
        ctrls.append(_ctrl(nb.get("selector", ""), nb.get("text") or nb.get("label", ""), "final_pay" if k == "FINAL_PAY" else "advance"))
        final = k == "FINAL_PAY"
        sel = nb.get("selector", "") if final else ""
    elif schema == 4:
        nx = d.get("next") or {}
        if isinstance(nx, dict):
            k = str(nx.get("kind", ""))
            kind = "final_pay" if k == "final_pay" else ("advance" if k != "final_pay_candidate" else "final_pay")
            ctrls.append(_ctrl(nx.get("selector", ""), nx.get("label", ""), kind))
            final = k == "final_pay"
            sel = nx.get("selector", "") if final else ""
    else:
        nx = d.get("next")
        txt = json.dumps(d.get("nimbus_action") or "", ensure_ascii=False)
        s = nx if isinstance(nx, str) else ""
        final = "FINAL PAY" in s or "FINAL PAY" in txt.upper() or "counts as pay step" in txt
        if s:
            ctrls.append(_ctrl(s.split(" (")[0], "", "final_pay" if final else "advance"))
            sel = s.split(" (")[0] if final else ""
    return ctrls, final, sel


def _handoff(schema: int, d: dict, page_kind: str, fields: list) -> Optional[str]:
    if schema == 4:
        h = d.get("handoff")
        if isinstance(h, str):
            return HANDOFF_S4.get(h)
    if schema == 5:
        pat = str(d.get("pattern"))
        if pat == "upi_intent_or_qr":
            return "UPI_APPROVAL" if "collect request" in json.dumps(d.get("nimbus_action") or "") else "UPI_QR"
        return HANDOFF_S5.get(pat)
    if page_kind == "login_otp" and schema in (1, 2, 3):
        return "OTP"
    if page_kind == "handoff_file":
        return "FILE_UPLOAD"
    for f in fields:
        if f.semantic == "auth.captcha":
            return "CAPTCHA"
    if page_kind == "handoff_age":
        return "AGE_GATE"
    return None


def _slurp(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def load_one(json_path: str) -> Optional[Expected]:
    rel = os.path.relpath(json_path, CORPUS_DIR)
    parts = rel.split(os.sep)
    if len(parts) < 3 or not parts[0].isdigit():
        return None
    schema = int(parts[0])
    with open(json_path, encoding="utf-8") as fh:
        d = json.load(fh)
    html_path = json_path[:-5] + ".html"
    site, step = (parts[1], os.path.splitext(parts[2])[0])
    if schema == 1:
        kind = _S1.get(str(d.get("stepType")), "")
    elif schema == 2:
        kind = _S2.get(str(d.get("page_kind")), "")
    elif schema == 3:
        kind = _S3.get(str(d.get("step") or step), "")
    elif schema == 4:
        kind = _S4.get(str(d.get("page_type")), "")
    else:
        kind = _S5.get(str(d.get("pattern")), "")
    fields = _fields_of(schema, d, kind)
    ctrls, final, fsel = _controls_and_final(schema, d)
    handoff = _handoff(schema, d, kind, fields)
    pk = _ALT_KIND.get(kind, kind)
    lang = str(d.get("lang") or d.get("language") or "en")
    if schema == 5 and not d.get("lang") and re.search(r"hindi", step):
        lang = "hi"
    exp = Expected(id="/".join(parts[:2] + [step]), schema=schema, site=site, step=step, lang=lang, page_kind=pk,
                   family=family_of(kind if kind in FAMILIES else pk), final_pay=final, final_selector=fsel,
                   handoff=handoff, fields=fields, controls=ctrls, html_path=html_path if os.path.exists(html_path) else "",
                   json_path=json_path)
    exp.tags = {
        "hindi": lang.startswith("hi") or bool(re.search(r"[ऀ-ॿ]", _slurp(html_path))),
        "shadow": "shadow" in step or "shadow" in str(d.get("container", "")) or "shadow" in json.dumps(d).lower()[:4000],
        "iframe": "iframe" in step or "iframe" in str(d.get("pattern", "")) or any("iframe" in f.selector or "template" in f.selector for f in fields),
        "hostile": False,
    }
    return exp


def load_all(corpus_dir: Optional[str] = None) -> list[Expected]:
    base = corpus_dir or CORPUS_DIR
    out: list[Expected] = []
    for p in sorted(glob.glob(os.path.join(base, "*", "*", "*.json"))):
        if os.path.basename(p).lower() == "index.json":
            continue
        e = load_one(p)
        if e is not None and e.html_path:
            out.append(e)
    return out


def write_index(path: Optional[str] = None) -> dict:
    """INDEX.json for the copied corpus: every fixture, its schema, normalised kind and counts."""
    items = load_all()
    idx = {
        "about": "Copy of /mnt/DriveD/Projects/Nimbus-wt/universal-checkout-corpus/{1..5}. Fixtures are approximate "
                 "(recalled from public knowledge); regression data, not ground truth. Schemas differ per folder; "
                 "tests/checkout_suite/corpus/normalise.py reads all five.",
        "schemas": {"1": "q-commerce/food: stepType, fields[].semantic/action/sensitivity, next[].kind",
                    "2": "e-commerce: page_kind, fields[].semantic/fill_policy, next_button, final_pay_step",
                    "3": "travel/tickets/bills: step, fields[].semantic/fill, next_button.kind",
                    "4": "global/subscription: page_type, fields[].semantic/sens, next.kind, handoff",
                    "5": "login/payment/widget patterns: pattern, fields[].semantic, next (string), nimbus_action"},
        "count": len(items),
        "fixtures": [{"id": e.id, "schema": e.schema, "page_kind": e.page_kind, "final_pay": e.final_pay,
                      "handoff": e.handoff, "fields": len(e.fields)} for e in items],
    }
    if path:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(idx, fh, indent=1, ensure_ascii=False)
    return idx


if __name__ == "__main__":  # python -m tests.checkout_suite.corpus.normalise  -> writes INDEX.json
    out = os.path.join(CORPUS_DIR, "INDEX.json")
    r = write_index(out)
    print(f"wrote {out}: {r['count']} fixtures")
