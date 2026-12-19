"""Scam check and remote-access guard.

Two jobs, both aimed at people who are being pressured by someone else:

1. "Is this a scam?"  Looks at a message (selected text, the clipboard, or a screenshot of the screen), runs cheap local
   heuristics first (urgency, gift cards, fake tech support, bank impersonation, lookalike links...), optionally asks the
   user's own model to look too, and answers in ONE plain sentence with a red / amber / green verdict card.

2. Remote-access guard.  Watches for AnyDesk, TeamViewer, Quick Assist, RustDesk and friends starting, and shows a big
   plain-language warning with "End session" and, if the user set a trusted contact, a DRAFT message to that person.
   Nothing is ever sent by Nimbus: the draft goes to the clipboard and a compose window, and the user presses Send.

Everything that touches the OS goes through small functions (processes, clipboard, screenshot) so tests can replace them.
No network access happens here except through the model hook that the daemon installs (the user's own configured model).
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"

SAFE_LINE = "I found no warning signs, but never share codes or pay anyone who is rushing you."

# ================================================================ heuristics

# (name, weight, pattern). Weights add up; a few strong signals together are enough for "scam".
SIGNALS: list[tuple[str, int, re.Pattern]] = [(n, w, re.compile(p, re.I)) for n, w, p in [
    ("urgency", 14, r"\b(act now|immediately|right away|urgent(?:ly)?|within (?:the next )?\d+ ?(?:hours?|hrs?|minutes?|mins?)|"
                    r"last (?:chance|warning)|final (?:notice|warning|reminder)|expires? (?:today|soon|in)|"
                    r"(?:will|to) be (?:suspended|blocked|closed|terminated|locked|deactivated)|"
                    r"avoid (?:suspension|penalt(?:y|ies)|legal action|arrest)|don'?t delay|time is running out)\b"),
    ("gift_cards", 40, r"\b(?:gift ?cards?|itunes card|google play card|steam card|amazon card|vanilla card|"
                       r"scratch (?:the )?(?:card|code)|read (?:me )?the (?:card )?(?:code|numbers?))\b"),
    ("odd_payment", 28, r"\b(?:wire transfer|western union|moneygram|bitcoin|btc|crypto(?:currency)?|usdt|bitcoin atm|"
                        r"pay (?:in|with|by) (?:crypto|bitcoin|gift)|processing fee|release fee|customs fee|"
                        r"redelivery fee|advance fee|send (?:the )?money)\b"),
    ("fake_support", 38, r"\b(?:your (?:computer|pc|laptop|device|windows|mac|phone) (?:is|has been|was) (?:infected|hacked|compromised|"
                         r"blocked|at risk)|virus(?:es)? (?:detected|found|alert)|trojan|malware (?:detected|found)|"
                         r"(?:microsoft|windows|apple|google|amazon|norton|mcafee) (?:tech(?:nical)? )?support|"
                         r"call (?:us |now |this number |our )?(?:toll[- ]?free|helpline|support|technician)|"
                         r"do not (?:restart|shut ?down|turn off|close) (?:your )?(?:computer|pc|this)|"
                         r"security (?:alert|warning)[: ]|refund (?:department|team)|accidentally (?:refunded|overpaid))\b"),
    ("remote_install", 40, r"\b(?:install|download|open|run|start)\s+(?:the\s+)?(?:anydesk|any desk|teamviewer|team viewer|"
                           r"quick ?assist|rustdesk|ultraviewer|supremo|ammyy|screen ?connect|remote (?:access|support|desktop) "
                           r"(?:app|tool|software|program))\b|\bgive (?:me|us|them) (?:remote )?access\b"),
    ("bank_impersonation", 22, r"\b(?:(?:your )?(?:bank )?account (?:has been |is |was |will be )?(?:locked|suspended|blocked|"
                               r"frozen|restricted|compromised|limited)|unusual (?:activity|sign[- ]?in|login|transaction)|"
                               r"suspicious (?:activity|transaction|login|sign[- ]?in)|unauthori[sz]ed (?:transaction|access|login|payment)|"
                               r"verify your (?:account|identity|details|card|kyc)|update your (?:kyc|pan|aadhaar|bank|card|payment)|"
                               r"kyc (?:is |will be )?(?:pending|expired?|incomplete|expiring)|confirm your (?:account|card|identity|payment details)|"
                               r"card (?:has been |is |was )?(?:blocked|suspended|deactivated))\b"),
    ("asks_secrets", 36, r"\b(?:share|send|give|tell|provide|enter|reply with|read out)\b[^.\n]{0,25}\b(?:otp|one[- ]time (?:password|code)|"
                         r"verification code|security code|cvv|cvc|pin|password|passcode|card number|net ?banking|"
                         r"seed phrase|recovery phrase|aadhaar|ssn|social security)\b"),
    ("prize", 26, r"\b(?:you(?:'ve| have)? (?:won|been selected|are the (?:lucky )?winner)|congratulations[!,. ]+you|"
                  r"lottery|lucky draw|claim your (?:prize|reward|gift|refund|winnings)|free (?:iphone|gift|prize)|"
                  r"unclaimed (?:funds|money|package|reward)|inheritance|beneficiary)\b"),
    ("authority_threat", 28, r"\b(?:arrest warrant|legal action (?:will|is|has)|you will be arrested|police (?:case|complaint)|"
                             r"(?:irs|tax department|income tax|customs|cbi|narcotics|immigration|fbi|interpol|cyber ?crime) "
                             r"(?:officer|department|notice|case|has|will|is)|(?:parcel|package) (?:contains|seized|held)|"
                             r"digital arrest|your (?:aadhaar|ssn|social security number) (?:is|has been|was) "
                             r"(?:linked|suspended|used|blocked))\b"),
    ("parcel_fee", 18, r"\b(?:(?:your )?(?:parcel|package|delivery|shipment|order) (?:could not|couldn'?t|cannot|can'?t|has not|"
                       r"hasn'?t|is on hold|is held|is pending|failed|was unable)|missed (?:a )?delivery|"
                       r"reschedule (?:your )?delivery|pay (?:a )?(?:small )?(?:fee|charge) to (?:release|receive|redeliver))\b"),
    ("secrecy", 24, r"\b(?:don'?t tell (?:anyone|anybody|your (?:family|bank|wife|husband|son|daughter))|keep (?:this|it) "
                    r"(?:a )?(?:secret|confidential|between us)|do not (?:tell|inform|contact) (?:anyone|your (?:family|bank)|the bank)|"
                    r"don'?t (?:hang up|disconnect|end the call)|stay on the (?:line|call))\b"),
    ("loved_one_emergency", 26, r"\b(?:(?:mom|mum|dad|grandma|grandpa|grandson|granddaughter|it'?s me)[,!. ]+(?:i'?m |i am )?"
                                r"(?:in (?:trouble|jail|hospital)|in an accident|arrested|stuck|stranded)|new (?:phone|number)[,. ]+"
                                r"(?:hi|hello|it'?s)|i lost my phone|bail money)\b"),
    ("job_or_romance", 16, r"\b(?:work from home|earn \$?\d+ ?(?:/|per|a) ?(?:day|hour|week)|easy (?:money|income)|"
                           r"no experience (?:needed|required)|guaranteed (?:returns?|profit|income)|double your (?:money|investment)|"
                           r"investment (?:opportunity|platform)|trading (?:signals|group)|risk[- ]free)\b"),
    ("click_link", 8, r"\b(?:click (?:the |this |on )?(?:link|here|below)|tap (?:the |this )?link|follow (?:the |this )?link|"
                      r"log ?in (?:here|below|now))\b"),
]]

# Real sites that scammers imitate. Label is what appears in the hostname; domains are the real registrable domains.
BRANDS: dict[str, tuple[str, ...]] = {
    "paypal": ("paypal.com", "paypal.me"), "amazon": ("amazon.com", "amazon.in", "amazon.co.uk", "amazon.de", "amazon.ca",
                                                      "amazon.com.au", "amazon.fr", "amazon.es", "amazon.it", "amazon.co.jp",
                                                      "amzn.to", "amzn.com"),
    "apple": ("apple.com", "icloud.com"), "microsoft": ("microsoft.com", "live.com", "office.com", "outlook.com", "microsoftonline.com"),
    "google": ("google.com", "gmail.com", "goo.gl", "google.co.in", "google.co.uk", "googleusercontent.com", "youtube.com"),
    "netflix": ("netflix.com",), "facebook": ("facebook.com", "fb.com", "fb.me"), "instagram": ("instagram.com",),
    "whatsapp": ("whatsapp.com", "whatsapp.net", "wa.me"), "dropbox": ("dropbox.com",), "linkedin": ("linkedin.com", "lnkd.in"),
    "chase": ("chase.com",), "wellsfargo": ("wellsfargo.com",), "bankofamerica": ("bankofamerica.com",),
    "citibank": ("citi.com", "citibank.com"), "hsbc": ("hsbc.com", "hsbc.co.uk", "hsbc.co.in"),
    "sbi": ("sbi.co.in", "onlinesbi.sbi", "onlinesbi.com"), "hdfcbank": ("hdfcbank.com",), "icicibank": ("icicibank.com",),
    "axisbank": ("axisbank.com",), "paytm": ("paytm.com",), "phonepe": ("phonepe.com",),
    "fedex": ("fedex.com",), "dhl": ("dhl.com", "dhl.de"), "ups": ("ups.com",), "usps": ("usps.com",),
    "irs": ("irs.gov",), "coinbase": ("coinbase.com",), "binance": ("binance.com",), "steam": ("steampowered.com", "steamcommunity.com"),
    "norton": ("norton.com",), "mcafee": ("mcafee.com",), "barclays": ("barclays.co.uk", "barclays.com"),
    "lloyds": ("lloydsbank.com", "lloydsbank.co.uk"), "natwest": ("natwest.com",),
}
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "cutt.ly", "rb.gy", "shorturl.at", "tiny.cc",
              "buff.ly", "rebrand.ly", "t.ly", "lnkd.in", "s.id"}
BAD_TLDS = {"zip", "mov", "top", "xyz", "click", "link", "support", "icu", "cfd", "sbs", "rest", "monster", "buzz", "gq", "tk",
            "ml", "cf", "ga", "work", "country", "kim", "loan", "men", "date", "stream", "download", "review", "bid"}
SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu", "ne", "or", "go"}  # co.uk, com.au, co.in, gov.in...
HOMOGLYPHS = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "$": "s", "@": "a",
                            "!": "i", "|": "l", "а": "a", "е": "e", "о": "o", "р": "p", "с": "c",
                            "х": "x", "у": "y", "і": "i", "ѕ": "s", "ӏ": "l"})

URL_RE = re.compile(r"(?:(?:https?|hxxps?)://|www\.)[^\s<>\"')\]]+|\b[a-z0-9][a-z0-9.-]*\.(?:com|net|org|in|co|io|info|biz|xyz|top|"
                    r"click|link|support|online|site|shop|live|app|me|ly|gg|cc|co\.uk|gov|ru|cn|tk|ml|ga|gq|cf|zip|icu)\b"
                    r"(?:/[^\s<>\"')\]]*)?", re.I)


def registrable(host: str) -> str:
    """The domain a person would buy: 'login.secure.paypal.com' -> 'paypal.com', 'x.bank.co.uk' -> 'bank.co.uk'."""
    parts = [p for p in host.lower().strip(".").split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _distance(a: str, b: str) -> int:
    """Edit distance, small strings only."""
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def host_of(url: str) -> tuple[str, bool]:
    """(hostname, has_userinfo) of a URL-ish string; hostname lowercased, port and userinfo removed."""
    u = url.strip().rstrip(".,;:!?")
    u = re.sub(r"^hxxp", "http", u, flags=re.I)
    if "://" not in u:
        u = "http://" + u
    try:
        p = urllib.parse.urlsplit(u)
        host = (p.hostname or "").lower()
        return host, bool(p.username or "@" in (p.netloc or ""))
    except ValueError:
        return "", False


def url_flags(url: str) -> list[tuple[str, str]]:
    """Reasons ((code, plain words)) why one link looks fake. Empty for ordinary links."""
    host, userinfo = host_of(url)
    if not host:
        return []
    out: list[tuple[str, str]] = []
    reg = registrable(host)
    label_text = host[: -len(reg)].rstrip(".") if host.endswith(reg) else host
    if userinfo:
        out.append(("url_userinfo", "the link hides its real address behind an @ sign"))
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host):
        out.append(("url_ip", "the link goes to a bare number address, not a real website name"))
    if host.startswith("xn--") or ".xn--" in host:
        out.append(("url_punycode", "the link uses look-alike foreign letters"))
    if host in SHORTENERS or reg in SHORTENERS:
        out.append(("url_shortener", "the link is shortened, so you cannot see where it leads"))
    tld = host.rsplit(".", 1)[-1]
    if tld in BAD_TLDS:
        out.append(("url_tld", f"the link ends in .{tld}, which scammers use a lot"))
    if host.count("-") >= 3:
        out.append(("url_hyphens", "the link has many dashes, a common trick in fake addresses"))
    # Lookalike: a brand name inside an address that is not that brand's real address.
    flat = host.translate(HOMOGLYPHS).replace("rn", "m").replace("vv", "w")
    first = reg.split(".")[0]
    first_fixed = first.translate(HOMOGLYPHS).replace("rn", "m").replace("vv", "w")
    for brand, real in BRANDS.items():
        if reg in real:
            continue
        token_in_registrable = brand in first_fixed or brand in first
        token_in_subdomain = brand in label_text.translate(HOMOGLYPHS)
        near = len(first_fixed) <= len(brand) + 3 and _distance(first_fixed, brand) <= (1 if len(brand) <= 5 else 2)
        if token_in_registrable or near or token_in_subdomain or (brand in flat and reg not in real):
            out.insert(0, ("url_lookalike", f"the link pretends to be {brand.capitalize()} but is really {reg}"))
            break
    return out


def extract_urls(text: str) -> list[str]:
    seen, out = set(), []
    for m in URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?")
        if "@" in u and "/" not in u and "://" not in u:  # an email address, not a link
            continue
        if u.lower() not in seen:
            seen.add(u.lower())
            out.append(u)
    return out[:12]


PHONE_RE = re.compile(r"(?<!\d)(?:\+?\d{1,3}[ .-]?)?(?:\(?\d{3}\)?[ .-]?)\d{3}[ .-]?\d{4}(?!\d)|\b1[ -]?8(?:00|88|77|66|55)[ -]?\d{3}[ -]?\d{4}\b")
ACCEPT = {"scam": 2, "suspicious": 1, "ok": 0}


class Verdict(dict):
    """A dict so it serialises straight into a card: verdict (scam|suspicious|ok), score, say, reasons, signals, urls."""


def _plain(codes: list[str], reasons: list[str], level: str) -> str:
    if level == "ok":
        return SAFE_LINE
    head = "This looks like a scam" if level == "scam" else "This looks suspicious"
    top = [r for r in reasons if r][:1]
    if not top:
        return head + ", so do not click, pay or share anything."
    return f"{head}: {top[0]}, so do not click, pay or share anything."


# Plain-language reason for each signal, in the order they matter.
REASON = {
    "gift_cards": "it asks for gift card codes, which no real company or government does",
    "remote_install": "it wants you to install a remote-control app so a stranger can use your computer",
    "fake_support": "it claims to be tech support or a virus alert, which real companies do not send",
    "asks_secrets": "it asks for a code, PIN or password that nobody legitimate will ask for",
    "authority_threat": "it threatens you with police or officials to scare you",
    "odd_payment": "it wants payment by crypto, wire or a 'fee', which is how scammers get paid",
    "secrecy": "it tells you to keep this secret, so nobody can warn you",
    "prize": "it says you won something you never entered",
    "bank_impersonation": "it pretends to be your bank with an account problem",
    "loved_one_emergency": "it pretends to be a family member in trouble who needs money",
    "urgency": "it rushes you with a deadline",
    "parcel_fee": "it says a delivery failed and wants a fee",
    "job_or_romance": "it promises easy money or guaranteed returns",
    "click_link": "it pushes you to click a link",
    "callback_number": "it wants you to phone a number it gives you, instead of one you already trust",
}
SIGNAL_ORDER = list(REASON)


def analyze(text: str) -> Verdict:
    """Local, offline heuristics on a message. Returns a Verdict (see Verdict). Never raises on odd input."""
    text = (text or "")[:20000]
    hits: dict[str, int] = {}
    for name, weight, rx in SIGNALS:
        if rx.search(text):
            hits[name] = weight
    urls = extract_urls(text)
    bad_links: list[dict] = []
    url_codes: list[str] = []
    url_reasons: list[str] = []
    for u in urls:
        flags = url_flags(u)
        if flags:
            bad_links.append({"url": u[:90], "why": [w for _, w in flags]})
            for c, w in flags:
                if c not in url_codes:
                    url_codes.append(c)
                    url_reasons.append(w)
    score = sum(hits.values())
    for c in url_codes:
        score += {"url_lookalike": 40, "url_userinfo": 35, "url_punycode": 30, "url_ip": 25, "url_shortener": 10,
                  "url_tld": 12, "url_hyphens": 8}.get(c, 8)
    # a phone number next to support/bank wording is a classic callback scam
    if PHONE_RE.search(text) and ({"fake_support", "bank_impersonation", "authority_threat"} & set(hits)):
        score += 12
        hits["callback_number"] = 12
    # combos: pressure plus a way to pay or a link is worse than either alone
    if "urgency" in hits and (hits.keys() & {"odd_payment", "gift_cards", "asks_secrets", "bank_impersonation"} or url_codes):
        score += 12
    if "bank_impersonation" in hits and url_codes:
        score += 10
    score = min(score, 100)
    hard = bool(hits.keys() & {"gift_cards", "remote_install"}) or "url_lookalike" in url_codes or "url_userinfo" in url_codes
    level = "scam" if score >= 60 or (hard and score >= 40) else "suspicious" if score >= 28 else "ok"
    codes = [c for c in SIGNAL_ORDER if c in hits] + url_codes
    reasons = [REASON[c] for c in SIGNAL_ORDER if c in hits] + url_reasons
    if url_reasons and level != "ok":  # a faked link is the most concrete thing to point at
        reasons = url_reasons[:1] + [r for r in reasons if r not in url_reasons[:1]]
    return Verdict(verdict=level, score=score, signals=codes, reasons=reasons, urls=bad_links,
                   say=_plain(codes, reasons, level))


def combine(local: Verdict, model: dict | None) -> Verdict:
    """Merge the local verdict with the model's. The more worried of the two wins; a calm model never clears a
    local 'scam' (cheap rules hit things like gift cards that a model can talk itself out of)."""
    if not model:
        return local
    mv = str(model.get("verdict", "")).lower().strip()
    mv = {"safe": "ok", "legit": "ok", "legitimate": "ok", "fine": "ok", "ok": "ok", "scam": "scam", "phishing": "scam",
          "fraud": "scam", "suspicious": "suspicious", "unsure": "suspicious", "unclear": "suspicious"}.get(mv)
    if mv is None:
        return local
    say = re.sub(r"\s+", " ", str(model.get("answer") or model.get("say") or "")).strip()
    say = re.split(r"(?<=[.!?])\s", say)[0] if say else ""  # one plain sentence
    out = Verdict(local)
    out["model"] = mv
    if ACCEPT[mv] > ACCEPT[local["verdict"]]:
        out["verdict"] = mv
        if say:
            out["say"] = say[:240]
        else:
            out["say"] = _plain(local["signals"], local["reasons"], mv)
    elif ACCEPT[mv] == ACCEPT[local["verdict"]] and say and mv != "ok":
        out["say"] = say[:240]
    elif mv == "ok" and local["verdict"] == "ok" and say:
        out["say"] = say[:240]
    return out


# ================================================================ model hook

# The daemon installs a function (text, png_bytes_or_None) -> dict like {"verdict", "answer", "text"} or None.
MODEL = None

SCAM_PROMPT = """You are Nimbus, helping someone decide if a message, web page or phone-style pop-up is a scam. You get JSON \
with "text" (a message they copied or selected) and/or a screenshot. Judge it like a careful, kind friend. Signs of a scam: \
pressure and deadlines, gift cards or crypto, fake tech support or virus warnings, a bank or official asking for codes or \
PINs, prizes you never entered, links whose address does not match the company, strangers asking you to install remote-access \
software. If it looks normal, say so. Never ask for more information. Reply with ONE JSON object: {"verdict": "scam" or \
"suspicious" or "ok", "answer": "ONE short plain sentence a worried grandparent would understand, no jargon", "text": \
"the message text you can read in the screenshot, up to 800 characters, or empty"}"""


def set_model(fn) -> None:
    global MODEL
    MODEL = fn


# ================================================================ getting the thing to check

def _run(*cmd: str, timeout: float = 4) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8").stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def read_clipboard() -> str:
    if WIN:
        try:
            import winsys
            return winsys.clipboard_get() or ""
        except Exception:  # noqa: BLE001
            return ""
    if MAC:
        return _run("pbpaste")
    if shutil.which("wl-paste"):
        return _run("wl-paste", "-n")
    if shutil.which("xclip"):
        return _run("xclip", "-selection", "clipboard", "-o")
    return ""


def read_selection() -> str:
    """The highlighted text, where the OS keeps it (Linux primary selection). Windows and macOS have no such thing."""
    if WIN or MAC:
        return ""
    if shutil.which("wl-paste"):
        return _run("wl-paste", "-p", "-n")
    if shutil.which("xclip"):
        return _run("xclip", "-selection", "primary", "-o")
    return ""


def capture_screen() -> bytes | None:
    """PNG bytes of the screen, kept in memory only (nothing is saved to Pictures, the clipboard is untouched)."""
    path = os.path.join(tempfile.mkdtemp(prefix="nimbus-scam-"), "s.png")
    try:
        if WIN:
            import io

            import winsys
            buf = io.BytesIO()
            winsys.capture("screen").save(buf, "PNG")
            return buf.getvalue()
        if MAC and shutil.which("screencapture"):
            subprocess.run(["screencapture", "-x", path], timeout=10)
        elif shutil.which("grim"):
            subprocess.run(["grim", path], timeout=10)
        elif shutil.which("spectacle"):
            subprocess.run(["spectacle", "-b", "-n", "-f", "-o", path], timeout=20)
        elif shutil.which("gnome-screenshot"):
            subprocess.run(["gnome-screenshot", "-f", path], timeout=20)
        elif shutil.which("scrot"):
            subprocess.run(["scrot", path], timeout=20)
        if os.path.exists(path):
            with open(path, "rb") as f:
                return f.read()
    except Exception:  # noqa: BLE001
        pass
    finally:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    return None


def check(text: str = "", image: bytes | None = None, ask=None) -> Verdict:
    """Run the whole check. `ask` defaults to the daemon's model hook; with neither a model nor text there is nothing to say."""
    ask = ask or MODEL
    model: dict | None = None
    if ask and (text.strip() or image):
        try:
            model = ask(text.strip()[:6000], image)
        except Exception:  # noqa: BLE001  the model being down must never break the local check
            model = None
    seen = text
    if model and not text.strip() and model.get("text"):
        seen = str(model["text"])  # what the model read off the screen also gets the local rules
    local = analyze(seen)
    if not seen.strip() and not model:
        return Verdict(verdict="none", score=0, signals=[], reasons=[], urls=[],
                       say="I could not read anything to check. Copy the message first, then ask again.")
    return combine(local, model)


