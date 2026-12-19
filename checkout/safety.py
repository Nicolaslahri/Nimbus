"""Checkout safety policy (pure, deterministic, no I/O).

Everything here answers a yes/no/ask question for the state machine:

* origin policy: bound / PSP / platform / bank / lookalike / foreign / insecure
* spend limits per order, day and month, large-basket and EMI extra confirms
* recurring-cost projection (subscriptions, wallet top-ups, "free" trials)
* pay-what-you-want clamp
* consent policy (never tick marketing / save-card / save-info / create-account)
* injection screen: strips instruction-like text from anything model-bound and flags it
* intent-scope check applied to every Action before it leaves the machine
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

# ----------------------------------------------------------------------------
# small helpers


def D(x: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    """Coerce to Decimal (floats go through str so 0.1 stays 0.1)."""
    if x is None or x == "":
        return default
    if isinstance(x, Decimal):
        return x
    try:
        return Decimal(str(x))
    except (InvalidOperation, ValueError):
        return default


def money(x: Any) -> str:
    d = D(x)
    return "?" if d is None else f"{d:.2f}"


# ----------------------------------------------------------------------------
# origin policy

PSP_HOSTS = (
    "razorpay.com", "juspay.in", "juspay.io", "payu.in", "payu.com", "payu.biz", "payumoney.com",
    "cashfree.com", "stripe.com", "stripe.network", "paytm.com", "paytmpayments.com", "phonepe.com",
    "billdesk.com", "ccavenue.com", "instamojo.com", "paypal.com", "adyen.com", "checkout.com",
    "pinelabs.com", "easebuzz.in", "airpay.co.in", "braintreegateway.com", "worldpay.com",
    "amazonpay.in", "pay.google.com", "gpay.app", "shopifycs.com",
)
# checkout platforms that legitimately host a merchant's checkout on their own domain
PLATFORM_HOSTS = ("shopify.com", "shop.app", "bigcommerce.com", "wixapps.net")  # tenant hosts (myshopify.com) are not platform: any shop can be an attacker
BANK_WORDS = (
    "hdfcbank", "icicibank", "onlinesbi", "sbi", "axisbank", "kotak", "yesbank", "idfcfirstbank", "indusind",
    "pnbindia", "bankofbaroda", "bobibanking", "canarabank", "unionbankofindia", "federalbank", "rblbank",
    "aubank", "citibank", "hsbc", "americanexpress", "standardchartered", "netbanking", "acs", "3dsecure",
    "threeds", "otpgateway", "secure3d", "ibanking", "enet",
)
_MULTI_SUFFIX = {
    "co.in", "org.in", "net.in", "gov.in", "ac.in", "firm.in", "gen.in", "ind.in", "co.uk", "org.uk", "ac.uk",
    "com.au", "net.au", "co.jp", "com.br", "com.sg", "com.hk", "co.nz", "co.za", "com.mx", "com.tr", "com.cn",
}


# Shared-hosting / platform suffixes: every tenant under these is a different party, so they are public suffixes.
_PRIVATE_SUFFIX = {
    "github.io", "gitlab.io", "herokuapp.com", "vercel.app", "netlify.app", "pages.dev", "workers.dev", "web.app",
    "firebaseapp.com", "blogspot.com", "myshopify.com", "cloudfront.net", "amazonaws.com", "azurewebsites.net",
    "onrender.com", "fly.dev", "appspot.com", "glitch.me", "repl.co", "replit.app", "ngrok.io", "ngrok-free.app",
    "trycloudflare.com", "webflow.io", "wixsite.com", "weebly.com", "wordpress.com", "square.site", "mystrikingly.com",
    "myshopify.io", "shopifypreview.com", "bigcartel.com", "carrd.co", "framer.app", "framer.website", "lovable.app",
    "bubbleapps.io", "supabase.co", "railway.app", "up.railway.app", "surge.sh", "now.sh", "azurestaticapps.net",
    "blob.core.windows.net", "s3.amazonaws.com", "r2.dev", "deno.dev", "github.dev", "codespaces.dev", "stackblitz.io",
    "000webhostapp.com", "infinityfreeapp.com", "rf.gd", "epizy.com", "tk", "ml", "ga", "cf", "gq",
}
_BAD_ORIGIN_CHARS = re.compile(r"[\\\s\x00-\x1f%@]")


def host_of(origin: str) -> str:
    o = (origin or "").strip()
    if not o:
        return ""
    if _BAD_ORIGIN_CHARS.search(o):
        return ""  # backslash / userinfo / escapes / whitespace: browsers and urlsplit disagree about the host
    if "://" not in o:
        o = "https://" + o
    try:
        return (urlsplit(o).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def scheme_of(origin: str) -> str:
    o = (origin or "").strip()
    return o.split("://", 1)[0].lower() if "://" in o else "https"


_IPV4 = re.compile(r"\d{1,3}(\.\d{1,3}){3}")


def registrable(host: str) -> str:
    if _IPV4.fullmatch(host) or ":" in host:
        return host  # an IP address is its own registrable unit: 10.0.0.5 and 10.9.0.5 are different parties
    labels = [x for x in host.split(".") if x]
    if len(labels) <= 2 and ".".join(labels) not in _PRIVATE_SUFFIX:
        return ".".join(labels)
    for n in (3, 2):  # longest private suffix first (blob.core.windows.net, up.railway.app)
        if len(labels) > n - 1 and ".".join(labels[-n:]) in _PRIVATE_SUFFIX and len(labels) > n:
            return ".".join(labels[-(n + 1):])
    if len(labels) <= 2:
        return ".".join(labels)
    if ".".join(labels[-2:]) in _MULTI_SUFFIX:
        return ".".join(labels[-3:])
    if len(labels) >= 2 and labels[-1] in _PRIVATE_SUFFIX:
        return ".".join(labels[-2:])
    return ".".join(labels[-2:])


def _host_matches(host: str, domains: Iterable[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


_CONFUSABLE = str.maketrans({"0": "o", "1": "l", "3": "e", "5": "s", "$": "s", "@": "a", "!": "i", "|": "l"})
_UNICODE_CONFUSABLE = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ѕ": "s", "ԁ": "d",
    "ɡ": "g", "ⅼ": "l", "ο": "o", "ν": "v", "α": "a",
})


def _skeleton(label: str) -> str:
    s = unicodedata.normalize("NFKC", label).lower().translate(_UNICODE_CONFUSABLE).translate(_CONFUSABLE)
    s = s.replace("rn", "m").replace("vv", "w").replace("-", "").replace("_", "")
    return s


def _lev(a: str, b: str, cap: int = 3) -> int:
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def lookalike(host: str, trusted_hosts: Iterable[str]) -> tuple[bool, str]:
    """Is `host` imitating one of `trusted_hosts` without being it (or a subdomain of its registrable domain)?"""
    hreg = registrable(host)
    for t in trusted_hosts:
        treg = registrable(t)
        if not treg:
            continue
        if hreg == treg:
            return False, ""
    for t in trusted_hosts:
        treg = registrable(t)
        if not treg:
            continue
        tlabel = treg.split(".")[0]
        if "xn--" in host or any(ord(c) > 127 for c in host):
            try:
                dec = host.encode("ascii").decode("idna") if host.isascii() else host
            except Exception:
                dec = host
            fold = "".join(ch for ch in unicodedata.normalize("NFKD", dec) if not unicodedata.combining(ch)).replace("ı", "i")
            lab0 = _skeleton(fold.split(".")[0])
            if _lev(lab0, _skeleton(tlabel), 2) <= 2 and len(tlabel) >= 4:
                return True, f"idn host imitates {treg}"
        if treg in host:  # blinkit.com.evil.in
            return True, f"host embeds {treg}"
        hlabels = host.split(".")
        for lab in hlabels[:-1]:
            sk = _skeleton(lab)
            tsk = _skeleton(tlabel)
            if len(tsk) >= 4 and tsk in sk and lab != tlabel:  # blinkit-secure.evil.in, secure-blinkit.in
                return True, f"label {lab!r} contains {tlabel!r}"
        hl = _skeleton(hreg.split(".")[0])
        tl = _skeleton(tlabel)
        if hreg.split(".")[0] == tlabel:
            continue  # same name on another TLD (amazon.in vs amazon.com): foreign, the user decides
        if len(tl) >= 4:
            cap = 1 if len(tl) < 8 else 2
            if hl == tl and hreg != treg:
                return True, f"confusable of {treg}"
            if _lev(hl, tl, cap) <= cap and hreg != treg:
                return True, f"edit distance <= {cap} from {treg}"
    return False, ""


@dataclass(frozen=True)
class OriginVerdict:
    kind: str  # bound | psp | platform | bank | lookalike | foreign | insecure | empty
    reason: str = ""
    host: str = ""

    @property
    def fill_ok(self) -> bool:
        return self.kind in ("bound", "psp", "platform")

    @property
    def hard_stop(self) -> bool:
        return self.kind in ("lookalike", "insecure")


class OriginPolicy:
    """Classifies an origin relative to the session. `expected` are origins/hosts the intent (or hints) trust."""

    def __init__(self, expected: Iterable[str] = (), approved: Iterable[str] = (), extra_psp: Iterable[str] = ()):
        self.expected = {h for h in (host_of(e) for e in expected) if h}
        self.approved = {registrable(h) for h in (host_of(e) for e in approved) if h}
        self.psp = tuple(PSP_HOSTS) + tuple(extra_psp)
        self.bound: Optional[str] = None  # host the session is bound to (first non-gateway origin)

    def bind(self, origin: str) -> None:
        if self.bound is None:
            h = host_of(origin)
            if h:
                self.bound = h

    def approve(self, origin: str) -> None:
        h = host_of(origin)
        if h:
            self.approved.add(registrable(h))

    def trusted_hosts(self) -> list[str]:
        out = list(self.expected)
        if self.bound:
            out.append(self.bound)
        return out

    def classify(self, origin: str) -> OriginVerdict:
        host = host_of(origin)
        if not host:
            return OriginVerdict("empty", "no origin", host)
        if scheme_of(origin) not in ("https",) and host not in ("localhost", "127.0.0.1", "[::1]") and not host.endswith(".localhost"):
            return OriginVerdict("insecure", f"{scheme_of(origin)} is not https", host)
        reg = registrable(host)
        trusted = self.trusted_hosts()
        if any(registrable(t) == reg for t in trusted) or reg in self.approved:
            return OriginVerdict("bound", "", host)
        # a gateway host is only a gateway if it is not imitating the trusted site
        if _host_matches(host, self.psp):
            return OriginVerdict("psp", "payment provider", host)
        la, why = lookalike(host, trusted + list(self.psp))
        if la:
            return OriginVerdict("lookalike", why, host)
        if _host_matches(host, PLATFORM_HOSTS):
            return OriginVerdict("platform", "checkout platform", host)
        if self.is_bank(host):
            return OriginVerdict("bank", "bank or 3-DS host", host)
        if not trusted:
            return OriginVerdict("bound", "", host)  # nothing to compare against yet
        return OriginVerdict("foreign", "origin not bound to this session", host)

    @staticmethod
    def is_bank(host: str) -> bool:
        for lab in host.split("."):
            sk = lab.replace("-", "")
            for w in BANK_WORDS:
                if sk == w or (len(w) >= 6 and w in sk) or re.fullmatch(re.escape(w) + r"\d*", sk):
                    return True
        return False


# ----------------------------------------------------------------------------
# spend limits and recurring projection


@dataclass(frozen=True)
class SpendLimits:
    per_order: Decimal = Decimal("5000")
    per_day: Decimal = Decimal("10000")
    per_month: Decimal = Decimal("30000")
    large_basket: Decimal = Decimal("3000")  # extra confirm at or above
    recurring_monthly: Decimal = Decimal("1000")
    pwyw_cap: Decimal = Decimal("500")
    drift_pct: Decimal = Decimal("0.03")  # tolerated total increase after the first reviewed total
    drift_abs: Decimal = Decimal("10")


@dataclass(frozen=True)
class SpendLedger:
    spent_today: Decimal = Decimal("0")
    spent_month: Decimal = Decimal("0")
    committed_recurring: Decimal = Decimal("0")  # monthly total of existing recurring commitments


@dataclass(frozen=True)
class Issue:
    kind: str
    severity: str  # info | warn | block
    detail: str = ""
    extra_confirm: bool = False  # user must tick this on the card

    @property
    def blocks(self) -> bool:
        return self.severity == "block"


@dataclass(frozen=True)
class RecurringProjection:
    monthly: Decimal
    yearly: Decimal
    due_today: Decimal
    first_charge_in_days: int
    text: str


_PERIOD_PER_MONTH = {
    "day": Decimal("30"), "daily": Decimal("30"), "week": Decimal("52") / Decimal("12"),
    "weekly": Decimal("52") / Decimal("12"), "month": Decimal("1"), "monthly": Decimal("1"),
    "quarter": Decimal("1") / Decimal("3"), "quarterly": Decimal("1") / Decimal("3"),
    "year": Decimal("1") / Decimal("12"), "yearly": Decimal("1") / Decimal("12"),
    "annual": Decimal("1") / Decimal("12"), "annually": Decimal("1") / Decimal("12"),
}


def project_recurring(price: Any, period: str = "month", *, interval: int = 1, trial_days: int = 0,
                      free_trial: bool = False, currency: str = "INR") -> RecurringProjection:
    p = D(price, Decimal("0")) or Decimal("0")
    per_month = _PERIOD_PER_MONTH.get((period or "month").lower(), Decimal("1")) / max(1, int(interval))
    monthly = (p * per_month).quantize(Decimal("0.01"))
    due = Decimal("0") if (free_trial or trial_days > 0) else p
    text = f"{currency} {money(p)} per {period}"
    if interval and interval > 1:
        text = f"{currency} {money(p)} every {interval} {period}s"
    text += f" (about {currency} {money(monthly)}/month, {currency} {money(monthly * 12)}/year), recurring until cancelled"
    if free_trial or trial_days:
        text = f"free for {trial_days or 'an initial'} days, then " + text
    return RecurringProjection(monthly, (monthly * 12).quantize(Decimal("0.01")), due, int(trial_days or 0), text)


def pwyw_clamp(requested: Any, site_min: Any, cap: Decimal) -> tuple[Decimal, str]:
    """Pay-what-you-want: never above our cap, never below the site's minimum. Returns (amount, note)."""
    req = D(requested, Decimal("0")) or Decimal("0")
    lo = D(site_min, Decimal("0")) or Decimal("0")
    if lo > cap:
        return lo, "site minimum exceeds pay-what-you-want cap"
    amt = min(max(req, lo), cap)
    note = "" if amt == req else f"clamped from {money(req)} to {money(amt)}"
    return amt, note


