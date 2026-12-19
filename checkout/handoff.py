"""Handoff: the steps only the user may do (OTP, 3-DS, UPI approval, CAPTCHA, passkey, ...).

Three jobs, all deterministic and ML-free:

1. ``detect_handoffs(graph)`` looks at a FormGraph and returns typed ``HandoffSignal`` s. It goes by text, amounts,
   frame urls, roles and fields, not by origin alone: 3-DS pages sit on arbitrary bank hosts and some have no inputs.
   Evidence strings are rule ids, never page text, so a signal can be logged or put on a card without leaking
   (or being steered by) what the page said.
2. ``HandoffWaiter.wait(signal)`` pauses capture, disables screenshots, tells the user, and polls until the graph
   shows the expected next page. It is cancellable, has no timeout that continues into a pay click (the only
   non-resume exits are cancel / superseded / abandoned, and none of them can click anything), and it re-checks
   that the page really moved on before resuming.
3. Guards: CAPTCHAs are never solved, read or OCRed (``guard_action`` refuses every automation op against them);
   CVV goes only through the wallet's secure-input callback (``request_cvv_secure_input``), never through a fill.

Nothing here ever sees, stores or emits a field value: the FormGraph carries none.
"""
from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Protocol, Sequence
from urllib.parse import urlsplit

from checkout.types import Action, Control, FieldRef, FormGraph, HandoffKind, Node, PageKind

__all__ = [
    "HandoffKind", "HandoffMode", "HandoffSignal", "HandoffPlan", "HandoffCard", "HandoffOutcome", "HandoffWaiter",
    "CancelToken", "CaptureControl", "RecordingCapture", "ActionVerdict", "PLANS", "detect_handoffs",
    "primary_handoff", "inline_handoffs", "INLINE_KINDS", "plan_for", "build_card", "guard_action", "page_fingerprint", "own_page_kinds",
    "request_cvv_secure_input", "handoff_control_kind", "FORBIDDEN_ALWAYS", "host_of",
]

K = HandoffKind

# --------------------------------------------------------------------------------------------------------------
# plans: what the user does, what the agent may do meanwhile


class HandoffMode:
    USER_IN_PAGE = "user_in_page"  # user types / clicks in the real page
    USER_IN_APP = "user_in_app"  # user approves in a bank / UPI / authenticator app
    USER_DECIDES = "user_decides"  # user picks (terms, age, file, location)
    SECURE_INPUT = "secure_input"  # wallet's native secure input, never the page or the model
    NEVER_AUTOMATE = "never_automate"  # CAPTCHA: nobody but the user, nothing but waiting


@dataclass(frozen=True)
class HandoffPlan:
    kind: HandoffKind
    mode: str
    blocking: bool  # True: the run cannot continue until the user finished this
    expected_next: tuple[PageKind, ...]  # () means "any page that is not itself a handoff of this kind"
    own_pages: tuple[PageKind, ...]  # page kinds that mean "still waiting"
    agent_may: tuple[str, ...] = ("wait", "scroll_into_view", "handoff", "stop_confirm")
    scroll_into_view: bool = True


_WAIT_OPS = ("wait", "scroll_into_view", "handoff", "stop_confirm")
_PK = PageKind

PLANS: dict[HandoffKind, HandoffPlan] = {
    K.OTP: HandoffPlan(K.OTP, HandoffMode.USER_IN_PAGE, True, (), (_PK.handoff_otp, _PK.login_otp)),
    K.PASSKEY: HandoffPlan(K.PASSKEY, HandoffMode.USER_IN_APP, True, (), (_PK.handoff_passkey,)),
    K.SOCIAL_LOGIN: HandoffPlan(K.SOCIAL_LOGIN, HandoffMode.USER_IN_PAGE, True, (), (_PK.handoff_social,)),
    K.MAGIC_LINK: HandoffPlan(K.MAGIC_LINK, HandoffMode.USER_IN_APP, True, (), (_PK.handoff_magic_link,)),
    K.CAPTCHA: HandoffPlan(K.CAPTCHA, HandoffMode.NEVER_AUTOMATE, True, (), (_PK.handoff_captcha,),
                           agent_may=("wait", "stop_confirm"), scroll_into_view=False),
    K.UPI_APPROVAL: HandoffPlan(K.UPI_APPROVAL, HandoffMode.USER_IN_APP, True, (_PK.result, _PK.payment_method,
                                _PK.payment_upi, _PK.review), (_PK.handoff_upi,)),
    K.UPI_QR: HandoffPlan(K.UPI_QR, HandoffMode.USER_IN_APP, True, (_PK.result, _PK.payment_method, _PK.review),
                          (_PK.handoff_upi,)),
    K.THREEDS_OTP: HandoffPlan(K.THREEDS_OTP, HandoffMode.USER_IN_PAGE, True, (), (_PK.handoff_3ds, _PK.handoff_bank)),
    K.THREEDS_APP: HandoffPlan(K.THREEDS_APP, HandoffMode.USER_IN_APP, True, (), (_PK.handoff_3ds, _PK.handoff_bank)),
    K.CVV: HandoffPlan(K.CVV, HandoffMode.SECURE_INPUT, True, (), (), agent_may=_WAIT_OPS),
    K.FILE_UPLOAD: HandoffPlan(K.FILE_UPLOAD, HandoffMode.USER_DECIDES, True, (), ()),
    K.GEOLOCATION: HandoffPlan(K.GEOLOCATION, HandoffMode.USER_DECIDES, False, (), (_PK.location_gate,)),
    K.AGE_GATE: HandoffPlan(K.AGE_GATE, HandoffMode.USER_DECIDES, True, (), ()),
    K.NETBANKING: HandoffPlan(K.NETBANKING, HandoffMode.USER_IN_PAGE, True, (), (_PK.handoff_bank,)),
    K.BANK_PAGE: HandoffPlan(K.BANK_PAGE, HandoffMode.USER_IN_PAGE, True, (), (_PK.handoff_bank,
                                                                              _PK.payment_redirect)),
    K.TERMS: HandoffPlan(K.TERMS, HandoffMode.USER_DECIDES, True, (), ()),
}

# higher wins on equal confidence
PRIORITY = (K.CAPTCHA, K.THREEDS_OTP, K.THREEDS_APP, K.UPI_QR, K.UPI_APPROVAL, K.CVV, K.NETBANKING, K.OTP,
            K.PASSKEY, K.MAGIC_LINK, K.SOCIAL_LOGIN, K.BANK_PAGE, K.AGE_GATE, K.FILE_UPLOAD, K.GEOLOCATION, K.TERMS)

FORBIDDEN_ALWAYS = frozenset({"solve_captcha", "ocr", "ocr_screenshot", "read_otp", "read_sms", "screenshot",
                              "click_captcha", "type_otp", "type_cvv"})

# --------------------------------------------------------------------------------------------------------------
# text normalisation and small lexicons (English, Devanagari Hindi, Hinglish)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"\s+", " ", s).strip()