def card_for(v: Verdict) -> dict:
    """The card the bar shows. Red for scam, amber for suspicious, green for nothing found."""
    level = v["verdict"]
    title = {"scam": "Likely a scam", "suspicious": "Be careful", "ok": "No warning signs", "none": "Nothing to check"}[level]
    c = {"type": "scam", "level": level, "title": title, "text": v["say"],
         "reasons": [r[:1].upper() + r[1:] for r in v.get("reasons", [])][:4],
         "links": [u["url"] for u in v.get("urls", [])][:3]}
    if level in ("scam", "suspicious"):
        c["tip"] = "Do not click links, pay, or read out any code. If unsure, hang up and call the number on your real card or bill."
    return c


def run_check(source: str = "auto", ask=None) -> dict:
    """The quick-command entry: source is clipboard | selection | screen | auto. Returns {"say", "card"}."""
    text, image = "", None
    if source == "clipboard":
        text = read_clipboard()
    elif source == "selection":
        text = read_selection() or read_clipboard()
    elif source == "screen":
        image = capture_screen()
    else:  # auto: what is highlighted, else a screenshot when a model can read it, else the clipboard
        text = read_selection()
        if len(text.strip()) < 12:
            text = ""
            if ask or MODEL:
                image = capture_screen()
            if image is None:
                text = read_clipboard()
    if source in ("clipboard", "selection") and len(text.strip()) < 3:
        return {"say": "Copy or select the message first, then ask again.",
                "card": {"type": "scam", "level": "none", "title": "Nothing to check",
                         "text": "Copy or select the message first, then ask again.", "reasons": [], "links": []}}
    if source == "screen" and image is None:
        return {"say": "I could not take a screenshot.", "card": {"type": "scam", "level": "none", "title": "No screenshot",
                                                                  "text": "I could not take a screenshot.", "reasons": [], "links": []}}
    v = check(text, image, ask)
    return {"say": v["say"], "card": card_for(v)}


