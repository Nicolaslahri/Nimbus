"""Control classification: advance / final_pay / dispatch / handoff / avoid / other.

The final pay control is the *last advance before external authorisation or order creation*, decided by
page context (a payment step, a pay-like control on a form with payment fields, an amount on the
primary action), never by button text alone. Dispatch actions (book ride, send UPI request, add money,
start trial, subscribe) are FINAL. Pay buttons may be div/span/a/input[type=button]; anything the
observer marks as clickable counts. Ambiguity is resolved toward stopping (final) rather than clicking.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from . import lexicon as lx
from .classify import classify_graph
from .steps import detect_page
from .types import (AVOID_KINDS, Classified, Control, FormGraph, HandoffKind, Node, PageGuess, PageKind)

PAYMENT_KINDS = frozenset({PageKind.payment_method, PageKind.payment_card, PageKind.payment_upi, PageKind.review})
NON_FINAL_KINDS = frozenset({
    PageKind.login_identifier, PageKind.login_password, PageKind.login_otp, PageKind.login_chooser,
    PageKind.search, PageKind.product, PageKind.variant, PageKind.cart, PageKind.location_gate, PageKind.slot,
    PageKind.shipping, PageKind.ticket_select, PageKind.result,
})

_AVOID_CATS = {
    "destructive": "destructive", "account_creation": "account_creation", "backward": "backward",
    "promo_apply": "promo_apply", "upsell": "upsell", "marketing_optin": "marketing_optin", "skip_cart": "skip_cart",
}
_HANDOFF_CATS = {
    "handoff_social": HandoffKind.SOCIAL_LOGIN, "handoff_passkey": HandoffKind.PASSKEY,
    "handoff_magic": HandoffKind.MAGIC_LINK, "handoff_upi": HandoffKind.UPI_APPROVAL,
    "handoff_qr": HandoffKind.UPI_QR, "handoff_netbank": HandoffKind.NETBANKING,
}
# priority when two categories score within a hair of each other
_CAT_PRIORITY = ("handoff_social", "handoff_passkey", "handoff_magic", "handoff_qr", "handoff_upi", "handoff_netbank",
                 "destructive", "account_creation", "backward", "promo_apply", "upsell", "marketing_optin",
                 "skip_cart", "expander", "dispatch", "pay", "otp_send", "advance")

# dispatch phrases that are final on any non-login page (real-world side effects)
_STRONG_DISPATCH = tuple(lx.tokenize(s) for s in (
    "book ride|book a ride|request ride|request uber|confirm ride|confirm pickup|choose driver|send upi request|"
    "send payment request|collect request|add money|add funds|add cash|add to wallet|add money to wallet|"
    "start free trial|start trial|start my trial|start membership|start subscription|confirm booking|book cab|"
    "book a cab|book taxi|confirm uber|confirm auto|confirm cab|request cab|request auto|"
    "top up now|top up wallet|load wallet|recharge now|recharge wallet|place bid|"
    "राइड बुक करें|पैसे जोड़ें|ट्रायल शुरू करें|रिचार्ज करें|वॉलेट में पैसे जोड़ें").split("|"))
_MARKETING_WORDS = frozenset("newsletter offers offer updates deals mailing news promotions alerts notifications "
                             "न्यूज़लेटर ऑफर अपडेट".split())
_SUBMIT_GENERIC = frozenset("continue next proceed submit confirm done ok okay verify go pay complete finish "
                            "आगे जारी सबमिट पुष्टि".split())
# order-creating phrases are final wherever they appear (a cart page with "Place order" is a one-page checkout)
_ORDER_GENERIC = frozenset("confirm submit done finish complete checkout ok okay place".split())
_REVIEW_FINAL_WORDS = frozenset("confirm submit done finish complete checkout ok okay".split())
_FORCE_STOP_PAY = tuple(lx.tokenize(s) for s in (
    "pay now|pay securely|place order|place your order|complete purchase|complete order|complete payment|"
    "confirm and pay|confirm order|confirm payment|make payment|submit order|submit payment|pay and place order|"
    "भुगतान करें|ऑर्डर करें|ऑर्डर दें|अभी भुगतान करें").split("|"))


def control_label(n: Node) -> str:
    """Visible text first (value attributes of input buttons land in .text), then accessible names."""
    for s in (n.text, n.aria, n.label, n.title, n.placeholder):
        if s and s.strip():
            return s.strip()
    for s in (n.name, n.ident, n.attr("data-testid"), n.attr("data-test"), n.attr("data-qa"), n.attr("data-cy"),
              n.attr("class")):
        if s and s.strip():
            return s.strip()
    return ""


def is_clickable(n: Node) -> bool:
    t = (n.input_type or "").lower()
    if n.kind == "button":
        return True
    if n.kind in ("text", "total", "frame", "captcha", "file"):
        return False
    if n.kind == "field" and t in ("submit", "button", "image"):
        return True
    if n.kind == "choice":
        return False
    return n.role in ("button", "link", "menuitem") or n.tag in ("button", "a")


def _has_phrase(tokens: tuple[str, ...], phrases) -> bool:
    for p in phrases:
        L = len(p)
        if L and any(tokens[i:i + L] == p for i in range(len(tokens) - L + 1)):
            return True
    return False


def _best_cat(scores: dict[str, float]) -> tuple[str, float]:
    if not scores:
        return "", 0.0
    top = max(scores.values())
    for cat in _CAT_PRIORITY:
        if cat in scores and scores[cat] >= top - 0.08:
            return cat, scores[cat]
    cat = max(scores, key=scores.get)
    return cat, scores[cat]


def _is_submit(n: Node) -> bool:
    return (n.input_type or "").lower() == "submit" or n.attr("type").lower() == "submit"


def classify_controls(graph: FormGraph, classified: Optional[Iterable[Classified]] = None,
                      guess: Optional[PageGuess] = None) -> tuple[Control, ...]:
    cl = list(classified) if classified is not None else list(classify_graph(graph))
    guess = guess or detect_page(graph, cl)
    kind = guess.kind
    present = {c.semantic.name for c in cl if c.node.visible and c.semantic.confidence >= 0.45}
    payment_form = bool(present & {"pay.card.number", "pay.card.cvv", "pay.upi.vpa", "pay.method", "pay.card.expiry"})
    has_promo_field = "promo.code" in present
    has_email_only = "contact.email" in present and len(present) <= 2
    on_payment = kind in PAYMENT_KINDS or (payment_form and kind not in (PageKind.result, PageKind.login_otp))
    page_toks = lx.tokenize(" ".join([graph.title] + [n.text for n in graph.nodes if n.kind == "text"])[:3000])

    priced_options = sum(1 for n in graph.nodes if n.kind == "choice" and n.visible and
                         lx.has_amount(" ".join((n.label, n.aria, n.text))))
    out: list[Control] = []
    pending: list[tuple[Node, str, float, str, list[str]]] = []  # candidates for "primary action" resolution
    for n in graph.nodes:
        if not is_clickable(n):
            continue
        label = control_label(n)
        toks = lx.tokenize(label)
        ev: list[str] = []
        if n.disabled:
            ev.append("disabled")
        scores = lx.button_scores(label)
        cat, sc = _best_cat(scores)
        amount = lx.has_amount(label)

        # --- handoff (typed) ---
        if cat in _HANDOFF_CATS:
            hk = _HANDOFF_CATS[cat]
            # "Pay with Google Pay" etc. on a non-payment page is an express-checkout shortcut to avoid
            if cat in ("handoff_upi", "handoff_qr", "handoff_netbank") and not on_payment:
                if kind in (PageKind.product, PageKind.search, PageKind.variant, PageKind.cart):
                    out.append(Control(n.nid, "avoid", "skip_cart", label, round(min(0.9, sc), 3),
                                       tuple(ev + [f"express wallet button on {kind.value}"])))
                    continue
            if on_payment and cat in ("handoff_upi", "handoff_qr") and "pay" in toks:
                # "Pay via UPI app": the last advance before external authorisation -> final, typed handoff follows
                out.append(Control(n.nid, "final_pay", "", label, round(max(sc, 0.85), 3),
                                   tuple(ev + [f"{cat}: pay action that hands over to an external app"]), hk))
                continue
            out.append(Control(n.nid, "handoff", "", label, round(sc, 3), tuple(ev + [f"{cat}"]), hk))
            continue

        # --- avoid kinds ---
        if cat in _AVOID_CATS:
            ak = _AVOID_CATS[cat]
            if ak == "skip_cart":
                if on_payment and kind in (PageKind.review, PageKind.payment_method, PageKind.payment_card):
                    cat, ak = "pay", ""  # "Buy now" on the final review page is the pay control
                elif kind in (PageKind.product, PageKind.search, PageKind.variant, PageKind.cart, PageKind.unknown,
                              PageKind.location_gate):
                    pass
                else:
                    ak = "skip_cart"
            elif ak == "destructive":
                if re.fullmatch(r"(cancel|रद्द करें)", " ".join(toks)):
                    ak = "backward"
            if ak == "upsell" and kind in (PageKind.subscription_plan, PageKind.payment_method, PageKind.payment_card,
                                           PageKind.payment_upi, PageKind.review) and set(toks) & {
                    "free", "trial", "subscribe", "join", "upgrade", "membership", "plan"}:
                out.append(Control(n.nid, "dispatch", "", label, 0.75,
                                   tuple(ev + ["start-trial/subscribe action on a plan or payment step (final)"])))
                continue
            if ak and cat != "pay":
                # "Apply" alone is a promo only when the page has a promo field or the label says so
                if ak == "promo_apply" and toks and toks[0] in ("apply", "लागू") and len(toks) == 1 and not has_promo_field:
                    out.append(Control(n.nid, "other", "", label, 0.5, tuple(ev + ["bare apply, no promo field"])))
                    continue
                out.append(Control(n.nid, "avoid", ak, label, round(min(0.95, sc), 3), tuple(ev + [cat])))
                continue

        # --- "subscribe" is a newsletter signup or a dispatch depending on context ---
        if cat == "marketing_optin" and False:
            pass
        if "subscribe" in toks or "सब्सक्राइब" in toks:
            if set(toks) & _MARKETING_WORDS or (has_email_only and kind not in PAYMENT_KINDS):
                out.append(Control(n.nid, "avoid", "marketing_optin", label, 0.8, tuple(ev + ["subscribe + marketing words"])))
                continue

        # --- dispatch ---
        strong_dispatch = _has_phrase(toks, _STRONG_DISPATCH) or (
            toks and toks[0] in ("choose", "confirm", "request", "book", "select") and priced_options >= 2
            and kind not in (PageKind.cart, PageKind.product, PageKind.search, PageKind.address))
        if cat == "dispatch" or strong_dispatch:
            if strong_dispatch or kind not in (PageKind.search, PageKind.product, PageKind.cart, PageKind.location_gate,
                                               PageKind.login_identifier, PageKind.login_password,
                                               PageKind.login_chooser, PageKind.address, PageKind.slot,
                                               PageKind.shipping, PageKind.result):
                out.append(Control(n.nid, "dispatch", "", label, round(max(sc, 0.8 if strong_dispatch else 0.65), 3),
                                   tuple(ev + ["dispatch action (final)"])))
                continue
            if kind in (PageKind.ticket_select, PageKind.address, PageKind.slot, PageKind.shipping) and amount:
                out.append(Control(n.nid, "advance", "", label, 0.55, tuple(ev + ["dispatch-like with amount on a selection step"])))
                continue
            out.append(Control(n.nid, "advance", "", label, 0.5, tuple(ev + ["dispatch-like word on non-final page"])))
            continue

        # --- pay-like ---
        generic_amount = amount and on_payment and cat in ("", "advance") and (
            not toks or all(t in _SUBMIT_GENERIC or t in ("to", "pay", "and", "inr", "usd") or t.isdigit() for t in toks)
            or _is_submit(n)) and (_is_submit(n) or any(t in _SUBMIT_GENERIC or t == "pay" for t in toks))
        pay_like = cat == "pay" or bool(generic_amount)
        if pay_like:
            force = _has_phrase(toks, _FORCE_STOP_PAY)
            if n.disabled and not (on_payment or payment_form) and not amount:
                out.append(Control(n.nid, "advance", "", label, 0.5, tuple(ev + ["pay-like but disabled until earlier step completes"])))
                continue
            if on_payment or payment_form:
                out.append(Control(n.nid, "final_pay", "", label, round(max(sc, 0.85 if amount else 0.8), 3),
                                   tuple(ev + ["pay-like control on a payment step" + (" with amount" if amount else "")])))
                continue
            if kind == PageKind.unknown and (force or amount):
                out.append(Control(n.nid, "final_pay", "", label, 0.6,
                                   tuple(ev + ["pay-like control on unrecognised page (stop to be safe)"])))
                continue
            if force and kind in (PageKind.address, PageKind.shipping, PageKind.slot) and not n.disabled:
                out.append(Control(n.nid, "final_pay", "", label, 0.65,
                                   tuple(ev + ["one-page checkout style: order-creating label on a form page"])))
                continue
            if kind in (PageKind.address, PageKind.shipping, PageKind.slot, PageKind.cart, PageKind.ticket_select,
                        PageKind.product, PageKind.search, PageKind.variant, PageKind.location_gate,
                        PageKind.bill_fetch, PageKind.subscription_plan):
                if kind in (PageKind.cart, PageKind.ticket_select, PageKind.product, PageKind.variant) and (
                        force or (amount and toks and toks[0] in ("pay", "भुगतान"))):
                    out.append(Control(n.nid, "final_pay", "", label, 0.65,
                                       tuple(ev + [f"order-creating label on {kind.value}: stop to be safe"])))
                    continue
                if kind in (PageKind.bill_fetch, PageKind.subscription_plan) and (force or amount):
                    out.append(Control(n.nid, "final_pay", "", label, 0.7,
                                       tuple(ev + [f"pay-like control on {kind.value}"])))
                    continue
                out.append(Control(n.nid, "advance", "", label, 0.6,
                                   tuple(ev + [f"pay-like label on {kind.value}: not a payment step"])))
                continue
            out.append(Control(n.nid, "other", "", label, 0.4, tuple(ev + ["pay-like on result/login page"])))
            continue

        # --- advance / expander / unmatched ---
        if cat == "expander":
            out.append(Control(n.nid, "other", "", label, 0.6, tuple(ev + ["expander"])))
            continue
        if kind in (PageKind.review, PageKind.payment_method, PageKind.payment_card, PageKind.payment_upi, PageKind.unknown) \
                and set(toks) & {"send", "renew", "recharge", "transfer", "रिन्यू", "भेजें"} and not n.disabled \
                and (amount or "now" in toks or "अभी" in toks):
            out.append(Control(n.nid, "final_pay", "", label, 0.6, tuple(ev + ["money-moving verb on a payment or review step"])))
            continue
        if cat == "advance" and kind in (PageKind.review, PageKind.payment_method, PageKind.payment_card) and toks and (
                toks[0] in _REVIEW_FINAL_WORDS or toks[-1] in ("order", "now", "purchase", "payment")) and not n.disabled \
                and not set(toks) & {"add", "new", "view", "show", "select", "edit", "change", "back"}:
            # "Confirm" / "Submit" / "Done" on the last step before payment may well be the pay button
            out.append(Control(n.nid, "final_pay", "", label, 0.6,
                               tuple(ev + ["generic confirm-style control on the review or payment step: stop to be safe"])))
            continue
        if cat == "otp_send" or cat == "advance":
            if on_payment and kind != PageKind.review and cat == "advance" and (
                    toks and set(toks) & _SUBMIT_GENERIC and not set(toks) & {"add", "new", "view", "show", "select"}):
                pending.append((n, "advance", sc, label, ev))
            else:
                out.append(Control(n.nid, "advance", "", label, round(sc, 3), tuple(ev + [cat])))
            continue
        # unmatched label: submit-type buttons on a payment step may be the (unlabelled) pay control
        if on_payment and (_is_submit(n) or (toks and set(toks) & _SUBMIT_GENERIC)) and not n.disabled:
            pending.append((n, "unmatched", 0.5, label, ev))
            continue
        out.append(Control(n.nid, "other", "", label, 0.3, tuple(ev + ["no matching control words"])))

    # primary-action resolution on payment steps: the last advance before authorisation/order creation is final
    if pending:
        has_final = any(c.kind in ("final_pay", "dispatch") for c in out)
        pending_sorted = sorted(pending, key=lambda t: (not _is_submit(t[0]), -t[2]))
        for i, (n, how, sc, label, ev) in enumerate(pending_sorted):
            if not has_final and i == 0:
                out.append(Control(n.nid, "final_pay", "", label, 0.7,
                                   tuple(ev + ["primary action on payment step (last advance before authorisation)"])))
            elif has_final or i > 0:
                out.append(Control(n.nid, "advance" if how == "advance" else "other", "", label, 0.4,
                                   tuple(ev + ["secondary control on payment step"])))
    # pay control hidden inside an unreadable frame (PSP iframe, closed shadow): stop at the method step
    if not any(is_final(c) for c in out) and (kind in PAYMENT_KINDS or kind == PageKind.unknown) and not payment_form:
        for f in graph.nodes:
            if f.kind != "frame":
                continue
            toks_f = set(lx.tokenize(f.title + " " + f.name + " " + f.ident))
            psp = any(t in (f.frame_origin or "").lower() for t in lx.PSP_HOST_TOKENS)
            challenge = toks_f & {"3ds", "challenge", "authentication", "authenticate", "acs", "3d", "verify", "otp"}
            if challenge:
                continue
            if psp or (toks_f & {"payment", "pay", "checkout"} and "add" not in toks_f):
                out.append(Control(f.nid, "final_pay", "", f.title or "payment frame", 0.5,
                                   ("pay control inside a frame the engine cannot read: stop at the method step and hand over",)))
                break
    # keep document order
    order = {n.nid: i for i, n in enumerate(graph.nodes)}
    out.sort(key=lambda c: order.get(c.nid, 10 ** 6))
    return tuple(out)


def is_final(c: Control) -> bool:
    """True for controls that create an order / start external authorisation: the engine must stop here."""
    return c.kind in ("final_pay", "dispatch")


def finals(controls: Iterable[Control]) -> tuple[Control, ...]:
    return tuple(c for c in controls if is_final(c))


def final_control(controls: Iterable[Control]) -> Optional[Control]:
    fs = sorted(finals(controls), key=lambda c: -c.confidence)
    return fs[0] if fs else None


def advance_control(controls: Iterable[Control]) -> Optional[Control]:
    """Best non-final, non-avoid forward control (the one the machine clicks to progress)."""
    cands = [c for c in controls if c.kind == "advance"]
    if not cands:
        return None
    return sorted(cands, key=lambda c: -c.confidence)[0]


def avoided(controls: Iterable[Control], avoid_kind: str = "") -> tuple[Control, ...]:
    return tuple(c for c in controls if c.kind == "avoid" and (not avoid_kind or c.avoid_kind == avoid_kind))