def host_of(origin_or_url: str) -> str:
    s = (origin_or_url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "//" + s
    try:
        return (urlsplit(s).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _rx(*alts: str) -> "re.Pattern[str]":
    return re.compile("|".join(alts), re.I)


_THREEDS = _rx(r"verified by visa", r"mastercard (secure ?code|identity check)", r"\bsecure ?code\b", r"safe ?key",
               r"\b3[- ]?d[- ]?s(ecure)?\b", r"\b3-d secure\b", r"authenticate (your )?(payment|transaction)",
               r"authori[sz]e (this )?(payment|transaction)", r"payment authentication", r"issuer authentication",
               r"\bacs\b", r"\bidentity check\b", r"rupay (secure|authentication)", r"bank(?:'s)? (otp|authentication)",
               r"transaction authentication", r"सत्यापन प्रमाणीकरण", r"भुगतान (को )?प्रमाणित", r"भुगतान सत्यापित")
_OTP_WORD = _rx(r"\botp\b", r"one[- ]?time (password|code|pin|passcode)", r"verification code", r"verify code",
                r"(6|4|5|8)[- ]?digit (code|pin|otp)", r"sms code", r"code (sent|texted) to", r"\bpasscode\b",
                r"ओटीपी", r"वन टाइम", r"सत्यापन कोड", r"verification pin", r"otp (daal|dal|bhej|bheja|enter)")
_OTP_FIELD = _rx(r"\botp\b", r"one[- ]?time", r"verif(y|ication)[ _-]?(code|pin)", r"sms[ _-]?code", r"passcode",
                 r"\btoken\b", r"ओटीपी", r"सत्यापन कोड", r"otp[_-]?(code|value|input)")
_CVV_FIELD = _rx(r"\bcvv2?\b", r"\bcvc2?\b", r"\bcsc\b", r"\bcid\b", r"card verification", r"security code",
                 r"cv2", r"सीवीवी", r"कार्ड सत्यापन")
_APP_APPROVAL = _rx(r"approve (this |the |your )?(payment|transaction|request|login|sign.?in)",
                    r"approve\b.{0,40}\b(bank|banking|mobile|upi|authenticator) app", r"notification (to|on) your "
                    r"(registered )?(device|phone|mobile)", r"we sent a notification",
                    r"open (your )?(bank|banking|mobile banking) app", r"waiting for (your )?(approval|confirmation|"
                    r"authentication|authorisation|authorization)", r"push notification", r"check your (phone|"
                    r"banking app|bank app|mobile app)", r"approval (pending|required)", r"authenticate (in|using) "
                    r"(your )?(bank|mobile) app", r"मंज़ूरी|मंजूरी|अनुमोदन")
_UPI_WORD = _rx(r"\bupi\b", r"\bbhim\b", r"google ?pay", r"\bgpay\b", r"phone ?pe", r"paytm", r"यूपीआई", r"upi pin")
_UPI_PENDING = _rx(r"collect request", r"pending (upi )?request", r"request (has been )?sent", r"payment request",
                   r"approve (the )?(request|payment)", r"enter (your )?upi pin", r"open (your )?upi app",
                   r"waiting (for|to)", r"complete (the )?payment (in|on) (your )?(upi )?app", r"approve in your",
                   r"अनुरोध भेज", r"ऐप में (स्वीकृत|अनुमोदित|मंज़ूर)")
_QR = _rx(r"scan (the |this |to )?(qr|code)", r"qr code", r"scan to pay", r"upi://", r"\bqr\b", r"क्यूआर",
          r"क्यू आर", r"स्कैन")
_PASSKEY = _rx(r"pass ?keys?", r"\bwebauthn\b", r"fingerprint", r"face id", r"touch id", r"windows hello",
               r"security key", r"screen lock", r"पासकी", r"फिंगरप्रिंट")
_PASSKEY_WAIT = _rx(r"(touch|insert|use) (your )?(security key|fingerprint|face)", r"waiting for (your )?(passkey|"
                    r"security key|device)", r"verify it'?s you", r"use your (device|screen lock|passkey)")
_SOCIAL_BTN = _rx(r"(continue|sign ?in|log ?in|login|sign ?up|connect)( with| using| via| through)? (google|apple|"
                  r"facebook|microsoft|github|truecaller|amazon|twitter|x\b|linkedin)", r"(google|apple|facebook|"
                  r"microsoft|github|truecaller) (se )?(login|sign ?in|continue|se jude|से)", r"गूगल (से|के साथ)")
_SOCIAL_HOST = _rx(r"^accounts\.google\.com$", r"^appleid\.apple\.com$", r"^idmsa\.apple\.com$",
                   r"^login\.microsoftonline\.com$", r"^login\.live\.com$", r"(^|\.)facebook\.com$",
                   r"^github\.com$", r"^api\.twitter\.com$", r"^twitter\.com$", r"^x\.com$",
                   r"^www\.linkedin\.com$", r"^truecaller\.com$", r"^id\.amazon\.com$", r"^sso\.")
_MAGIC = _rx(r"magic link", r"sign[- ]?in link", r"login link", r"(sent|emailed|email(ed)? you) (you )?a (link|"
             r"magic)", r"click (the |on the )?link (in|we)", r"check your (email|inbox|mail)", r"link (has been )?"
             r"(sent|emailed)", r"we(?:'ve| have)? sent (you )?(a|an) (email|link)", r"magic code", r"लिंक भेज",
             r"ईमेल (चेक|जांच)", r"email me a link", r"passwordless")
_CAPTCHA_TXT = _rx(r"captcha", r"i(?:'| a)?m not a robot", r"verify (that )?you(?:'re| are) (a )?human",
                   r"are you a human", r"prove you(?:'re| are) (not a robot|human)", r"human verification",
                   r"type the (characters|letters|text|code) (you see|shown|in the image)", r"security check",
                   r"select all (images|squares)", r"press (and hold|& hold)", r"कैप्चा", r"रोबोट नहीं",
                   r"चित्र में (दिख|दिए)")
_CAPTCHA_HOST = _rx(r"recaptcha", r"hcaptcha", r"turnstile", r"challenges\.cloudflare\.com", r"arkoselabs",
                    r"funcaptcha", r"geetest", r"captcha", r"px-cdn|perimeterx", r"datadome", r"friendlycaptcha",
                    r"mtcaptcha", r"aws\.amazon\.com/captcha|awswaf")
_CAPTCHA_ID = _rx(r"captcha", r"g-recaptcha", r"h-captcha", r"cf-turnstile", r"cf-chl", r"arkose", r"geetest")
_AGE = _rx(r"are you (over )?(18|21|eighteen|twenty[- ]one)", r"(18|21)\+", r"\b(18|21) (years|yrs|or older|and "
           r"(over|above|older))", r"age (verification|check|confirmation|gate)", r"legal (drinking )?age",
           r"you must be (at least )?(18|21)", r"confirm (that )?you(?:'re| are) (of )?(legal )?(age|adult|18|21)",
           r"date of birth.{0,40}(adult|18|21|age)", r"adults? only", r"18 साल", r"आयु (सत्यापन|की पुष्टि)",
           r"उम्र (की )?(पुष्टि|सत्यापन)", r"वयस्क")
_FILE_TXT = _rx(r"upload (a |your |the )?(prescription|document|file|id|photo|image|proof|licen[sc]e|passport|"
                r"aadhaar|pan)", r"attach (a |your )?(prescription|file|document)", r"drop (your )?files? here",
                r"choose (a )?file", r"prescription (required|upload)", r"प्रिस्क्रिप्शन|पर्चा|दस्तावेज़ अपलोड|"
                r"फ़ाइल (चुनें|अपलोड)")
_GEO_TXT = _rx(r"(allow|enable|turn on|grant|share|give) (access to )?(your |the )?(location|gps)", r"use (my |your )?"
               r"(current|device) location", r"detect (my )?location", r"location (permission|access|services|is "
               r"(off|disabled|blocked))", r"locate me", r"allow .{0,20}to (access|know) your location",
               r"लोकेशन (की )?(अनुमति|चालू|ऑन|एक्सेस|साझा)", r"मेरी लोकेशन|वर्तमान स्थान|स्थान (की )?अनुमति")
_NETBANK = _rx(r"net ?banking", r"internet banking", r"online banking", r"e-?banking", r"mobile banking",
               r"नेट बैंकिंग", r"इंटरनेट बैंकिंग", r"corporate (net )?banking", r"retail (net )?banking")
_BANK_LOGIN = _rx(r"customer id", r"user ?id", r"login id", r"net ?banking id", r"cust(omer)? ?no", r"login password",
                  r"internet password", r"grid|card number", r"ग्राहक आईडी|यूज़र आईडी")
_REDIRECT = _rx(r"redirecting (you )?(to|you to)", r"please (do not|don't|dont) (refresh|press back|close|"
                r"go back|click back)", r"do not (refresh|press (the )?back|close)", r"you will be redirected",
                r"transferring (you )?to", r"connecting to (your )?bank", r"processing your payment",
                r"secure payment (page|gateway)", r"कृपया (रिफ्रेश|बैक|वापस) न", r"पुनर्निर्देशित|रीडायरेक्ट")
_TERMS_TXT = _rx(r"terms (and|&|of) (conditions|use|service|sale)", r"\bt ?& ?c\b", r"privacy (policy|notice)",
                 r"i (have read and )?(agree|accept|consent)", r"user agreement", r"by (continuing|placing|"
                 r"signing|proceeding)", r"शर्तें|शर्तों|नियम और शर्तें|नियमों|सहमत|गोपनीयता नीति")
_BANK_HOST = _rx(r"(^|[.-])(hdfcbank|hdfc|icicibank|icici|onlinesbi|sbi|sbicard|axisbank|axis|kotak|kotakbank|"
                 r"yesbank|yesbankonline|idfcfirstbank|idfcbank|indusind|indusindbank|rblbank|pnbindia|pnb|canarabank|"
                 r"unionbankofindia|bankofbaroda|bobibanking|bankofindia|federalbank|bandhanbank|aubank|citibank|"
                 r"hsbc|americanexpress|barclays|wellsfargo|bankofamerica|netbanking|"
                 r"3dsecure|securecode|npci|centralbank|"
                 r"idbibank|southindianbank|karurvysyabank|dcbbank|tmb|kvb|jkbank|equitasbank|ujjivan|"
                 r"csb|dhanlaxmi|nainital|saraswat|cosmos)[.-]|bank\.|banking\.|netbanking|ebanking|"
                 r"(^|[.-])bank[a-z0-9-]*\.")
_PSP_HOST = _rx(r"razorpay", r"juspay", r"payu", r"cashfree", r"stripe", r"paytm", r"phonepe", r"billdesk",
                r"ccavenue", r"instamojo", r"pinelabs", r"worldline", r"checkout\.com", r"adyen", r"braintree",
                r"paypal", r"mobikwik", r"amazonpay", r"payzapp")
_PATH_3DS = _rx(r"/(acs|3ds|3d-?secure|challenge|authenticate|authentication|otp|secure-?code|issuer)(/|$|\.)")
_AMOUNT = re.compile(r"(?:₹|rs\.?|inr|usd|\$|€|£)\s?[\d,]+(?:\.\d{1,2})?|[\d,]+(?:\.\d{1,2})?\s?(?:₹|inr|rs\b)", re.I)
_LAST4 = re.compile(r"(?:x{2,}|\*{2,}|•{2,}|·{2,}|ending(?: in| with)?|last 4(?: digits)?(?: of)?|"
                    r"card (?:no\.?|number)? ?(?:ending)?)\s*[:\-]?\s*(?:x{0,4}|\*{0,4}|•{0,4})\s*(\d{4})\b", re.I)


# --------------------------------------------------------------------------------------------------------------
# signals


@dataclass(frozen=True)
class HandoffSignal:
    kind: HandoffKind
    confidence: float
    evidence: tuple[str, ...] = ()  # rule ids only, never page text
    mode: str = HandoffMode.USER_IN_PAGE
    blocking: bool = True
    nids: tuple[str, ...] = ()  # nodes involved (OTP boxes, CVV field, captcha widget, ...)
    origin_host: str = ""
    frame_hosts: tuple[str, ...] = ()
    amount: str = ""  # displayed to the user on the card only; never logged
    last4: str = ""

    @property
    def never_automate(self) -> bool:
        return self.mode == HandoffMode.NEVER_AUTOMATE

    def __repr__(self) -> str:  # amounts and last4 stay out of repr, so they stay out of logs
        return (f"HandoffSignal({self.kind.value}, conf={self.confidence:.2f}, "
                f"evidence={list(self.evidence)}, nids={len(self.nids)})")


class _Acc:
    """Accumulates weighted evidence per kind; confidence = noisy-or of the weights."""

    def __init__(self) -> None:
        self.w: dict[HandoffKind, list[tuple[float, str]]] = {}
        self.nids: dict[HandoffKind, list[str]] = {}

    def add(self, kind: HandoffKind, weight: float, tag: str, nids: Iterable[str] = ()) -> None:
        if (weight, tag) not in self.w.setdefault(kind, []):
            self.w[kind].append((weight, tag))
        ns = self.nids.setdefault(kind, [])
        for n in nids:
            if n and n not in ns:
                ns.append(n)

    def conf(self, kind: HandoffKind) -> float:
        p = 1.0
        for w, _ in self.w.get(kind, ()):
            p *= 1.0 - w
        return min(0.99, 1.0 - p)

    def tags(self, kind: HandoffKind) -> tuple[str, ...]:
        return tuple(t for _, t in self.w.get(kind, ()))


def _clip(s: str, n: int = 240) -> str:
    return (s or "")[:n]


def _node_text(n: Node) -> str:
    return _norm(" ".join(_clip(x) for x in (n.text, n.label, n.aria, n.title, n.nearby, n.placeholder) if x))


def _field_ident(n: Node) -> str:
    return _norm(" ".join(_clip(x, 80) for x in (n.name, n.ident, n.attr("formcontrolname"), n.attr("data-testid"),
                                                  n.attr("data-field"), n.attr("class"), n.autocomplete and
                                                  " ".join(n.autocomplete) or "")))


def _is_input(n: Node) -> bool:
    return n.kind == "field" or n.tag in ("input", "textarea", "edit") or n.role in ("textbox", "spinbutton")


def _visible(n: Node) -> bool:
    return bool(getattr(n, "visible", True))


def _frame_hosts(graph: FormGraph) -> tuple[str, ...]:
    hosts: list[str] = []
    for f in tuple(getattr(graph, "frames", ()) or ()):
        h = host_of(str(f))
        if h and h not in hosts:
            hosts.append(h)
    for n in graph.nodes:
        for cand in (n.frame_origin, n.attr("src"), n.attr("href") if n.kind == "frame" else ""):
            h = host_of(cand) if cand else ""
            if h and h not in hosts:
                hosts.append(h)
    return tuple(hosts)


def _otp_boxes(nodes: Sequence[Node]) -> list[Node]:
    """Visible one-char inputs; 4 to 8 of them in one frame form one OTP group."""
    return [n for n in nodes if _is_input(n) and _visible(n) and n.maxlength == 1 and n.input_type not in
            ("checkbox", "radio", "hidden")]


def detect_handoffs(graph: FormGraph, min_confidence: float = 0.0, include_hidden: bool = False) -> list[HandoffSignal]:
    """Every handoff the page shows, most likely first. Pure function of the graph.

    ``include_hidden`` also reads collapsed or not-yet-shown panels (an OTP step already in the DOM): for planning
    and corpus checks only. The machine uses the default, so a hidden OTP box never blocks a visible page."""
    nodes = tuple(graph.nodes)
    if include_hidden:
        import dataclasses
        nodes = tuple(dataclasses.replace(n, visible=True) for n in nodes)
    vis = [n for n in nodes if _visible(n)]
    top_host = host_of(graph.url_origin)
    fhosts = _frame_hosts(graph)
    all_hosts = (top_host,) + fhosts
    path = _norm(graph.url_path)
    texts = [_node_text(n) for n in vis]
    page = _norm(" ".join([graph.title or ""] + texts))[:30000]
    a = _Acc()

    amounts = _AMOUNT.findall(page)
    m4 = _LAST4.search(page)
    amount = amounts[0].strip() if amounts else ""
    last4 = m4.group(1) if m4 else ""

    threeds_txt = bool(_THREEDS.search(page))
    bank_host = any(_BANK_HOST.search(h) for h in all_hosts if h)
    psp_host = any(_PSP_HOST.search(h) for h in all_hosts if h)
    path_3ds = bool(_PATH_3DS.search(path))
    has_pw = any(_is_input(n) and _visible(n) and n.input_type == "password" for n in nodes)

    # ---------------------------------------------------------------- CAPTCHA (highest priority)
    for n in nodes:  # captcha nodes count even when the widget iframe is "invisible"; challenge popups hide.
        if n.kind == "captcha":
            a.add(K.CAPTCHA, 0.9 if _visible(n) else 0.55, "node:captcha", (n.nid,))
        elif n.kind == "frame" or n.tag == "iframe":
            src = _norm(" ".join([n.attr("src"), n.frame_origin, n.title, n.ident, n.name, n.attr("class")]))
            if _CAPTCHA_HOST.search(src) or _CAPTCHA_ID.search(src):
                a.add(K.CAPTCHA, 0.85 if _visible(n) else 0.5, "frame:captcha", (n.nid,))
        elif _CAPTCHA_ID.search(_field_ident(n)) and (n.kind in ("button", "text", "field") or n.tag in
                                                      ("div", "textarea")):
            ident = _field_ident(n)
            if re.search(r"terms|notice|badge|legal|policy|disclaimer|branding", ident + " " + _node_text(n)[:120]):
                a.add(K.CAPTCHA, 0.1, "ident:captcha_notice")
            elif "g-recaptcha-response" in ident and not _visible(n):
                a.add(K.CAPTCHA, 0.45, "field:captcha_response_hidden", (n.nid,))
            else:
                a.add(K.CAPTCHA, 0.7, "ident:captcha", (n.nid,))
    for h in all_hosts:
        if h and _CAPTCHA_HOST.search(h):
            a.add(K.CAPTCHA, 0.8, "host:captcha")
    ct = _CAPTCHA_TXT.search(page)
    if ct:
        notice = re.search(r"protected by|this (site|page) is protected|privacy|terms", page[max(0, ct.start() - 60):
                                                                                ct.end() + 60])
        a.add(K.CAPTCHA, 0.15 if notice else 0.6, "text:captcha_notice" if notice else "text:captcha")
    if _CAPTCHA_ID.search(path):
        a.add(K.CAPTCHA, 0.3, "path:captcha")

    # ---------------------------------------------------------------- OTP family
    otp_nodes: list[Node] = []
    for n in vis:
        if not _is_input(n) or n.input_type in ("password", "checkbox", "radio", "hidden", "file"):
            continue
        ident = _field_ident(n)
        txt = _norm(" ".join([n.label, n.aria, n.placeholder, n.title, n.nearby]))
        if "one-time-code" in n.autocomplete:
            otp_nodes.append(n)
        elif _OTP_FIELD.search(ident) or _OTP_FIELD.search(txt):
            if not re.search(r"pin ?code|postal|zip|pincode|पिन ?कोड", ident + " " + txt):
                otp_nodes.append(n)
        # password-typed OTP fields (many banks mask the OTP) are caught below by their ident.
    for n in vis:
        if _is_input(n) and n.input_type == "password" and (
                "one-time-code" in n.autocomplete or _OTP_FIELD.search(_field_ident(n)) or
                _OTP_FIELD.search(_norm(" ".join([n.label, n.aria, n.placeholder])))):
            otp_nodes.append(n)
    boxes = _otp_boxes(vis)
    box_group = len(boxes) >= 4 and len(boxes) <= 8
    if box_group:
        for b in boxes:
            if b not in otp_nodes:
                otp_nodes.append(b)
    # grouped OTP shown by the observer
    for g in getattr(graph, "groups", ()) or ():
        if getattr(g, "kind", "") == "otp":
            box_group = True
            for nid in g.nids:
                nn = graph.node(nid)
                if nn is not None and nn not in otp_nodes:
                    otp_nodes.append(nn)
    otp_text = bool(_OTP_WORD.search(page))
    otp_nids = tuple(n.nid for n in otp_nodes)
    if otp_nodes:
        strong_field = any("one-time-code" in n.autocomplete or _OTP_FIELD.search(_field_ident(n)) for n in otp_nodes)
        a.add(K.OTP, 0.75 if strong_field else 0.55, "field:otp", otp_nids)
        if box_group:
            a.add(K.OTP, 0.6, "group:otp_boxes", otp_nids)
        if otp_text:
            a.add(K.OTP, 0.45, "text:otp")
    elif otp_text and re.search(r"enter|type|sent|bheja|दर्ज|भेजा|एंटर", page):
        a.add(K.OTP, 0.35, "text:otp_only")  # text without visible field: weak (decoy / sms notice)

    # 3-DS: bank challenge with OTP field, or app approval with no field at all
    ds_ev = 0.0
    if threeds_txt:
        a.add(K.THREEDS_OTP, 0.55, "text:3ds")
        a.add(K.THREEDS_APP, 0.55, "text:3ds")
        ds_ev += 1
    if bank_host:
        a.add(K.THREEDS_OTP, 0.25, "host:bank")
        a.add(K.THREEDS_APP, 0.25, "host:bank")
    if path_3ds:
        a.add(K.THREEDS_OTP, 0.2, "path:3ds")
        a.add(K.THREEDS_APP, 0.2, "path:3ds")
    if amount and last4:
        a.add(K.THREEDS_OTP, 0.3, "text:amount_last4")
        a.add(K.THREEDS_APP, 0.3, "text:amount_last4")
    elif amount or last4:
        a.add(K.THREEDS_OTP, 0.08, "text:amount_or_last4")
    if otp_nodes:
        # an OTP field next to 3-DS evidence is a bank challenge, not a login OTP
        if ds_ev or (amount and last4) or bank_host:
            a.add(K.THREEDS_OTP, 0.55, "field:otp_with_3ds_context", otp_nids)
    else:
        a.w.pop(K.THREEDS_OTP, None)  # no field -> only the app variant can apply
    approval = bool(_APP_APPROVAL.search(page))
    bank_app = bool(re.search(r"(bank|banking|mobile|upi) app|registered (device|phone|mobile)", page))
    if approval:
        a.add(K.THREEDS_APP, 0.4, "text:app_approval")
        if bank_app:
            a.add(K.THREEDS_APP, 0.2, "text:bank_app")
        if amount:
            a.add(K.THREEDS_APP, 0.15, "text:amount")
    if otp_nodes:
        a.w.pop(K.THREEDS_APP, None)
    elif not approval and not threeds_txt:
        a.w.pop(K.THREEDS_APP, None)
    elif _UPI_WORD.search(page) and not threeds_txt and not bank_host:
        a.w.pop(K.THREEDS_APP, None)  # an approval on a UPI page is the UPI kind
    if a.conf(K.THREEDS_OTP) >= 0.6:
        a.w.pop(K.OTP, None)  # the specific kind replaces the generic one
    if a.conf(K.THREEDS_APP) >= 0.6 and not otp_nodes:
        a.w.pop(K.OTP, None)

    # ---------------------------------------------------------------- CVV
    cvv_nodes = []
    for n in vis:
        if not _is_input(n) or n.input_type in ("checkbox", "radio", "hidden"):
            continue
        ident = _field_ident(n)
        txt = _norm(" ".join([n.label, n.aria, n.placeholder, n.title]))
        if "cc-csc" in n.autocomplete or _CVV_FIELD.search(ident) or _CVV_FIELD.search(txt):
            cvv_nodes.append(n)
    for n in nodes:  # per-field PSP iframes: the CVC lives in its own frame; title / name tell which
        if n.kind == "frame" or n.tag == "iframe":
            fx = _norm(" ".join([n.title, n.name, n.ident, n.aria, n.label]))
            if _CVV_FIELD.search(fx) or re.search(r"verification[_ -]?value|\bcvn\b|security ?code", fx):
                cvv_nodes.append(n)
    if cvv_nodes:
        strong = any("cc-csc" in n.autocomplete for n in cvv_nodes)
        a.add(K.CVV, 0.95 if strong else 0.85, "field:cvv", (n.nid for n in cvv_nodes))

    # ---------------------------------------------------------------- UPI
    upi = bool(_UPI_WORD.search(page))
    qr_nodes = [n for n in nodes if (n.tag in ("canvas", "svg", "img", "image") or n.role in ("img", "image")) and
                re.search(r"\bqr\b|qrcode|qr-code|upi", _norm(" ".join([n.aria, n.title, n.ident, n.name, n.label,
                                                                        n.attr("alt"), n.attr("class"), n.text])))]
    if qr_nodes:
        pay_ctx = upi or psp_host or bool(amount)
        a.add(K.UPI_QR, 0.6 if pay_ctx else 0.1, "node:qr", (n.nid for n in qr_nodes))
        if upi:
            a.add(K.UPI_QR, 0.3, "text:upi")
    if _QR.search(page) and upi:
        a.add(K.UPI_QR, 0.5, "text:qr_upi")
    elif _QR.search(page) and re.search(r"scan", page) and (amount or psp_host):
        a.add(K.UPI_QR, 0.35, "text:scan_pay")
    if upi and _UPI_PENDING.search(page) and not (a.conf(K.UPI_QR) >= 0.8):
        a.add(K.UPI_APPROVAL, 0.6, "text:upi_pending")
        if psp_host or amount:
            a.add(K.UPI_APPROVAL, 0.15, "ctx:psp_or_amount")
    elif upi and _UPI_PENDING.search(page):
        a.add(K.UPI_APPROVAL, 0.3, "text:upi_pending")
    for n in vis:  # "Enter UPI PIN in your app" style notices on gateway pages
        if upi and re.search(r"intent|upi.?app|pay.?using", _field_ident(n) + " " + _norm(n.text)) and \
                n.kind == "button":
            a.add(K.UPI_APPROVAL, 0.2, "button:upi_app", (n.nid,))
    if upi and approval and not otp_nodes:
        a.add(K.UPI_APPROVAL, 0.3, "text:upi_app_approval")
        if not threeds_txt:
            a.w.pop(K.THREEDS_APP, None)

    # ---------------------------------------------------------------- Passkey
    pk_tok = [n for n in vis if "webauthn" in n.autocomplete]
    pk_text = bool(_PASSKEY.search(page))
    pk_btn = [n for n in vis if n.kind == "button" and _PASSKEY.search(_node_text(n))]
    if pk_tok:
        a.add(K.PASSKEY, 0.25, "autocomplete:webauthn", (n.nid for n in pk_tok))
    if pk_btn:
        a.add(K.PASSKEY, 0.45, "button:passkey", (n.nid for n in pk_btn))
    if pk_text and not pk_btn:
        a.add(K.PASSKEY, 0.25, "text:passkey")
    if _PASSKEY_WAIT.search(page):
        a.add(K.PASSKEY, 0.55, "text:passkey_wait")
    if a.conf(K.PASSKEY) and not (has_pw or any(n.autocomplete and "username" in n.autocomplete for n in vis)):
        a.add(K.PASSKEY, 0.2, "no_other_login_field")

    # ---------------------------------------------------------------- Social login
    host_social = any(_SOCIAL_HOST.search(h) for h in [top_host] + list(fhosts) if h) and top_host not in (
        "github.com",) or (top_host == "github.com" and "/login" in path)
    soc_btns = [n for n in vis if n.kind in ("button", "text") and _SOCIAL_BTN.search(_node_text(n))]
    other_login = [n for n in vis if _is_input(n) and (n.input_type in ("password", "email", "tel") or
                                                       "username" in n.autocomplete or "email" in n.autocomplete)]
    if soc_btns:
        a.add(K.SOCIAL_LOGIN, 0.5 if not other_login else 0.25, "button:social", (n.nid for n in soc_btns))
    if host_social and re.search(r"sign ?in|log ?in|choose an account|email or phone|use your .{0,20}account|"
                                 r"continue to", page):
        a.add(K.SOCIAL_LOGIN, 0.85, "host:social_provider")
    elif host_social:
        a.add(K.SOCIAL_LOGIN, 0.4, "host:social_provider")

    # ---------------------------------------------------------------- Magic link
    if _MAGIC.search(page):
        no_code = not otp_nodes
        a.add(K.MAGIC_LINK, 0.5 if no_code else 0.3, "text:magic_link")
        if no_code and not has_pw and not any(_is_input(n) and n.input_type in ("email", "text", "tel") and
                                              not n.has_value for n in vis):
            a.add(K.MAGIC_LINK, 0.3, "no_input")
    elif any(_is_input(n) and n.input_type == "email" for n in vis) and re.search(r"email me|send (me )?(a )?(link|"
                                                                               r"code)|passwordless", page):
        a.add(K.MAGIC_LINK, 0.35, "text:email_link_offer")

    # ---------------------------------------------------------------- file upload
    files = [n for n in vis if n.kind == "file" or n.input_type == "file" or n.attr("accept")]
    if files:
        a.add(K.FILE_UPLOAD, 0.9, "node:file", (n.nid for n in files))
    elif _FILE_TXT.search(page):
        a.add(K.FILE_UPLOAD, 0.4, "text:upload")
    if files and _FILE_TXT.search(page):
        a.add(K.FILE_UPLOAD, 0.05, "text:upload")

    # ---------------------------------------------------------------- geolocation
    if _GEO_TXT.search(page):
        typed_loc = [n for n in vis if _is_input(n) and re.search(r"pin ?code|pincode|postal|zip|city|area|address|"
                                                               r"locality|search|पिन|शहर", _norm(" ".join(
                                                                   [n.label, n.placeholder, n.name, n.aria])))]
        a.add(K.GEOLOCATION, 0.4 if typed_loc else 0.65, "text:geolocation")
        for n in vis:
            if n.kind == "button" and _GEO_TXT.search(_node_text(n)):
                a.add(K.GEOLOCATION, 0.1, "button:geolocation", (n.nid,))

    # ---------------------------------------------------------------- age gate
    if _AGE.search(page):
        btns = [n for n in vis if n.kind == "button" or n.input_type in ("checkbox", "radio")]
        a.add(K.AGE_GATE, 0.6 if btns else 0.4, "text:age")
        if re.search(r"date of birth|dob|जन्म", page) or any(n.input_type == "date" for n in vis):
            a.add(K.AGE_GATE, 0.15, "field:dob")

    # ---------------------------------------------------------------- net banking / bank page
    nb = bool(_NETBANK.search(page))
    bank_login = bool(_BANK_LOGIN.search(page))
    if (nb or bank_host) and bank_login and (has_pw or bank_host):
        a.add(K.NETBANKING, 0.6, "text:netbanking_login")
        if bank_host:
            a.add(K.NETBANKING, 0.3, "host:bank")
        if has_pw:
            a.add(K.NETBANKING, 0.2, "field:password_on_bank")
    elif nb and bank_host and has_pw:
        a.add(K.NETBANKING, 0.7, "host:bank_netbanking")
    if bank_host and not threeds_txt:
        a.add(K.BANK_PAGE, 0.45, "host:bank")
    if _REDIRECT.search(page):
        a.add(K.BANK_PAGE, 0.45, "text:redirecting")
        if psp_host or bank_host:
            a.add(K.BANK_PAGE, 0.15, "ctx:psp_or_bank")
    if a.conf(K.NETBANKING) >= 0.6:
        a.w.pop(K.BANK_PAGE, None)

    # ---------------------------------------------------------------- terms
    term_boxes = [n for n in vis if n.input_type == "checkbox" and not n.checked and _TERMS_TXT.search(_node_text(n))]
    term_roles = [n for n in vis if n.role in ("checkbox", "switch") and not n.checked and _TERMS_TXT.search(
        _node_text(n))]
    tb = {n.nid: n for n in term_boxes + term_roles}
    for n in tb.values():
        required = n.attr("required") not in ("", "false") or n.attr("aria-required") == "true"
        marketing = re.search(r"offers|promotion|newsletter|marketing|updates|whatsapp|sms|उपहार|ऑफ़र", _node_text(n))
        if marketing and not _TERMS_TXT.search(re.sub(r"offers|newsletter|marketing", "", _node_text(n))):
            continue
        a.add(K.TERMS, 0.75 if required else 0.55, "checkbox:terms", (n.nid,))
    if not tb:
        accept_btn = [n for n in vis if n.kind == "button" and re.search(r"^(i )?(agree|accept)( (and|&) "
                                                                          r"(continue|proceed))?$|सहमत", _node_text(n))]
        if accept_btn and _TERMS_TXT.search(page):
            a.add(K.TERMS, 0.6, "button:accept_terms", (n.nid for n in accept_btn))

    # ---------------------------------------------------------------- build signals
    out: list[HandoffSignal] = []
    for kind in a.w:
        c = a.conf(kind)
        if c <= 0 or c < min_confidence:
            continue
        plan = PLANS[kind]
        out.append(HandoffSignal(
            kind=kind, confidence=round(c, 3), evidence=a.tags(kind), mode=plan.mode, blocking=plan.blocking,
            nids=tuple(a.nids.get(kind, ())), origin_host=top_host, frame_hosts=fhosts,
            amount=amount if kind in (K.THREEDS_OTP, K.THREEDS_APP, K.UPI_APPROVAL, K.UPI_QR, K.BANK_PAGE,
                                      K.NETBANKING, K.CVV) else "",
            last4=last4 if kind in (K.THREEDS_OTP, K.THREEDS_APP, K.CVV) else ""))
    out.sort(key=lambda s: (-s.confidence, PRIORITY.index(s.kind)))
    return out


ACTIONABLE = 0.5  # below this a signal is information, not a reason to stop


# Handled inside the flow, not as a reason to stop the page: a CVV box is filled through the wallet's secure input
# when the user confirms, and terms are accepted on the confirmation card. They still show up in detect_handoffs().
INLINE_KINDS = frozenset({K.CVV, K.TERMS})


def primary_handoff(graph: FormGraph, min_confidence: float = ACTIONABLE,
                    include_inline: bool = False) -> Optional[HandoffSignal]:
    """The one page-level handoff the machine should stop for now, or None (ties go by PRIORITY order)."""
    sigs = [s for s in detect_handoffs(graph, min_confidence)
            if (s.blocking or s.kind == K.GEOLOCATION) and (include_inline or s.kind not in INLINE_KINDS)]
    return sigs[0] if sigs else None


def inline_handoffs(graph: FormGraph, min_confidence: float = ACTIONABLE) -> list[HandoffSignal]:
    """CVV and terms signals on a page: steps the user completes at confirmation, not reasons to halt the run."""
    return [s for s in detect_handoffs(graph, min_confidence) if s.kind in INLINE_KINDS]


def plan_for(kind: HandoffKind) -> HandoffPlan:
    return PLANS[kind]


def own_page_kinds(kind: HandoffKind) -> frozenset[PageKind]:
    return frozenset(PLANS[kind].own_pages)


def handoff_control_kind(kind: HandoffKind) -> Control:
    """Build a Control(kind='handoff') for a button that starts a handoff (Continue with Google, Use passkey)."""
    return Control(nid="", kind="handoff", handoff=kind, confidence=0.7, evidence=("handoff",))


def page_fingerprint(graph: FormGraph) -> str:
    """Structure-only hash (nids, kinds, roles, visibility, input types). No text and no values go in."""
    h = hashlib.sha256()
    h.update((graph.url_origin + "|" + graph.url_path).encode())
    for n in graph.nodes:
        h.update(f"{n.nid}|{n.kind}|{n.role}|{n.input_type}|{int(_visible(n))}|{int(n.disabled)}\n".encode())
    return h.hexdigest()[:16]


# --------------------------------------------------------------------------------------------------------------
# the card the user sees: static strings only (page text can never reach it)


@dataclass(frozen=True)
class HandoffCard:
    kind: HandoffKind
    title: str
    body: str
    title_hi: str
    body_hi: str
    origin_host: str
    amount: str = ""
    last4: str = ""
    cancellable: bool = True
    capture_paused: bool = True

    def __repr__(self) -> str:
        return f"HandoffCard({self.kind.value}, host={self.origin_host})"


_CARD_TEXT = {
    K.OTP: ("Enter the OTP yourself", "Type the code in the page. Nimbus will not read it.",
            "OTP खुद दर्ज करें", "कोड पेज में खुद डालें। Nimbus इसे नहीं पढ़ेगा।"),
    K.PASSKEY: ("Approve with your passkey", "Use your fingerprint, face or security key when the browser asks.",
                "पासकी से मंज़ूर करें", "ब्राउज़र पूछे तो फ़िंगरप्रिंट, चेहरा या सिक्योरिटी की इस्तेमाल करें।"),
    K.SOCIAL_LOGIN: ("Sign in with your account", "Finish the sign-in popup yourself.",
                     "अपने खाते से साइन इन करें", "साइन-इन पॉपअप खुद पूरा करें।"),
    K.MAGIC_LINK: ("Open the sign-in link", "Open the link sent to your email, then come back.",
                   "साइन-इन लिंक खोलें", "ईमेल पर भेजा गया लिंक खोलें, फिर वापस आएँ।"),
    K.CAPTCHA: ("Solve the check yourself", "Nimbus never solves CAPTCHAs. It will wait.",
                "जाँच खुद पूरी करें", "Nimbus कभी CAPTCHA हल नहीं करता। वह इंतज़ार करेगा।"),
    K.UPI_APPROVAL: ("Approve in your UPI app", "Check the amount and approve the request in your UPI app.",
                     "UPI ऐप में मंज़ूर करें", "राशि जाँचें और UPI ऐप में अनुरोध मंज़ूर करें।"),
    K.UPI_QR: ("Scan to pay", "Scan the QR with your UPI app and check the amount before you approve.",
               "स्कैन करके भुगतान करें", "UPI ऐप से QR स्कैन करें और मंज़ूरी से पहले राशि जाँचें।"),
    K.THREEDS_OTP: ("Bank verification", "Enter the bank OTP yourself. Nimbus will not read it.",
                    "बैंक सत्यापन", "बैंक का OTP खुद दर्ज करें। Nimbus इसे नहीं पढ़ेगा।"),
    K.THREEDS_APP: ("Approve in your bank app", "Approve the payment in your bank app, then come back.",
                    "बैंक ऐप में मंज़ूर करें", "बैंक ऐप में भुगतान मंज़ूर करें, फिर वापस आएँ।"),
    K.CVV: ("Enter the card CVV", "Type the CVV in the secure Nimbus box. The page and the model never see it.",
            "कार्ड का CVV दर्ज करें", "CVV सुरक्षित Nimbus बॉक्स में डालें। पेज और मॉडल इसे नहीं देखते।"),
    K.FILE_UPLOAD: ("Choose the file yourself", "Pick the file to upload. Nimbus will not choose files.",
                    "फ़ाइल खुद चुनें", "अपलोड की फ़ाइल चुनें। Nimbus फ़ाइल नहीं चुनता।"),
    K.GEOLOCATION: ("Location access", "Allow or deny location access yourself, or type the address.",
                    "लोकेशन अनुमति", "लोकेशन की अनुमति खुद दें या मना करें, या पता टाइप करें।"),
    K.AGE_GATE: ("Age confirmation", "Confirm your age yourself.", "आयु की पुष्टि", "अपनी आयु की पुष्टि खुद करें।"),
    K.NETBANKING: ("Bank login", "Log in at your bank yourself. Nimbus never types bank credentials.",
                   "बैंक लॉगिन", "बैंक में खुद लॉगिन करें। Nimbus बैंक के क्रेडेंशियल नहीं डालता।"),
    K.BANK_PAGE: ("Bank page", "You are on a bank or gateway page. Continue yourself.",
                  "बैंक पेज", "आप बैंक या गेटवे पेज पर हैं। खुद आगे बढ़ें।"),
    K.TERMS: ("Terms and conditions", "Read and accept the terms yourself, or tell Nimbus to stop.",
              "नियम और शर्तें", "नियम पढ़कर खुद स्वीकार करें, या Nimbus को रोकने को कहें।"),
}


def build_card(signal: HandoffSignal) -> HandoffCard:
    t, b, th, bh = _CARD_TEXT[signal.kind]
    return HandoffCard(kind=signal.kind, title=t, body=b, title_hi=th, body_hi=bh, origin_host=signal.origin_host,
                       amount=signal.amount, last4=signal.last4)


# --------------------------------------------------------------------------------------------------------------
# action guard


@dataclass(frozen=True)
class ActionVerdict:
    allowed: bool
    reason: str = ""


def guard_action(signal: Optional[HandoffSignal], op: str, role: str = "", nid: str = "") -> ActionVerdict:
    """May the agent do ``op`` while ``signal`` is open? Wait-type ops only. CAPTCHA allows nothing but waiting."""
    if op in FORBIDDEN_ALWAYS:
        return ActionVerdict(False, "forbidden_op")
    if signal is None:
        if op == "fill_wallet" and role in ("cc-csc", "pay.card.cvv", "cvv"):
            return ActionVerdict(False, "cvv_secure_input_only")
        return ActionVerdict(True)
    plan = PLANS[signal.kind]
    if signal.kind == K.CVV and op == "fill_wallet" and role in ("cc-csc", "pay.card.cvv", "cvv"):
        return ActionVerdict(False, "cvv_secure_input_only")
    if op in plan.agent_may:
        return ActionVerdict(True)
    if signal.kind == K.CVV and op in ("fill_wallet", "fill_intent", "click", "choose"):
        # other card fields may still be filled by the wallet; only the CVV box itself is protected
        return ActionVerdict(nid not in signal.nids and role not in ("cc-csc", "cvv"), "cvv_field_protected")
    return ActionVerdict(False, f"handoff_{signal.kind.value.lower()}_user_only")


def guard_for(signal: Optional[HandoffSignal], action: Action) -> ActionVerdict:
    return guard_action(signal, action.op, action.role, action.nid)


# --------------------------------------------------------------------------------------------------------------
# CVV: only through the wallet's secure input


class _SecureInputWallet(Protocol):
    def request_secure_input(self, handle: str, role: str, target: FieldRef, hint: str = "") -> Any: ...


def request_cvv_secure_input(wallet: _SecureInputWallet, signal: HandoffSignal, handle: str, target: FieldRef,
                             hint: str = "") -> Any:
    """Ask the wallet to open its native secure box for the CVV. Returns the wallet's FillTicket (a nonce, never
    the value). The model, the page text and this module never hold the CVV. Refuses non-CVV signals."""
    if signal.kind != K.CVV:
        raise ValueError("secure input is for CVV handoffs only")
    if target.nid not in signal.nids:
        raise ValueError("target is not the detected CVV field")
    return wallet.request_secure_input(handle, "cc-csc", target, hint)


# --------------------------------------------------------------------------------------------------------------
# the wait loop


class CaptureControl(Protocol):
    def pause_capture(self) -> None: ...

    def resume_capture(self) -> None: ...

    def set_screenshots_disabled(self, disabled: bool) -> None: ...


class RecordingCapture:
    """Default CaptureControl: tracks the state so tests and callers can assert it."""

    def __init__(self) -> None:
        self.paused = False
        self.screenshots_disabled = False
        self.history: list[str] = []

    def pause_capture(self) -> None:
        self.paused = True
        self.history.append("pause")

    def resume_capture(self) -> None:
        self.paused = False
        self.history.append("resume")

    def set_screenshots_disabled(self, disabled: bool) -> None:
        self.screenshots_disabled = bool(disabled)
        self.history.append("shots_off" if disabled else "shots_on")


class CancelToken:
    def __init__(self) -> None:
        self._ev = threading.Event()

    def cancel(self) -> None:
        self._ev.set()

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()

    def wait(self, timeout: float) -> bool:
        return self._ev.wait(timeout)


@dataclass(frozen=True)
class HandoffOutcome:
    status: str  # resumed | cancelled | superseded | abandoned
    kind: HandoffKind
    polls: int = 0
    waited_s: float = 0.0
    next_page: Optional[PageKind] = None
    superseded_by: Optional[HandoffSignal] = None
    requires_reverify: bool = True  # after any handoff the engine re-reads cart, total and origin before pay
    reason: str = ""

    @property
    def may_click_pay(self) -> bool:  # structural: no outcome ever authorises a pay click
        return False

    @property
    def resumed(self) -> bool:
        return self.status == "resumed"


class _SysClock:
    def now(self) -> float:
        import time
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        import time
        time.sleep(seconds)


class HandoffWaiter:
    """Waits for the user to finish a handoff. No code path in here can click, type or fill.

    ``observe``       () -> FormGraph. Called each poll; the graph is hashed and inspected, never stored or sent.
    ``page_kind_of``  optional FormGraph -> PageKind|None (the engine's StepDetector). Without it, the loop resumes
                      when the handoff of this kind is gone and the page structure changed.
    ``abandon_after`` seconds; ends in status 'abandoned' (never in a pay click). None waits until cancelled.
    """

    def __init__(self, observe: Callable[[], FormGraph], page_kind_of: Optional[Callable[[FormGraph],
                 Optional[PageKind]]] = None, *, capture: Optional[CaptureControl] = None,
                 cancel: Optional[CancelToken] = None, clock: Any = None, poll_interval: float = 0.5,
                 abandon_after: Optional[float] = 1800.0, stable_polls: int = 2, remind_every: float = 90.0,
                 notify: Optional[Callable[[HandoffCard], None]] = None, min_confidence: float = ACTIONABLE,
                 on_event: Optional[Callable[[str, HandoffKind], None]] = None) -> None:
        self.observe = observe
        self.page_kind_of = page_kind_of
        self.capture = capture or RecordingCapture()
        self.cancel = cancel or CancelToken()
        self.clock = clock or _SysClock()
        self.poll_interval = max(0.01, poll_interval)
        self.abandon_after = abandon_after
        self.stable_polls = max(1, stable_polls)
        self.remind_every = remind_every
        self.notify = notify
        self.min_confidence = min_confidence
        self.on_event = on_event

    def _emit(self, ev: str, kind: HandoffKind) -> None:
        if self.on_event:
            try:
                self.on_event(ev, kind)
            except Exception:
                pass

    def wait(self, signal: HandoffSignal, expected_next: Optional[Iterable[PageKind]] = None) -> HandoffOutcome:
        kind = signal.kind
        plan = PLANS[kind]
        expect = frozenset(expected_next) if expected_next is not None else frozenset(plan.expected_next)
        own = frozenset(plan.own_pages)
        start = self.clock.now()
        base_fp: Optional[str] = None
        stable = 0
        polls = 0
        last_remind = start
        self.capture.pause_capture()
        self.capture.set_screenshots_disabled(True)
        try:
            self._notify(signal)
            self._emit("handoff_started", kind)
            while True:
                if self.cancel.cancelled:
                    self._emit("handoff_cancelled", kind)
                    return HandoffOutcome("cancelled", kind, polls, self.clock.now() - start, reason="user_cancelled")
                now = self.clock.now()
                if self.abandon_after is not None and now - start >= self.abandon_after:
                    self._emit("handoff_abandoned", kind)
                    return HandoffOutcome("abandoned", kind, polls, now - start, reason="wait_limit")
                if self.remind_every and now - last_remind >= self.remind_every:
                    last_remind = now
                    self._notify(signal)
                try:
                    graph = self.observe()
                except Exception:  # page navigating, extension reconnecting: no information, keep waiting
                    graph = None
                polls += 1
                if graph is not None:
                    fp = page_fingerprint(graph)
                    if base_fp is None:
                        base_fp = fp
                    sigs = detect_handoffs(graph, self.min_confidence)
                    same = [s for s in sigs if s.kind == kind]
                    other = [s for s in sigs if s.kind != kind and s.blocking and s.kind not in
                             (K.CVV, K.TERMS)]
                    kind_page = self.page_kind_of(graph) if self.page_kind_of else None
                    still_here = bool(same) or (kind_page in own if kind_page else False)
                    if still_here:
                        stable = 0
                    elif other and (kind_page is None or kind_page not in expect):
                        self._emit("handoff_superseded", kind)
                        return HandoffOutcome("superseded", kind, polls, now - start, superseded_by=other[0])
                    else:
                        if self.page_kind_of is not None:
                            ok = kind_page is not None and (not expect or kind_page in expect) and \
                                 kind_page not in own and kind_page != PageKind.unknown
                        else:
                            ok = fp != base_fp
                        stable = stable + 1 if ok else 0
                        if stable >= self.stable_polls:
                            self._emit("handoff_resumed", kind)
                            return HandoffOutcome("resumed", kind, polls, now - start, next_page=kind_page)
                if isinstance(self.clock, _SysClock):
                    self.cancel.wait(self.poll_interval)  # wakes the moment the user cancels
                else:
                    self.clock.sleep(self.poll_interval)
        finally:
            self.capture.set_screenshots_disabled(False)
            self.capture.resume_capture()

    def _notify(self, signal: HandoffSignal) -> None:
        if self.notify:
            try:
                self.notify(build_card(signal))
            except Exception:
                pass