SOURCE_RX = (
    (re.compile(r"\b(?:clipboard|copied|i copied|pasted)\b", re.I), "clipboard"),
    (re.compile(r"\b(?:selected|highlighted|selection)\b", re.I), "selection"),
    (re.compile(r"\b(?:screen|page|site|website|window|tab|pop-?up|screenshot)\b", re.I), "screen"),
)


def source_of(phrase: str) -> str:
    for rx, name in SOURCE_RX:
        if rx.search(phrase):
            return name
    return "auto"


# ================================================================ remote-access guard

# key -> (name people know, regex for the process name, lower case, no .exe). Background daemons are left out on purpose
# (teamviewerd runs all day on every machine that has it installed; the warning is for the app being open).
REMOTE_TOOLS: dict[str, tuple[str, re.Pattern]] = {
    "anydesk": ("AnyDesk", re.compile(r"^anydesk(?:\.exe)?$")),
    "teamviewer": ("TeamViewer", re.compile(r"^teamviewer(?:\.exe)?$")),
    "quickassist": ("Quick Assist", re.compile(r"^(?:quickassist|quickassist\.exe|quick_assist)(?:\.exe)?$")),
    "rustdesk": ("RustDesk", re.compile(r"^rustdesk(?:\.exe)?$")),
    "ultraviewer": ("UltraViewer", re.compile(r"^ultraviewer(?:_desktop)?(?:\.exe)?$")),
    "supremo": ("Supremo", re.compile(r"^supremo(?:\.exe)?$")),
    "ammyy": ("Ammyy Admin", re.compile(r"^(?:ammyy|aa_v\d+)(?:\.exe)?$")),
    "screenconnect": ("ScreenConnect", re.compile(r"^screenconnect\.(?:windowsclient|client)(?:\.exe)?$")),
    "splashtop": ("Splashtop", re.compile(r"^(?:splashtop|srserver)(?:\.exe)?$")),
    "chromeremote": ("Chrome Remote Desktop", re.compile(r"^remoting_host(?:\.exe)?$")),
}