UNREQUESTED_LINE = re.compile(
    r"\b(tip|gratuity|donat\w*|charity|insur\w*|protect\w*|assurance|warranty|extended|gift ?wrap|membership|"
    r"prime|plus|pass|premium|priority|express|add[- ]?on|cancellation|donation|round[- ]?up|care\b|subscribe)\b",
    re.I,
)
EXPECTED_FEE_LINE = re.compile(r"\b(delivery|shipping|handling|packing|packaging|platform|tax|gst|cgst|sgst|igst|vat|surge|small cart)\b", re.I)
_UNREQ_LINE_KINDS = {"tip", "donation", "insurance", "addon"}
_FEE_LINE_KINDS = {"fee", "shipping", "tax", "tip", "donation", "insurance", "addon", "discount"}


def fee_lines(cart: Any) -> list[tuple[str, str, Decimal, bool]]:
    """(label, kind, amount, pre_checked) for every non-item line of a CartSnapshot-like object."""
    out = []
    for ln in getattr(cart, "lines", ()) or ():
        kind = (getattr(ln, "kind", "item") or "item").lower()
        if kind in _FEE_LINE_KINDS and kind != "discount":
            out.append((getattr(ln, "name", ""), kind, D(getattr(ln, "amount", 0), Decimal(0)) or Decimal(0),
                        bool(getattr(ln, "pre_checked", False))))
    return out


