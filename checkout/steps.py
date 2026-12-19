"""Page-kind detection from multi-signal evidence.

``detect_page(graph, classified)`` scores every PageKind from field semantics, choice groups,
button categories, headings/title phrases, URL path tokens, frame origins and totals. No single
label ever decides a kind; every score carries its evidence list.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Iterable, Optional
from urllib.parse import urlsplit

from . import lexicon as lx
from .classify import classify_graph
from .types import Classified, FormGraph, HandoffKind, Node, PageGuess, PageKind

_PW = ("auth.password",)
_CARD = ("pay.card.number", "pay.card.cvv", "pay.card.expiry", "pay.card.expiry_month", "pay.card.expiry_year")
_ADDR_CORE = ("addr.line1", "addr.line2", "addr.flat", "addr.society", "addr.tower", "addr.landmark", "addr.city",
              "addr.state", "addr.pincode")

_PASSKEY_WAIT = tuple(lx.tokenize(s) for s in (
    "touch your security key|use your security key|verifying your passkey|waiting for passkey|"
    "follow the prompts|scan your fingerprint|look at your camera|use your fingerprint|use your face|"
    "पासकी की प्रतीक्षा|अपनी सुरक्षा कुंजी|passkey ka intezaar").split("|"))
_SOCIAL_WAIT = tuple(lx.tokenize(s) for s in (
    "continue in the popup|complete sign in in the popup|sign in in the new window|complete the sign in in the new window|"
    "continue in the new window|popup window|new window to continue|पॉपअप में जारी रखें|नई विंडो में").split("|"))
_MAGIC_WAIT = tuple(lx.tokenize(s) for s in (
    "check your email|we sent you a link|we ve sent you a link|click the link in the email|click the link we sent|"
    "magic link sent|link has been sent|sign in link sent|check your inbox|अपना ईमेल जांचें|लिंक भेज दिया गया|"
    "ईमेल पर लिंक भेजा").split("|"))
_ACCOUNT_CREATE = tuple(lx.tokenize(s) for s in (
    "create account|create your account|sign up|register|new customer|नया खाता|खाता बनाएं|रजिस्टर").split("|"))
_SUCCESS_STRONG = tuple(lx.tokenize(s) for s in (
    "order placed|order confirmed|payment successful|booking confirmed|thank you for your order|"
    "your order has been placed|transaction successful|order is confirmed|payment received").split("|"))


def _has_phrase(tokens: tuple[str, ...], phrases) -> bool:
    for p in phrases:
        L = len(p)
        if L and any(tokens[i:i + L] == p for i in range(len(tokens) - L + 1)):
            return True
    return False


class _Acc:
    def __init__(self) -> None:
        self.score: dict[PageKind, float] = defaultdict(float)
        self.ev: dict[PageKind, list[str]] = defaultdict(list)

    def add(self, kind: PageKind, amount: float, why: str) -> None:
        if amount <= 0:
            return
        # noisy-or so independent signals accumulate without exceeding 1
        s = self.score[kind]
        self.score[kind] = 1.0 - (1.0 - s) * (1.0 - min(0.97, amount))
        self.ev[kind].append(why)

    def penalise(self, kind: PageKind, factor: float, why: str) -> None:
        if kind in self.score:
            self.score[kind] *= factor
            self.ev[kind].append(why)


def _host(origin: str) -> str:
    try:
        return (urlsplit(origin).hostname or origin or "").lower()
    except ValueError:
        return (origin or "").lower()


def _label(n: Node) -> str:
    return n.text or n.aria or n.label or n.title or n.placeholder or n.name or ""


def _is_button(n: Node) -> bool:
    if n.kind == "button":
        return True
    t = (n.input_type or "").lower()
    return (n.role in ("button", "link", "menuitem") or n.tag in ("button", "a")
            or t in ("button", "submit", "image")) and n.kind not in ("field", "choice", "text") or \
        (n.kind == "field" and t in ("submit", "button", "image"))


def _selected(n: Node) -> bool:
    if n.checked or n.selected:
        return True
    for k in ("aria_checked", "aria_pressed", "aria_selected", "checked"):
        if n.attr(k).lower() == "true":
            return True
    return False


def _groups(classified: list[Classified]) -> dict[str, list[Classified]]:
    out: dict[str, list[Classified]] = defaultdict(list)
    for c in classified:
        if c.group_id:
            out[c.group_id].append(c)
    return out


def detect_page(graph: FormGraph, classified: Optional[Iterable[Classified]] = None) -> PageGuess:
    cl = list(classified) if classified is not None else list(classify_graph(graph))
    vis = [c for c in cl if c.node.visible and c.semantic.confidence >= 0.45]
    sem_count: dict[str, int] = defaultdict(int)
    leads: list[Classified] = []
    for c in vis:
        if c.group_lead:
            sem_count[c.semantic.name] += 1
            leads.append(c)
    present = set(sem_count)
    n_addr = sum(sem_count.get(n, 0) for n in _ADDR_CORE)

    def has(*names: str) -> bool:
        return any(n in present for n in names)

    page_toks_parts = [graph.title]
    headings: list[str] = []
    for n in graph.nodes:
        if n.kind == "text" and (n.text or n.label) and n.visible:
            t = n.text or n.label
            headings.append(t)
            page_toks_parts.append(t)
    all_text = " ".join(page_toks_parts)[:6000]
    toks = lx.tokenize(all_text)
    url_toks = lx.tokenize((graph.url_path or "").replace("/", " ").replace("-", " ").replace(".", " "))
    hits = {m.key for m in lx.match_page(toks)}
    host = _host(graph.url_origin)
    url_kinds = {k for k, vals in lx.URL_TOKEN_KINDS.items() if any(t in vals for t in url_toks)}

    buttons = [n for n in graph.nodes if _is_button(n) and n.visible]
    btn_cats: dict[str, int] = defaultdict(int)
    btn_amount = False
    for b in buttons:
        sc = lx.button_scores(_label(b))
        for cat, v in sc.items():
            if v >= 0.7:
                btn_cats[cat] += 1
        if lx.has_amount(_label(b)):
            btn_amount = True
    totals = [n for n in graph.nodes if n.kind == "total"]
    captchas = [n for n in graph.nodes if n.kind == "captcha"] + [c.node for c in vis if c.semantic.name in ("captcha", "auth.captcha_answer")]
    frames_psp = [f for f in (list(graph.frames) + [c.node.frame_origin for c in cl]) if f and
                  any(t in f.lower() for t in lx.PSP_HOST_TOKENS)]
    n_fields = len(leads)
    bank_host = any(t in host for t in lx.BANK_HOST_TOKENS) and not any(t in host for t in lx.PSP_HOST_TOKENS)
    groups = _groups(vis)

    acc = _Acc()
    K = PageKind

    # -- login family ---------------------------------------------------------
    otp_fields = [c for c in leads if c.semantic.name == "auth.otp"]
    if otp_fields:
        acc.add(K.login_otp, 0.62, "otp field")
        if any(c.group_nids and len(c.group_nids) > 1 for c in otp_fields):
            acc.add(K.login_otp, 0.15, "otp box group")
    if "otp_page" in hits:
        acc.add(K.login_otp, 0.28, "otp words")
    if "otp" in url_kinds:
        acc.add(K.login_otp, 0.1, "otp url")
    if has("auth.password") and not has("auth.password_new"):
        acc.add(K.login_password, 0.7, "password field")
        if "login_words" in hits or "login" in url_kinds:
            acc.add(K.login_password, 0.2, "login words/url")
    if has("auth.identifier", "auth.username") and not has("auth.password"):
        acc.add(K.login_identifier, 0.6, "identifier field")
        if "login_words" in hits or "login" in url_kinds:
            acc.add(K.login_identifier, 0.25, "login words/url")
        if n_fields <= 3:
            acc.add(K.login_identifier, 0.1, "few fields")
    elif n_fields == 1 and has("contact.phone", "contact.email") and n_addr == 0 and not has(*_CARD):
        acc.add(K.login_identifier, 0.45, "lone phone/email field (sign-in style)")
    handoff_btn = {c: btn_cats.get(c, 0) for c in ("handoff_social", "handoff_passkey", "handoff_magic")}
    n_handoff_btn = sum(handoff_btn.values())
    if n_handoff_btn >= 2 and not has("auth.password", "auth.identifier", "auth.username", "auth.otp"):
        acc.add(K.login_chooser, 0.7, f"{n_handoff_btn} sign-in method buttons")
        if "login_words" in hits or "login" in url_kinds:
            acc.add(K.login_chooser, 0.15, "login words/url")
    elif n_handoff_btn >= 1 and ("login_words" in hits or "login" in url_kinds) and not has(
            "auth.password", "auth.identifier", "auth.username", "auth.otp") and n_fields == 0:
        acc.add(K.login_chooser, 0.5, "sign-in method button + login words")

    # a sign-in widget living in a frame we cannot read (cross-origin / closed shadow): frame title, name or src says sign-in
    _frames_login = [f for f in graph.nodes if f.kind == "frame" and re.search(
        r"\b(sign in|signin|log in|login|sso|oauth|authorize|identity|account sign|accounts?)\b",
        " ".join(lx.tokenize(f.title + " " + f.name + " " + f.ident + " " + f.attr("src")))) and not re.search(
        r"\b(card|payment|checkout|recaptcha|captcha|challenge|3ds)\b",
        " ".join(lx.tokenize(f.title + " " + f.name + " " + f.ident)))]
    if _frames_login and not n_fields and not captchas:
        acc.add(K.login_identifier, 0.5, "sign-in frame, contents unreadable")
        if "login_words" in hits:
            acc.add(K.login_identifier, 0.1, "login words")

    # account creation pages are avoided, not driven
    creating = has("auth.password_new") or ("consent.create_account" in present)
    if creating and (_has_phrase(toks, _ACCOUNT_CREATE) or has("auth.password_new")):
        acc.add(K.unknown, 0.7, "account-creation form (not driven)")

    # -- handoff pages ----------------------------------------------------------
    if "threeds_words" in hits:
        acc.add(K.handoff_3ds, 0.55, "3-DS / bank-auth words")
        if otp_fields:
            acc.penalise(K.login_otp, 0.5, "otp on 3-DS page")
            acc.add(K.handoff_3ds, 0.15, "otp field on bank-auth page")
    if bank_host:
        acc.add(K.handoff_bank, 0.35, "bank-like host")
        acc.add(K.handoff_3ds, 0.15 if otp_fields or "threeds_words" in hits else 0.0, "bank-like host + otp")
        if has("auth.password", "auth.username", "auth.identifier"):
            acc.add(K.handoff_bank, 0.4, "login form on bank host")
    if "bank" in url_kinds:
        acc.add(K.handoff_3ds, 0.2, "3ds url")
    if "upi_wait_words" in hits and not has("pay.upi.vpa", "pay.card.number"):
        acc.add(K.handoff_upi, 0.65, "upi wait/qr words")
    if _has_phrase(toks, _PASSKEY_WAIT) and n_fields <= 1:
        acc.add(K.handoff_passkey, 0.7, "passkey wait words")
    if _has_phrase(toks, _SOCIAL_WAIT) and n_fields == 0:
        acc.add(K.handoff_social, 0.65, "social popup wait words")
    if _has_phrase(toks, _MAGIC_WAIT) and not has("auth.password"):
        acc.add(K.handoff_magic_link, 0.65, "magic-link wait words")
    if "redirect_words" in hits and n_fields == 0:
        acc.add(K.payment_redirect, 0.7, "redirect words")
    if captchas:
        non_captcha_fields = [c for c in leads if c.semantic.name not in ("captcha", "auth.captcha_answer")]
        base = 0.8 if not non_captcha_fields else 0.4
        acc.add(K.handoff_captcha, base, f"captcha node ({len(captchas)})")

    # -- shopping family ------------------------------------------------------
    n_addr = sum(sem_count.get(n, 0) for n in _ADDR_CORE)
    contact_n = sum(sem_count.get(n, 0) for n in ("contact.name", "contact.phone", "contact.first_name"))
    if n_addr >= 2:
        acc.add(K.address, min(0.85, 0.5 + 0.1 * (n_addr - 1)), f"{n_addr} address fields")
        if contact_n:
            acc.add(K.address, 0.08, "contact fields beside address")
    if "address_words" in hits:
        acc.add(K.address, 0.2, "address words")
    if "address" in url_kinds:
        acc.add(K.address, 0.15, "address url")
    if n_addr <= 1 and has("addr.pincode", "addr.search") and n_fields <= 3 and (
            not has("search.query") or "location_words" in hits):
        acc.add(K.location_gate, 0.55, "lone location/pincode field")
        if "location_words" in hits:
            acc.add(K.location_gate, 0.3, "location words")
        if "location" in url_kinds:
            acc.add(K.location_gate, 0.1, "location url")
    elif "location_words" in hits and n_fields <= 2 and n_addr <= 1:
        acc.add(K.location_gate, 0.45, "location words")

    # choice groups
    def groups_with(name: str) -> list[list[Classified]]:
        return [m for m in groups.values() if m and m[0].semantic.name == name]

    method_groups = groups_with("pay.method")
    slot_groups = groups_with("slot.choice")
    ship_groups = groups_with("shipping.option")
    plan_groups = groups_with("plan.choice")
    variant_groups = [m for m in groups.values() if m and m[0].semantic.name.startswith("variant.")]
    sel_method = any(_selected(c.node) for g in method_groups for c in g)
    card_vis = has(*_CARD)
    upi_vis = has("pay.upi.vpa")
    payment_form_early = card_vis or upi_vis or bool(method_groups)
    if card_vis:
        w = 0.5 * bool(has("pay.card.number")) + 0.2 * bool(has("pay.card.cvv")) + 0.15 * bool(
            has("pay.card.expiry", "pay.card.expiry_month"))
        acc.add(K.payment_card, 0.45 + w if has("pay.card.number") else 0.35 + w, "card fields")
        if frames_psp:
            acc.add(K.payment_card, 0.1, "PSP frame")
    if upi_vis:
        acc.add(K.payment_upi, 0.72, "upi id field")
        if "upi_wait_words" in hits:
            acc.penalise(K.payment_upi, 0.6, "upi wait words")
    if method_groups or has("pay.method"):
        acc.add(K.payment_method, 0.62, "payment method choices")
        if card_vis or upi_vis:
            if sel_method:
                acc.penalise(K.payment_method, 0.6, "method selected, its form is open")
            else:
                acc.add(K.payment_method, 0.25, "several payment forms, no selection")
    if "payment_words" in hits:
        for k in (K.payment_method, K.payment_card, K.payment_upi):
            acc.add(k, 0.12, "payment words")
    # card form living in a frame we could not read (iframe/closed shadow): frame title/origin + card words
    frame_nodes = [n for n in graph.nodes if n.kind == "frame"]
    challenge_frame = any(set(lx.tokenize(f.title + " " + f.name + " " + f.ident)) & {"3ds", "challenge", "authentication",
                          "authenticate", "acs", "3d"} for f in frame_nodes)
    frame_card = (any(re.search(r"card|payment|secure|pay", " ".join(lx.tokenize(f.title + " " + f.name + " " + f.ident)))
                      for f in frame_nodes) or bool(frames_psp)) and not challenge_frame
    if challenge_frame:
        acc.add(K.handoff_3ds, 0.6, "3-DS challenge frame")
    if "card_words" in hits and not card_vis and (frame_card or not n_fields):
        acc.add(K.payment_card, 0.45, "card words + payment frame/no fields")
    elif frame_card and not payment_form_early and frame_nodes and not captchas and "result" not in hits:
        acc.add(K.payment_method, 0.4, "payment-looking frame, contents unreadable")
    opt_text = sum(1 for n in graph.nodes if n.kind in ("text", "button") and n.visible and
                   (lambda t: bool(t) and (t in lx.PAYMENT_OPTION_WORDS or any(
                       " ".join(t[:k]) in lx.PAYMENT_OPTION_WORDS for k in (1, 2, 3))))(lx.tokenize(n.text)[:4]))
    guest_btn = any(re.search(r"\b(guest|sign in|log in|login|register|create account)\b", " ".join(lx.tokenize(_label(b))))
                    for b in buttons)
    if guest_btn and any("guest" in lx.tokenize(_label(b)) for b in buttons) and not has("auth.password"):
        acc.add(K.login_chooser, 0.55, "sign-in vs guest choice")
    if opt_text >= 2 and not payment_form_early and not guest_btn:
        acc.add(K.payment_method, 0.5, f"{opt_text} payment-option entries")
    if "payment" in url_kinds:
        for k in (K.payment_method, K.payment_card, K.payment_upi):
            acc.add(k, 0.1, "payment url")
    if has("pay.bank") or btn_cats.get("handoff_netbank"):
        acc.add(K.payment_method, 0.15, "bank/netbanking choice")
    if slot_groups:
        acc.add(K.slot, 0.7, "slot choices")
    if has("slot.choice") and not slot_groups:
        acc.add(K.slot, 0.55, "slot field")
    if "slot_words" in hits:
        acc.add(K.slot, 0.2, "slot words")
    if "slot" in url_kinds:
        acc.add(K.slot, 0.1, "slot url")
    if ship_groups or has("shipping.option"):
        acc.add(K.shipping, 0.7 if ship_groups else 0.55, "shipping choices")
    if "shipping_words" in hits:
        acc.add(K.shipping, 0.2, "shipping words")

    pay_btn = btn_cats.get("pay", 0) + btn_cats.get("dispatch", 0)
    payment_form = card_vis or upi_vis or bool(method_groups)
    if "review_words" in hits:
        acc.add(K.review, 0.38, "review words")
    if pay_btn and not payment_form:
        acc.add(K.review, 0.3, "pay-like button, no payment form")
        if totals:
            acc.add(K.review, 0.15, "totals")
    if btn_amount and not payment_form:
        acc.add(K.review, 0.08, "amount on button")
    if "review" in url_kinds:
        acc.add(K.review, 0.15, "review url")
    if pay_btn and payment_form:
        for k in (K.payment_method, K.payment_card, K.payment_upi):
            acc.add(k, 0.12, "pay-like button on payment form")

    # cart
    if "cart_words" in hits:
        acc.add(K.cart, 0.32, "cart words")
    if "cart" in url_kinds:
        acc.add(K.cart, 0.25, "cart url")
    if has("qty"):
        acc.add(K.cart, 0.2, "quantity controls")
    if totals:
        acc.add(K.cart, 0.12, "totals")
    if btn_cats.get("advance") and any(
            re.search(r"\b(checkout|check out|proceed)\b", " ".join(lx.tokenize(_label(b)))) for b in buttons):
        acc.add(K.cart, 0.2, "checkout button")
    if payment_form or n_addr >= 2:
        acc.penalise(K.cart, 0.5, "form fields present")

    # product / variant / search
    add_btn = [b for b in buttons if re.search(r"\badd (\w+ )?to (cart|bag|basket|trolley|order)\b|कार्ट में जोड़ें|\bbuy now\b|\bi want this\b|\bbuy this\b|\bget it now\b|अभी खरीदें",
                                               " ".join(lx.tokenize(_label(b))))]
    if "product_words" in hits:
        acc.add(K.product, 0.4, "product words")
    if len(add_btn) == 1 or (add_btn and len(add_btn) <= 2):
        acc.add(K.product, 0.38, "single add-to-cart")
    if "product" in url_kinds:
        acc.add(K.product, 0.15, "product url")
    if variant_groups or has("variant.size", "variant.color", "variant.option"):
        unsel = [g for g in variant_groups if not any(_selected(c.node) for c in g)]
        if unsel or (has("variant.size", "variant.color", "variant.option") and not variant_groups):
            acc.add(K.variant, 0.5, "variant choices without selection")
            if "product_words" in hits or add_btn:
                acc.add(K.variant, 0.18, "product context")
            acc.add(K.product, 0.05, "variants")
        else:
            acc.add(K.product, 0.15, "variants selected")
    if has("search.query"):
        acc.add(K.search, 0.45, "search field")
        if "search" in url_kinds:
            acc.add(K.search, 0.3, "search url")
        if len(add_btn) >= 3 or btn_cats.get("advance", 0) >= 4:
            acc.add(K.search, 0.2, "many result cards")
        if n_fields == 1 and not buttons:
            acc.add(K.search, 0.1, "only a search box")
    elif "search" in url_kinds and len(add_btn) >= 3:
        acc.add(K.search, 0.45, "search url + result cards")

    # results / terminal
    if "result" in hits:
        acc.add(K.result, 0.62, "result words")
        if has("auth.identifier", "auth.password", "auth.username"):
            acc.penalise(K.result, 0.4, "login field present")
        if _has_phrase(toks, _SUCCESS_STRONG):
            acc.add(K.result, 0.2, "strong success words")
        if payment_form or n_fields > 4:
            acc.penalise(K.result, 0.6, "form still present")
    if "result" in url_kinds:
        acc.add(K.result, 0.22, "result url")

    # other services
    if "subscription_words" in hits or plan_groups or has("plan.choice"):
        acc.add(K.subscription_plan, 0.45 if plan_groups or has("plan.choice") else 0.35, "plans")
        if "subscription_words" in hits:
            acc.add(K.subscription_plan, 0.2, "subscription words")
        if "plans" in url_kinds:
            acc.add(K.subscription_plan, 0.15, "plans url")
        if payment_form:
            acc.penalise(K.subscription_plan, 0.6, "payment form present")
    pax = sum(sem_count.get(n, 0) for n in ("pax.name", "pax.age", "pax.gender", "pax.id", "pax.count"))
    seat_choice = bool(groups_with("pax.seat")) or has("pax.seat")
    if pax:
        acc.add(K.ticket_select, 0.5 + min(0.2, 0.05 * pax), f"{pax} passenger fields")
    if "ticket_words" in hits:
        acc.add(K.ticket_select, 0.35, "ticket words")
    if seat_choice:
        acc.add(K.ticket_select, 0.3, "seat choices")
    if "ticket" in url_kinds:
        acc.add(K.ticket_select, 0.1, "ticket url")
    if has("travel.origin", "travel.destination") and has("travel.date"):
        acc.add(K.ticket_select, 0.4, "travel search form")
    bill_f = has("bill.consumer_no", "bill.biller")
    if bill_f:
        acc.add(K.bill_fetch, 0.65, "bill account/biller field")
        if "bill_words" in hits:
            acc.add(K.bill_fetch, 0.25, "bill words")
        if "bill" in url_kinds:
            acc.add(K.bill_fetch, 0.15, "bill url")
    elif "bill_words" in hits and has("pay.amount", "contact.phone"):
        acc.add(K.bill_fetch, 0.5, "bill words + amount/phone field")
        if "bill" in url_kinds:
            acc.add(K.bill_fetch, 0.15, "bill url")

    # unknown baseline
    acc.add(K.unknown, 0.22, "baseline")

    # a login page with a captcha stays a login page (captcha is a flagged handoff), unless captcha dominates
    ranked = sorted(acc.score.items(), key=lambda kv: -kv[1])
    top_kind, top = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if captchas and top_kind != K.handoff_captcha:
        # keep the primary kind but expose the handoff
        pass
    # confidence: score, discounted by closeness of the runner-up
    conf = top
    if second > 0.0 and top - second < 0.1:
        conf *= 0.85
    if top_kind == K.unknown:
        conf = min(conf, 0.5)
    handoff = _handoff_for(top_kind, captchas, otp_fields, hits, graph, has)
    runners = tuple((k, round(v, 3)) for k, v in ranked[1:4] if v > 0.0)
    return PageGuess(kind=top_kind, confidence=round(min(0.98, conf), 3),
                     evidence=tuple(acc.ev.get(top_kind, ()))[:6], runners_up=runners, handoff=handoff)


def _handoff_for(kind: PageKind, captchas, otp_fields, hits, graph, has) -> Optional[HandoffKind]:
    K = PageKind
    if kind == K.handoff_captcha or captchas:
        return HandoffKind.CAPTCHA
    return {
        K.login_otp: HandoffKind.OTP, K.handoff_otp: HandoffKind.OTP,
        K.handoff_3ds: HandoffKind.THREEDS_OTP if otp_fields else HandoffKind.THREEDS_APP,
        K.handoff_upi: HandoffKind.UPI_QR if "qr" in " ".join(lx.tokenize(graph.title)) else HandoffKind.UPI_APPROVAL,
        K.handoff_passkey: HandoffKind.PASSKEY, K.handoff_social: HandoffKind.SOCIAL_LOGIN,
        K.handoff_magic_link: HandoffKind.MAGIC_LINK, K.handoff_bank: HandoffKind.BANK_PAGE,
        K.payment_redirect: HandoffKind.BANK_PAGE,
    }.get(kind)


# Expected next kinds, used by the machine's resume detector (graph changed to expected next kind)
EXPECTED_AFTER_HANDOFF: dict[HandoffKind, tuple[PageKind, ...]] = {
    HandoffKind.OTP: (PageKind.login_password, PageKind.search, PageKind.product, PageKind.cart, PageKind.address,
                      PageKind.review, PageKind.payment_method, PageKind.result, PageKind.unknown),
    HandoffKind.THREEDS_OTP: (PageKind.result, PageKind.payment_redirect, PageKind.unknown),
    HandoffKind.THREEDS_APP: (PageKind.result, PageKind.payment_redirect, PageKind.unknown),
    HandoffKind.UPI_APPROVAL: (PageKind.result, PageKind.payment_redirect),
    HandoffKind.UPI_QR: (PageKind.result,),
}