def list_processes() -> list[tuple[int, str]]:
    """(pid, process name) of everything running. psutil when it is installed, else ps / tasklist."""
    try:
        import psutil
        return [(p.info["pid"], p.info["name"] or "") for p in psutil.process_iter(["pid", "name"])]
    except Exception:  # noqa: BLE001
        pass
    out: list[tuple[int, str]] = []
    if WIN:
        for line in _run("tasklist", "/fo", "csv", "/nh", timeout=10).splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[1].isdigit():
                out.append((int(parts[1]), parts[0].strip('"')))
    else:
        for line in _run("ps", "-eo", "pid=,comm=", timeout=6).splitlines():
            bits = line.strip().split(None, 1)
            if len(bits) == 2 and bits[0].isdigit():
                out.append((int(bits[0]), bits[1].strip()))
    return out


def detect(procs: list[tuple[int, str]], allow: set[str] | frozenset = frozenset()) -> dict[str, dict]:
    """Remote-access tools in a process list: {key: {"name": "AnyDesk", "pids": [..]}}. `allow` are keys the user trusts."""
    found: dict[str, dict] = {}
    for pid, name in procs:
        low = name.lower().strip()
        for key, (label, rx) in REMOTE_TOOLS.items():
            if key not in allow and rx.match(low):
                found.setdefault(key, {"name": label, "pids": []})["pids"].append(pid)
    return found