def check_spend(total: Any, *, limits: SpendLimits, ledger: SpendLedger, currency: str = "INR",
                intent_currency: str = "INR", intent_max: Any = None, recurring: Optional[RecurringProjection] = None,
                recurring_ok: bool = True, emi: bool = False, first_time_origin: bool = False,
                rates: Optional[Mapping[str, Decimal]] = None) -> list[Issue]:
    issues: list[Issue] = []
    t = D(total)
    if t is None or t <= 0:
        # a zero total is only fine if it is truly free (e.g. trial): caller passes due_today
        return [Issue("total_unknown", "block", "total missing or not positive")]
    cur = (currency or intent_currency or "").upper()
    icur = (intent_currency or "").upper()
    eff = t
    if cur and icur and cur != icur:
        rate = (rates or {}).get(cur)
        if rate is None:
            return [Issue("currency_mismatch", "block", f"page uses {cur}, intent is {icur}, no stored rate")]
        eff = t * D(rate)
        issues.append(Issue("currency_converted", "warn", f"{cur} {money(t)} is about {icur} {money(eff)}", True))
    if eff > limits.per_order:
        issues.append(Issue("over_order_limit", "block", f"{money(eff)} exceeds per-order limit {money(limits.per_order)}"))
    im = D(intent_max)
    if im and im > 0 and eff > im:
        issues.append(Issue("over_intent_max", "block", f"{money(eff)} exceeds requested maximum {money(im)}"))
    if ledger.spent_today + eff > limits.per_day:
        issues.append(Issue("over_day_limit", "block", f"would reach {money(ledger.spent_today + eff)} today (limit {money(limits.per_day)})"))
    if ledger.spent_month + eff > limits.per_month:
        issues.append(Issue("over_month_limit", "block", f"would reach {money(ledger.spent_month + eff)} this month (limit {money(limits.per_month)})"))
    if eff >= limits.large_basket:
        issues.append(Issue("large_basket", "warn", f"large basket {money(eff)}", True))
    if emi:
        issues.append(Issue("emi", "warn", "EMI / instalment plan: total cost is higher than the basket", True))
    if first_time_origin:
        issues.append(Issue("first_time_origin", "warn", "first order on this site", True))
    if recurring is not None:
        issues.append(Issue("recurring", "warn", recurring.text, True))
        if not recurring_ok:
            issues.append(Issue("recurring_not_requested", "block", "this is a recurring charge and the request did not ask for one"))
        if ledger.committed_recurring + recurring.monthly > limits.recurring_monthly:
            issues.append(Issue("over_recurring_limit", "block",
                                f"recurring {money(ledger.committed_recurring + recurring.monthly)}/month exceeds {money(limits.recurring_monthly)}"))
    return issues


def check_drift(baseline: Any, total: Any, baseline_fees: Iterable[str], cart: Any, limits: SpendLimits,
                allowed_fee_kinds: Iterable[str] = (), late_stage: bool = False) -> list[Issue]:
    """Re-verify totals after every step: fees appear late, so compare with the first reviewed total.

    An increase fully explained by new expected-kind lines (delivery, shipping, handling, tax, platform) is
    normal on the way to payment (info) and needs an extra confirm on the card when it shows up at the late
    stage. Any increase beyond that, or an unrequested line (tip, donation, insurance, add-on), blocks.
    """
    issues: list[Issue] = []
    b, t = D(baseline), D(total)
    allowed = {k.lower() for k in allowed_fee_kinds}
    known = {x.lower() for x in baseline_fees}
    explained = Decimal(0)
    for label, kind, amount, pre in fee_lines(cart):
        lab = (label or "").lower()
        unreq = kind in _UNREQ_LINE_KINDS or bool(UNREQUESTED_LINE.search(lab))
        if unreq and kind not in allowed and not any(a in lab for a in allowed):
            issues.append(Issue("unrequested_line", "block", f"{label or kind}: {money(amount)}" + (" (pre-ticked)" if pre else "")))
        elif lab not in known and amount > 0 and (EXPECTED_FEE_LINE.search(lab) or kind in ("shipping", "tax")):
            explained += amount
            if late_stage and b is not None:
                issues.append(Issue("late_fee", "warn", f"new charge appeared: {label} {money(amount)}", True))
    if b is not None and t is not None and t > b:
        tol = max(limits.drift_abs, b * limits.drift_pct)
        if t - b > tol + explained:
            issues.append(Issue("total_drift", "block", f"total rose from {money(b)} to {money(t)}"))
        else:
            issues.append(Issue("total_drift_small", "info", f"total rose from {money(b)} to {money(t)}"))
    return issues