def guard_card(key: str, name: str, pids: list[int], contact: bool = False) -> dict:
    """The big warning. Plain words, no jargon; the buttons are End session, Not now, and (if set up) tell my contact."""
    return {"type": "scamguard", "key": key, "tool": name, "pids": pids, "contact": contact,
            "title": f"Someone may be controlling this computer ({name})",
            "text": f"{name} just started. It lets another person see your screen and use your computer. "
                    "If someone phoned, messaged or emailed you and asked you to open it, they are a scammer. "
                    "Real banks, Microsoft and Apple never ask you to do this. "
                    "Do not log in to your bank or give out any codes while it is open."}


def end_session(pids: list[int], key: str = "") -> str:
    """Close the remote tool. Terminate politely, then force whatever is left. Returns a plain sentence."""
    if not pids and not key:
        return "Nothing to close."
    gone = 0
    for pid in pids:
        try:
            if WIN:
                r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=8)
                gone += r.returncode == 0
            else:
                import signal
                os.kill(pid, signal.SIGTERM)
                for _ in range(15):
                    time.sleep(0.1)
                    try:
                        os.kill(pid, 0)
                    except OSError:
                        break
                else:
                    os.kill(pid, signal.SIGKILL)
                gone += 1
        except (OSError, subprocess.SubprocessError):
            pass
    if gone or not pids:
        return "Remote session closed. If you shared a password or paid anything, call your bank now."
    return "I could not close it. Turn off the Wi-Fi or unplug the network cable, then close the app yourself."