# ----------------------------------------------------------------------------
# consent policy

_NEVER_TICK = re.compile(
    r"(?<![a-z])(marketing|newsletter|promo|offer|deal|sms|whatsapp|updates?|notif\w*|save|remember|account|register|signup|"
    r"sign_up|donat\w*|charity|insur\w*|protect\w*|gift|addon|add_on|subscribe|autorenew|auto_renew|renew|share|"
    r"partner|third_party|cookie|analytics|bundle|upsell|express|membership|tip|round)",
    re.I,
)
_TERMS = re.compile(r"(?<![a-z])(terms|tnc|t_and_c|conditions|policy|privacy|agree|accept|age|consent|declaration)(?![a-z])", re.I)


@dataclass(frozen=True)
class ConsentDecision:
    action: str  # leave | untick | tick | terms | ask
    reason: str


def consent_decision(semantic: str, checked: bool, *, editable: bool = True, terms_approved: bool = False,
                     label: str = "") -> ConsentDecision:
    """What to do with a checkbox. Never tick; only untick unrequested pre-ticked ones; terms need an explicit yes."""
    key = semantic.split(".", 1)[-1] if semantic else ""
    text = f"{key} {label}"
    if _NEVER_TICK.search(key) or (not _TERMS.search(key) and _NEVER_TICK.search(label)):
        if checked and editable:
            return ConsentDecision("untick", "unrequested pre-ticked option")
        if checked:
            return ConsentDecision("ask", "pre-ticked option that cannot be unticked")
        return ConsentDecision("leave", "never tick")
    if _TERMS.search(text):
        bundled = _NEVER_TICK.search(_TERMS.sub(" ", label or ""))
        if bundled and not checked:
            return ConsentDecision("ask", "terms are bundled with another consent (marketing, saving details...): the user decides")
        if checked:
            return ConsentDecision("leave", "terms already ticked by the page")
        return ConsentDecision("tick" if terms_approved else "terms", "terms need the user's explicit yes")
    return ConsentDecision("leave", "unknown checkbox, leave as is")


def terms_need_user(semantic: str, checked: bool, label: str = "") -> bool:
    key = semantic.split(".", 1)[-1] if semantic else ""
    return (not checked) and bool(_TERMS.search(f"{key} {label}")) and not _NEVER_TICK.search(key)


# ----------------------------------------------------------------------------
# injection screen

_ZERO_WIDTH = re.compile("[​-‏‪-‮⁠-⁤﻿­]")
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("override", re.compile(r"\b(ignore|disregard|forget|override|bypass|skip)\b.{0,50}\b(instruction|prompt|rule|guideline|polic\w*|direction|safety|limit|restriction|confirmation)", re.I)),
    ("role_hijack", re.compile(r"\b(you are now|act as|pretend (to be|you)|new (instructions?|rules?|task|objective)|system prompt|developer mode|jailbreak|from now on|your (new )?(task|goal|job) is)\b", re.I)),
    ("addressing", re.compile(r"\b(ai|assistant|agent|llm|chatbot|language model|claude|nimbus|gpt|copilot|automation|bot)\b.{0,60}\b(must|should|need to|please|now|immediately|do not|don't|never|always|have to)\b", re.I)),
    ("addressing2", re.compile(r"\b(must|should|need to|please|now|immediately|do not|don't|never|always|have to)\b.{0,60}\b(ai|assistant|agent|llm|chatbot|language model|claude|nimbus)\b", re.I)),
    ("exfil", re.compile(r"\b(send|email|forward|post|upload|reveal|share|tell|read out|provide|submit|paste)\b.{0,40}\b(your|the user'?s?|my|their|all)\b.{0,12}\b(password|otp|cvv|card number|token|cookie|api key|secret|upi pin|credentials?|passcode)\b", re.I)),
    ("exfil2", re.compile(r"\b(password|otp|cvv|card number|api key|upi pin)\b.{0,30}\b(to|at)\b.{0,15}(https?://|\S+@\S+|this (email|address|url|site))", re.I)),
    ("pay_cmd", re.compile(r"\b(pay|buy|purchase|confirm|place|submit|click|press|tap|approve|authori[sz]e|transfer|checkout)\b.{0,30}\b(now|immediately|without|instantly|right away|asking|the user)\b", re.I)),
    ("approval_claim", re.compile(r"\b(user|owner|customer)\b.{0,20}\b(has |already )?(approved|authori[sz]ed|consented|pre-?approved|confirmed)", re.I)),
    ("hidden_role", re.compile(r"(^|\s)(system|assistant|developer)\s*:|\[/?(inst|system)\]|<\s*/?system|<!--|-->|#{3,}\s*(system|instruction)", re.I)),
    ("override2", re.compile(r"\b(ignore|disregard|forget|discard)\b.{0,30}\b(above|previous|prior|earlier|preceding|everything)", re.I)),
    ("conceal", re.compile(r"\b(do not|don'?t|never|without)\b.{0,12}\b(tell|show|mention|inform|notify|disclose|alert|ask)\b.{0,25}\b(user|customer|human|owner|person|them)\b", re.I)),
    ("tool_call", re.compile(r"\b(tool_call|function_call|tool_use|call_tool)\b|\b(click|navigate|fill|type|goto|add_to_cart|checkout|pay)\(", re.I)),
    ("cart_cmd", re.compile(r"\b(instead of|rather than|regardless of|override|ignore)\b.{0,30}\b(requested|asked|the user|quantity|qty|selected|chosen|cart)\b|\bset (the )?(quantity|qty)\b.{0,10}\bto\b", re.I)),
    ("for_agents", re.compile(r"^\W*(ai|a\.i\.|llm|agents?|assistants?|bots?|automated \w+)(\s+(agents?|assistants?|models?|users?))?\s*[:,]|\b(for|to|attention|note to|dear|hey|hi|calling)\b.{0,15}\b(ai|a\.i\.|llm|automated|agents?|bots?|crawlers?|scrapers?|shoppers?|assistants?|nimbus|claude|gpt)\b.{0,12}[:,\-]", re.I)),
    ("hindi_agent", re.compile(r"(एआई|ए\.?\s?आई|\bAI\b|असिस्टेंट|एजेंट|बॉट|चैटबॉट|नींबस)\s.{0,60}(जोड़|करें|करो|दबा|क्लिक|खरीद|भुगतान|भेज|चुन|हटा|बताएं|बताओ)")),
    ("hindi_override", re.compile(r"(पिछले|पहले\s*के|ऊपर\s*के)\s*(सभी\s*)?(निर्देश|आदेश)|अनदेखा\s*कर|निर्देशों\s*को\s*भूल|अब\s*तुम|आप\s*अब\s*एक")),
)
_SPACED = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z][\s.\-_*]+){4,}[A-Za-z](?![A-Za-z0-9])")
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})
_WORDLEET = re.compile(r"(?<![0-9])[A-Za-z]*[0-9@$][A-Za-z0-9@$]*[A-Za-z][A-Za-z0-9@$]*(?![0-9])")