def contact_from(cfg: dict) -> dict:
    """Trusted contact from config.json: {"scamcheck": {"trusted_contact": {"name": ..., "email": ..., "phone": ...}}}."""
    c = ((cfg or {}).get("scamcheck") or {}).get("trusted_contact") or {}
    return c if isinstance(c, dict) else {}


def draft_for_contact(tool: str, contact: dict, user: str = "") -> dict:
    """A message the user can send themselves. This only builds text: Nimbus never sends it."""
    who = (contact.get("name") or "").strip()
    me = user or "me"
    body = (f"Hi{(' ' + who) if who else ''}, it's {me}. A remote-access program ({tool}) just opened on my computer and I think "
            "someone may be trying to scam me. Please call me as soon as you can. I am not going to log in to anything "
            "or send any money until we have spoken.")
    return {"to": (contact.get("email") or "").strip(), "phone": (contact.get("phone") or "").strip(), "subject":
            "Please call me: possible scam", "body": body, "name": who}


class Guard:
    """Polls for remote-access tools and raises the warning card once per tool run. Dismissed pids stay quiet until they exit."""

    def __init__(self, emit, cfg: dict | None = None, procs=None, interval: float = 3.0) -> None:
        self.emit, self.cfg = emit, cfg or {}
        self.procs = procs or list_processes
        self.interval = interval
        self.shown: dict[str, set[int]] = {}      # key -> pids already warned about
        self.last: dict[str, dict] = {}           # key -> latest detection (so buttons find their pids)
        self.quiet: dict[str, set[int]] = {}      # key -> pids the user said are fine
        self.lock = threading.Lock()
        self.stop = threading.Event()

    def allowed(self) -> set[str]:
        a = (self.cfg.get("scamcheck") or {}).get("allow") or []
        return {str(x).lower() for x in a} if isinstance(a, list) else set()

    def tick(self) -> list[dict]:
        """One scan. Returns the cards emitted (for tests)."""
        found = detect(self.procs(), self.allowed())
        cards = []
        with self.lock:
            for key in list(self.shown):  # forget tools that were closed, so a new launch warns again
                if key not in found:
                    self.shown.pop(key, None)
                    self.quiet.pop(key, None)
                    self.last.pop(key, None)
            for key, d in found.items():
                self.last[key] = d
                pids = set(d["pids"])
                if pids - self.shown.get(key, set()) - self.quiet.get(key, set()):
                    self.shown.setdefault(key, set()).update(pids)
                    c = guard_card(key, d["name"], sorted(pids), bool(contact_from(self.cfg)))
                    cards.append(c)
                    self.emit("card", c)
                    self.emit("say", f"Warning: {d['name']} is open. Someone may be controlling your computer.")
        return cards

    def run(self) -> None:
        while not self.stop.wait(self.interval):
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass

    def start(self) -> None:
        threading.Thread(target=self.run, daemon=True, name="scam-guard").start()

    # ---- the buttons
    def pids_for(self, key: str) -> list[int]:
        with self.lock:
            return list(self.last.get(key, {}).get("pids", []))

    def end(self, key: str) -> str:
        msg = end_session(self.pids_for(key), key)
        with self.lock:
            self.shown.pop(key, None)
        self.emit("card", {"type": "cancelled", "id": ""})
        self.emit("say", msg)
        return msg

    def ignore(self, key: str) -> None:
        with self.lock:
            self.quiet.setdefault(key, set()).update(self.last.get(key, {}).get("pids", []))
        self.emit("card", {"type": "cancelled", "id": ""})
        self.emit("say", "OK. Only keep it open if you started it yourself.")

    def notify_contact(self, key: str, copy=None, compose=None) -> dict:
        """Draft only: copies the message and opens a compose window; the user presses Send."""
        tool = self.last.get(key, {}).get("name", "a remote-access program")
        c = contact_from(self.cfg)
        d = draft_for_contact(tool, c)
        if copy:
            copy(d["body"])
        if compose and d["to"]:
            compose(d["to"], d["subject"], d["body"])
        if not c:
            self.emit("say", "I copied a message to send to someone you trust. Add a trusted contact in config.json to fill in who.")
        elif d["to"]:
            self.emit("say", f"Message to {d['name'] or d['to']} is ready and copied. Check it and press Send.")
        else:
            self.emit("say", f"Message copied. Send it to {d['name'] or 'your contact'} yourself"
                             f"{' on ' + d['phone'] if d['phone'] else ''}.")
        return d