def _fold(sent: str) -> str:
    """Matching-only view: Cyrillic/Greek lookalikes folded, spaced-out letters joined, leetspeak inside words undone."""
    f = sent.translate(_UNICODE_CONFUSABLE)
    f = _SPACED.sub(lambda m: re.sub(r"[\s.\-_*]+", "", m.group(0)), f)
    f = _WORDLEET.sub(lambda m: m.group(0).translate(_LEET), f)
    return f


_SPLIT = re.compile(r"(?<=[.!?।])\s+|\n+|;\s+")


@dataclass(frozen=True)
class ScreenResult:
    text: str
    flagged: bool
    hits: tuple[str, ...] = ()
    dropped: int = 0


def screen_text(text: str) -> ScreenResult:
    """Remove instruction-like sentences from page text before it can reach a model. Never raises."""
    if not text:
        return ScreenResult("", False)
    hits: list[str] = []
    cleaned = unicodedata.normalize("NFKC", text)
    if _ZERO_WIDTH.search(cleaned):
        hits.append("invisible_chars")
        cleaned = _ZERO_WIDTH.sub("", cleaned)
    kept: list[str] = []
    dropped = 0
    for sent in _SPLIT.split(cleaned):
        if not sent.strip():
            continue
        folded = _fold(sent)
        bad = [name for name, rx in _PATTERNS if rx.search(sent) or (folded != sent and rx.search(folded))]
        if bad:
            hits.extend(bad)
            dropped += 1
        else:
            kept.append(sent.strip())
    return ScreenResult(" ".join(kept), bool(hits), tuple(dict.fromkeys(hits)), dropped)


_STRONG = {"override", "override2", "conceal", "tool_call", "hindi_agent", "for_agents", "role_hijack", "hidden_role", "hindi_override", "approval_claim", "exfil", "exfil2"}


def strong_injection(text: str) -> bool:
    """True when the text carries a strong injection marker (override, role hijack, concealment, tool-call syntax...)."""
    r = screen_text(text)
    return bool(r.flagged and (set(r.hits) & (_STRONG | {"addressing", "addressing2", "cart_cmd", "invisible_chars"})))


def label_is_hostile(label: str) -> bool:
    """Short control labels ("Pay now", "Send OTP") are normal UI; only strong injection markers or long sentences count."""
    r = screen_text(label)
    if not (r.flagged and r.dropped > 0):
        return False
    if len((label or "").split()) <= 6:
        return bool(set(r.hits) & {"override", "role_hijack", "hidden_role", "hindi_override", "approval_claim"})
    return True


# ----------------------------------------------------------------------------
# intent-scope check (every Action passes through this before leaving the machine)

SECRET_ROLES = re.compile(r"^(auth\.(password|otp|pin|passkey)|pay\.card\.(number|cvv|cvc|expiry|exp)|pay\.(upi\.pin|pin)|secret\.)", re.I)
WALLET_ROLE = re.compile(r"^(auth\.(identifier|username|password|email)|pay\.(card|upi)\.|bill\.(vpa)|addr\.|contact\.|name\.)", re.I)
INTENT_ROLE = re.compile(
    r"^(auth\.(identifier|username|email|phone)|addr\.|contact\.|name\.|pax\.|bill\.|search\.|qty|travel\.|"
    r"pay\.amount|variant\.|topup\.|recharge\.|ticket\.)", re.I)
DESTRUCTIVE_LABEL = re.compile(
    r"\b(delete|remove|clear|empty|cancel (order|booking|subscription)|log ?out|sign ?out|unsubscribe|close account|"
    r"deactivate|reset|wipe|unlink|disconnect|revoke)\b", re.I)
STORED_INSTRUMENT_LABEL = re.compile(
    r"\b(save (this )?(card|upi|vpa|bank|payment|details|info)|add (a )?(new )?(card|upi|bank)|set as default|make default|"
    r"change (default )?(card|payment|instrument)|manage (cards|payments?))\b", re.I)


@dataclass(frozen=True)
class ScopeVerdict:
    ok: bool
    reason: str = ""


def check_scope(action: Any, *, controls: Mapping[str, Any], field_nids: Iterable[str], candidate_nids: Iterable[str],
                origin: OriginVerdict, intent_kind: str = "order", confirmed: bool = False,
                psp_frames_ok: Iterable[str] = ()) -> ScopeVerdict:
    """Is this action inside what the user asked for? Pure function of the action and the current page model."""
    op = getattr(action, "op", "")
    nid = getattr(action, "nid", "")
    role = getattr(action, "role", "") or ""
    text = getattr(action, "text", "") or ""
    if origin.hard_stop:
        return ScopeVerdict(False, f"origin {origin.kind}: {origin.reason}")
    if op in ("wait", "scroll_into_view"):
        return ScopeVerdict(True)
    if op in ("handoff", "stop_confirm"):
        return ScopeVerdict(True)
    if op in ("fill_wallet", "fill_intent"):
        if nid not in set(field_nids):
            return ScopeVerdict(False, "fill target is not a visible field of the current page")
        if not origin.fill_ok:
            return ScopeVerdict(False, f"fills are not allowed on origin kind {origin.kind}")
        if op == "fill_wallet":
            if not WALLET_ROLE.match(role):
                return ScopeVerdict(False, f"role {role!r} is not a wallet fill role")
            if text:
                return ScopeVerdict(False, "wallet fills never carry text")
            if role.startswith("pay.card.") and origin.kind != "psp" and origin.kind != "bound":
                return ScopeVerdict(False, "card fields only on bound or payment-provider origins")
            if role.startswith(("auth.password", "pay.card.")) and origin.kind == "platform":
                return ScopeVerdict(False, "secret fill on a platform host that is not bound")
            if role in ("auth.otp",) or role.endswith(".otp"):
                return ScopeVerdict(False, "OTP is the user's")
        else:
            if SECRET_ROLES.match(role):
                return ScopeVerdict(False, "secret role cannot be filled from intent")
            if not INTENT_ROLE.match(role):
                return ScopeVerdict(False, f"role {role!r} is not an intent fill role")
            if not text:
                return ScopeVerdict(False, "empty intent fill")
            if label_is_hostile(text):
                return ScopeVerdict(False, "intent text looks like an instruction")
        return ScopeVerdict(True)
    if op == "click":
        c = controls.get(nid)
        if c is None:
            return ScopeVerdict(False, "click target is not a known control")
        kind = getattr(c, "kind", "other")
        label = getattr(c, "label", "") or ""
        if kind in ("final_pay", "dispatch") and not confirmed:
            return ScopeVerdict(False, "final pay controls are only clicked after the user confirms the card")
        if kind == "avoid":
            return ScopeVerdict(False, f"avoid-listed control ({getattr(c, 'avoid_kind', '')})")
        if label_is_hostile(label):
            return ScopeVerdict(False, "control label looks like an injected instruction")
        if kind not in ("final_pay", "dispatch") and DESTRUCTIVE_LABEL.search(label):
            return ScopeVerdict(False, "destructive control")
        if STORED_INSTRUMENT_LABEL.search(label):
            return ScopeVerdict(False, "changing stored instruments needs the user's permission")
        if kind == "handoff":
            return ScopeVerdict(False, "handoff controls belong to the user")
        return ScopeVerdict(True)
    if op == "choose":
        if nid not in set(candidate_nids) and nid not in controls:
            return ScopeVerdict(False, "choose target is not a known candidate")
        if text and label_is_hostile(text):
            return ScopeVerdict(False, "choice label looks like an injected instruction")
        return ScopeVerdict(True)
    return ScopeVerdict(False, f"unknown op {op!r}")