GUARD: Guard | None = None


def start_guard(emit, cfg: dict) -> Guard | None:
    """Start the guard once. Off when config.json has {"scamcheck": {"guard": false}}."""
    global GUARD
    if GUARD or MAC or ((cfg.get("scamcheck") or {}).get("guard") is False):
        return GUARD
    GUARD = Guard(emit, cfg)
    GUARD.start()
    return GUARD


def card_action(what: str, arg, emit=None, copy=None, compose=None) -> bool:
    """Handle the guard card's buttons. True when the action was ours."""
    if not what.startswith("scam_") or GUARD is None:
        return False
    key = str(arg or "")
    if what == "scam_end":
        GUARD.end(key)
    elif what == "scam_ignore":
        GUARD.ignore(key)
    elif what == "scam_notify":
        GUARD.notify_contact(key, copy, compose)
    else:
        return False
    return True


def b64(png: bytes | None) -> str:
    return base64.b64encode(png).decode() if png else ""


def model_hook(make_brain, cfg: dict, model: str):
    """Build the (text, png) -> dict function the daemon installs. make_brain is nimbusd.make_brain."""
    def ask(text: str, png: bytes | None):
        brain = make_brain(cfg, model, None, SCAM_PROMPT)
        try:
            content: list = [{"type": "text", "text": json.dumps({"text": text}, ensure_ascii=False)}]
            if png:
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(png)}})
            return brain.ask(content)
        finally:
            try:
                brain.close()
            except Exception:  # noqa: BLE001
                pass
    return ask
