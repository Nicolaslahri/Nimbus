"""Which actions deserve a review pause, and how the pill should word them.

Pure functions over dicts: no import of nimbusd or desktop, no clicks, no filesystem writes. The only
filesystem reads are existence/size checks that decide whether a shell command overwrites something, and
glob expansion that counts files a delete would touch.

    classify(action, ctx)            -> Candidate | None      the act() hook asks this
    classify_control(name, role, host, ctx) -> (category | None, confidence)
    recipient_of(action, ctx)        -> "Rahul" | "someone"
    keyboard_send(app, text, to)     -> Candidate             final Enter of discord / whatsapp / type_in

A control (a button on a page or in a native app) pauses when its confidence reaches PAUSE_AT:
    word 0.5 (0.6 for an unambiguous phrase such as "Place order") + structure 0.3 (type=submit, inside a
    form, primary button of a dialog, or 2+ filled fields) + host-category match 0.2 + compose text present 0.2.
A word alone ("Send" on an unknown site) is therefore never enough.

Not decided here: settings (core), the extreme tier that asks instead (policy), dry runs (core). Extreme
shell commands simply return None so the policy's `ask` stays the only thing in front of them.
"""
from __future__ import annotations

import glob as _glob
import os
import re
import shlex
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlparse

from review_types import CATEGORIES, Candidate, Target

PAUSE_AT = 0.6

# What the pill's "Send now" button is called per kind of action. UI maps these to "<Short> now".
SHORTS = ("send", "post", "submit", "accept", "decline", "run", "merge", "push", "publish", "delete", "order")


@dataclass
class DetectCtx:
    """Everything detect may look at. All optional; empty means "unknown"."""
    user_text: str = ""                 # the user's own request, never page text
    page: dict | None = None            # last extension page state (url, title, elements, typed, visible_text)
    win: dict | None = None             # focused window (class, title, address)
    element: dict | None = None         # the element being clicked, when the caller already resolved it
    host: str = ""                      # "mail.google.com" or a url; derived from page["url"] when empty
    paid_ok: bool = False               # the payment ask was approved for this order
    cfg: dict = field(default_factory=dict)   # flags: sandbox / tainted make detect stand down
    windows: list = field(default_factory=list)
    to_layout: Callable[[float, float], tuple] | None = None   # Screen.to_layout, for pixel targets
    cwd: str = ""                       # base for relative paths in shell commands

    @classmethod
    def from_dict(cls, d: dict | None) -> "DetectCtx":
        d = dict(d or {})
        known = {k: d[k] for k in ("user_text", "page", "win", "element", "host", "paid_ok", "cfg", "windows", "cwd") if k in d}
        return cls(**known)


# ---------------------------------------------------------------------------------------------------------
# Text normalising
# ---------------------------------------------------------------------------------------------------------

def norm(s: Any) -> str:
    """Lowercase, no icons / bidi marks / accents, no trailing hint or count ("Send (Ctrl-Enter)", "Reply (3)")."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(c for c in s if not (unicodedata.category(c) == "Mn" and ord(c) < 0x0900))  # keep Devanagari marks
    s = unicodedata.normalize("NFC", s)
    s = "".join(c for c in s if unicodedata.category(c) not in ("Cf", "Co", "Cs", "Cn", "So", "Sk", "Cc") or c in " \t")
    s = s.lower().replace("&", " and ")
    s = re.sub(r"\s*[\(\[][^)\]]*[\)\]]\s*$", " ", s)          # trailing "(2)" / "(ctrl-enter)"
    s = re.sub(r"\s*[·•|]\s*\d+\s*$", " ", s)
    s = re.sub(r"[^\w\sऀ-ॿ]", " ", s)
    s = re.sub(r"\s+\d+$", "", s.strip())                      # "send 2"
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------------------------------------
# Hosts: which kinds of page a host is
# ---------------------------------------------------------------------------------------------------------

# (host regex, path regex or None, category). A host may match several rules (github: post + git).
_HOST_RULES: list[tuple[str, str | None, str]] = [
    (r"mail\.google\.com", r"^(?!/(?:mail/u/\d+/)?#?chat)", "email"),
    (r"outlook\.(?:live|office|office365)\.com|outlook\.com", r"^(?!/(?:calendar|owa/calendar))", "email"),
    (r"mail\.zoho\.[a-z.]+", None, "email"),
    (r"mail\.yahoo\.com", None, "email"),
    (r"(?:mail\.)?proton\.me|protonmail\.com", None, "email"),
    (r"(?:app\.)?fastmail\.com", None, "email"),
    (r"app\.hey\.com", None, "email"),
    (r"mail\.aol\.com", None, "email"),
    (r"app\.tuta\.com|mail\.tutanota\.com", None, "email"),
    (r"icloud\.com", r"^/mail", "email"),
    (r"web\.whatsapp\.com", None, "message"),
    (r"(?:[a-z]+\.)?discord(?:app)?\.com", None, "message"),
    (r"(?:app\.)?slack\.com", None, "message"),
    (r"web\.telegram\.org|t\.me", None, "message"),
    (r"messenger\.com", None, "message"),
    (r"facebook\.com", r"^/messages", "message"),
    (r"teams\.(?:microsoft|live)\.com", None, "message"),
    (r"instagram\.com", r"^/direct", "message"),
    (r"(?:x|twitter)\.com", r"^/messages", "message"),
    (r"linkedin\.com", r"^/messaging", "message"),
    (r"chat\.google\.com", None, "message"),
    (r"mail\.google\.com", r"^/(?:mail/u/\d+/)?#?chat", "message"),
    (r"app\.element\.io", None, "message"),
    (r"x\.com|twitter\.com|facebook\.com|instagram\.com|linkedin\.com|(?:old\.)?reddit\.com|threads\.(?:net|com)|bsky\.app", None, "post"),
    (r"youtube\.com|medium\.com|(?:[a-z0-9-]+\.)?substack\.com|news\.ycombinator\.com|tumblr\.com|quora\.com", None, "post"),
    (r"github\.com|gitlab\.[a-z.]+", None, "post"),
    (r".+", r"^/wp-admin", "post"),
    (r"calendar\.google\.com|calendar\.zoho\.[a-z.]+|calendar\.proton\.me|calendar\.live\.com|cal\.com", None, "calendar"),
    (r"outlook\.(?:live|office|office365)\.com|outlook\.com", r"^/(?:calendar|owa/calendar)", "calendar"),
    (r"github\.com|gitlab\.[a-z.]+|bitbucket\.org|codeberg\.org|gitea\.[a-z.]+", None, "git"),
]

# Native apps by window class / title.
_APP_RULES: list[tuple[str, str]] = [
    (r"thunderbird|betterbird|evolution|geary|kmail|claws|mailspring|\bolk\b|outlook|mailbird|apple\.mail", "email"),
    (r"discord|whatsapp|zapzap|wasistlos|slack|telegram|signal|teams|element|messenger|ferdium|skype", "message"),
]

HOST_NAMES = {
    "x.com": "X", "twitter.com": "X", "facebook.com": "Facebook", "instagram.com": "Instagram", "linkedin.com": "LinkedIn",
    "reddit.com": "Reddit", "old.reddit.com": "Reddit", "threads.net": "Threads", "threads.com": "Threads", "bsky.app": "Bluesky",
    "youtube.com": "YouTube", "medium.com": "Medium", "substack.com": "Substack", "news.ycombinator.com": "Hacker News",
    "tumblr.com": "Tumblr", "quora.com": "Quora", "github.com": "GitHub", "web.whatsapp.com": "WhatsApp", "discord.com": "Discord",
}


def split_loc(s: str) -> tuple[str, str]:
    """"https://www.x.com/a/b?q" or "x.com/a" -> ("x.com", "/a/b")."""
    s = (s or "").strip()
    if "://" in s:
        u = urlparse(s)
        host, path = (u.hostname or ""), (u.path or "")
    else:
        host, _, rest = s.partition("/")
        path = "/" + rest.split("?")[0] if rest else ""
    host = host.lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host, path


def host_categories(host: str, path: str = "", app: str = "") -> set[str]:
    """Which of message / email / post / calendar / git a host (and path) is, or a native app by class."""
    h, p = split_loc(host) if ("/" in host or "://" in host) else (host.lower().removeprefix("www."), "")
    path = path or p
    cats: set[str] = set()
    for hrx, prx, cat in _HOST_RULES:
        if h and re.fullmatch(hrx, h) and (prx is None or re.match(prx, path or "/")):
            if hrx == r".+" and not path:
                continue
            cats.add(cat)
    if app:
        low = app.lower()
        for rx, cat in _APP_RULES:
            if re.search(rx, low):
                cats.add(cat)
    return cats


def _loc(ctx: DetectCtx, host: str = "") -> tuple[str, str]:
    h, p = split_loc(host or ctx.host)
    pu = ""
    if ctx.page:
        pu = str(ctx.page.get("url") or "")
    if pu:
        ph, pp = split_loc(pu)
        if not h:
            h, p = ph, pp
        elif h == ph and not p:
            p = pp
    return h, p


def _app(ctx: DetectCtx) -> str:
    w = ctx.win or {}
    return f"{w.get('app') or w.get('class') or ''} {w.get('title') or ''}".strip()


# ---------------------------------------------------------------------------------------------------------
# Final-button vocabulary (English, Hinglish, Hindi). Matched against norm(label), whole label.
# ---------------------------------------------------------------------------------------------------------

_SEND_HI = r"bhej(?:ein|en|o|iye|na|de|do|dein|den)?|भेजें|भेजे|भेजो|भेज दें|भेज दो"

# (key, regex, specific). First match wins. `specific` = unambiguous phrase, base weight 0.6.
_VERBS: list[tuple[str, re.Pattern, bool]] = [(k, re.compile(r, re.I), s) for k, r, s in [
    ("order", r"place (?:your |the |my )?order(?: now)?|pay now|pay and confirm|pay and book|confirm (?:your |the )?(?:order|payment|booking|purchase)(?: and pay)?|"
              r"complete (?:your |the )?(?:purchase|order|payment)|buy now|submit order|book now|pay securely|"
              r"order karein|order kare|order kar do|bhugtan karein|abhi kharidein|ab pay karein|"
              r"ऑर्डर करें|ऑर्डर दें|भुगतान करें|अभी खरीदें", True),
    ("merge", r"merge pull request|merge request|confirm merge|squash and merge|rebase and merge|create a merge commit|merge now|merge branch|merge", True),
    ("release", r"create release|publish release|create new release|release now|draft release", True),
    ("calsend", r"send (?:invitation|invitations|invite|invites|update|updates|invitation and update)", True),
    ("submit_app", r"submit (?:application|your application|my application)|send application|apply for this job|submit order form", True),
    ("send", rf"send(?: now| message| email| mail| reply| it| text| and archive| archive| to .+)?|reply all|send and close|(?:{_SEND_HI})(?: abhi)?", False),
    ("reply", r"reply|reply to .+|jawab dein|जवाब दें", False),
    ("post", r"post(?: now| it| comment| reply| tweet| message| update)?|tweet(?: now)?|post karein|post karen|post kare|पोस्ट करें|पोस्ट करे", False),
    ("comment", r"comment|add comment|add a comment|submit comment|post comment", False),
    ("publish", r"publish(?: now| post| article| page| story| changes)?|go live", False),
    ("share", r"share(?: now| post)?|share with .+", False),
    ("submit", r"submit(?: now| form| request| answers| response| responses| review| it| karein| kare)?|register(?: now)?|sign up|signup|create (?:an |my )?account|"
               r"jama karein|jama kare|submit karein|सबमिट करें|जमा करें|रजिस्टर करें", False),
    ("confirm", r"confirm|confirm karein|confirm kare|पुष्टि करें|कन्फर्म करें|finish|complete|save and finish|finish and submit", False),
    ("book", r"book|reserve|request(?: a)?(?: quote| callback| call back)?|book slot", False),
    ("apply", r"apply", False),
    ("rsvp", r"rsvp|rsvp yes|rsvp no|rsvp maybe", False),
    ("accept", r"accept(?: invitation| invite| event| meeting)?|accept and send|yes|going|i ll go|i m going", False),
    ("decline", r"decline(?: invitation| invite| event| meeting)?|no|not going|can t go|can not go|reject invitation|reject invite", False),
    ("maybe", r"maybe|tentative|tentatively accept", False),
    ("savecal", r"save", False),
    ("done", r"done|finish up", False),
]]

# Never a final button, whatever the verb says. Matched at the start of norm(label).
_REJECT = re.compile(
    r"(?:re ?send|send (?:me|us|a|an|the)? ?(?:code|otp|sms|magic link|link|verification|verify|reset|password|feedback|test|again|another|link|invite link|otp code)|"
    r"send (?:me|us)\b|send to (?:me|myself)\b|"
    r"confirm (?:your |new |the )?(?:password|email|e mail|number|phone|identity|age)|"
    r"accept (?:all|cookies?|necessary|and close|and continue|terms|the terms|all cookies|optional)|"
    r"allow (?:all|cookies?|notifications?|necessary|selection)|(?:i )?agree|ok|okay|got it|reject all|decline all|necessary only|"
    r"apply (?:filters?|coupon|code|changes|promo|discount|theme|settings|now|to all|style|formatting)|"
    r"book (?:a |an |your )?(?:demo|call|meeting|consultation|tour|slot|free|trial)|"
    r"post (?:a|an|your|new|ad|job|something|free)\b|publish (?:to|on) (?:the )?web|"
    r"share (?:feedback|via|link|your screen)|reply (?:in|via|on)\b|"
    r"submit (?:a|an) (?:ticket|idea|bug|story|feedback)|"
    r"(?:कोड|ओटीपी|otp|code|link|लिंक) .{0,12}(?:bhej|भेज)|(?:bhej|भेज)\w* .{0,12}(?:otp|code|ओटीपी|कोड))(?:\s|$)",
    re.I)

# Roles that are not buttons (a text box named "Reply" is not the Reply button).
_NON_FINAL_ROLES = {"textbox", "searchbox", "text", "textarea", "combobox", "checkbox", "radio", "switch", "tab", "option", "link",
                    "search", "email", "password", "number", "tel", "url", "slider"}

_TYPED_CATS = {"message", "email", "post", "submit", "calendar"}   # categories where compose text raises confidence
_NEEDS_STRUCTURE = {"share", "apply", "done"}
_MONEY_RX = re.compile(r"(?:₹|rs\.?|inr|\$|usd|€|£|eur)\s?\d", re.I)


def _structure(el: dict | None, page: dict | None) -> bool:
    el = el or {}
    return bool(str(el.get("type", "")).lower() == "submit" or el.get("form") or el.get("in_form") or el.get("dialog_primary")
                or str(el.get("role", "")).lower() == "submit")


def _filled_fields(page: dict | None) -> int:
    n = 0
    for e in (page or {}).get("elements", []) or []:
        if e.get("role") in ("text", "textbox", "textarea", "email", "tel", "number", "searchbox", "combobox") and str(e.get("value") or "").strip():
            n += 1
    return n


def _resolve(key: str, cats: set[str], page: dict, typed: bool, structure: bool, text: str) -> tuple[str | None, bool]:
    """Which category a verb means on this host, and whether the host category is what decided it."""
    vis = str(page.get("visible_text") or "").lower()
    if key == "reply" and not typed:
        return None, False                       # "Reply" with nothing written opens the composer, it does not send
    if key in ("send", "reply"):
        if key == "send" and "calendar" in cats and "email" not in cats:
            return "calendar", True
        for c in ("email", "message"):
            if c in cats:
                return c, True
        if key == "reply" and "post" in cats:
            return "post", True
        return "message", False
    if key == "calsend":
        return "calendar", "calendar" in cats
    if key == "post":
        return ("post", "post" in cats) if (typed or structure) else (None, False)   # the sidebar "Post" opens a composer
    if key == "comment":
        return ("post", "post" in cats) if typed else (None, False)
    if key == "publish":
        return "post", "post" in cats
    if key == "share":
        return ("post", "post" in cats)
    if key in ("submit", "confirm", "book", "apply", "done", "submit_app"):
        return "submit", False
    if key == "order":
        return "order_final", False
    if key in ("merge", "release"):
        return "git", "git" in cats
    if key in ("accept", "decline", "maybe", "rsvp"):
        if "calendar" in cats:
            return "calendar", True
        if "email" in cats and re.search(r"invit|\.ics|invites you|calendar event", vis):
            return "calendar", True
        if key == "rsvp":
            return "submit", False
        return None, False
    if key == "savecal":
        if "calendar" in cats and re.search(r"guest|invite|attendee|participant", vis):
            return "calendar", True
        return None, False
    return None, False


def classify_control(name: str, role: str = "", host: str = "", ctx: DetectCtx | None = None) -> tuple[str | None, float]:
    """Is this control a final button, and how sure. Category is returned even below PAUSE_AT: callers threshold."""
    ctx = ctx or DetectCtx()
    n = norm(name)
    if not n or len(n) > 48 or len(n.split()) > 7 or n[0].isdigit():
        return None, 0.0
    if (role or "").lower() in _NON_FINAL_ROLES:
        return None, 0.0
    if _REJECT.match(n):
        return None, 0.0
    key = specific = None
    for k, rx, sp in _VERBS:
        if rx.fullmatch(n):
            key, specific = k, sp
            break
    if key is None:
        return None, 0.0
    h, p = _loc(ctx, host)
    cats = host_categories(h, p, _app(ctx))
    page = ctx.page or {}
    typed = bool(page.get("typed"))
    structure = _structure(ctx.element, page)
    if key in _NEEDS_STRUCTURE and not (structure or _filled_fields(page) >= 2):
        return None, 0.0
    if key in ("accept", "decline") and n in ("yes", "no", "going", "not going") and "calendar" not in cats:
        return None, 0.0
    cat, hostmatch = _resolve(key, cats, page, typed, structure, n)
    if cat is None:
        return None, 0.0
    if cat == "submit" and not structure and _filled_fields(page) >= 2:
        structure = True
    score = (0.6 if specific else 0.5) + (0.3 if structure else 0.0) + (0.2 if hostmatch else 0.0) \
        + (0.2 if typed and cat in _TYPED_CATS else 0.0)
    return cat, round(min(score, 1.0), 2)


# ---------------------------------------------------------------------------------------------------------
# Recipient
# ---------------------------------------------------------------------------------------------------------

_SELF_TO = {"me", "myself", "self", "yourself", "you", "note to self", "notes", "saved messages", "saved", "mujhe", "khud"}
_SELF_TEXT = re.compile(r"\b(?:note to self|message myself|text myself|email myself|mail myself|dm myself|send (?:it |this |that )?to myself|"
                        r"mujhe hi|apne aap ko|khud ko|remind me)\b", re.I)
_TITLE_SELF = re.compile(r"saved messages|message yourself|\(you\)|^you$|note to self|notes to self", re.I)
_TO_STOP = {"the", "a", "an", "my", "me", "him", "her", "them", "it", "send", "everyone", "everybody", "all", "this", "that", "his", "their",
            "your", "our", "us", "be", "do", "go", "see", "check"}
_TITLE_SEP = re.compile(r"\s+[-|•·—–]\s+")
_GENERIC_TITLES = {"whatsapp", "discord", "slack", "telegram", "signal", "messenger", "teams", "gmail", "inbox", "outlook", "mail",
                   "new message", "compose", "home", "chats", "direct messages", "messages", "linkedin", "instagram", "facebook"}


def _pretty(who: str) -> str:
    who = re.sub(r"\s+", " ", str(who or "")).strip(" \t\"'<>")
    if who and who == who.lower() and "@" not in who and not who.startswith("#"):
        who = who.title() if len(who.split()) < 4 else who
    return who[:40]


def _title_name(title: str) -> str:
    t = re.sub(r"^\(\d+\)\s*|^\*\s*|\s*\(\d+\)$", "", str(title or "")).strip()
    parts = [x.strip() for x in _TITLE_SEP.split(t) if x.strip()]
    for part in parts:
        low = re.sub(r"[^\w\s#@]", "", part.lower()).strip()
        if low and low not in _GENERIC_TITLES and not re.search(r"^(?:inbox|compose|new message)\b", low):
            return part
    return ""


def _is_self(action: dict, ctx: DetectCtx) -> bool:
    to = norm(action.get("to") or "")
    if to in _SELF_TO:
        return True
    if _SELF_TEXT.search(ctx.user_text or ""):
        return True
    title = (ctx.win or {}).get("title", "") or (ctx.page or {}).get("title", "")
    return bool(_TITLE_SELF.search(str(title))) and not action.get("to")


def recipient_of(action: dict, ctx: DetectCtx) -> str:
    """Who the pill names: "Rahul". "someone" when there is nothing reliable to say."""
    a = action or {}
    if a.get("to"):
        return _pretty(a["to"]) or "someone"
    page = ctx.page or {}
    # An email's To field: a recipients box with a value, then a "To: x" line in the page text.
    for e in page.get("elements", []) or []:
        if re.fullmatch(r"(?:to|recipients?|to recipients|send to|kisko)\b.*", norm(e.get("name", ""))) and str(e.get("value") or "").strip():
            who = re.split(r"[,;]", str(e["value"]))[0]
            return _pretty(who) or "someone"
    m = re.search(r"(?im)^\s*to\s*[:\n]\s*([^\n,;<]{2,40})", str(page.get("visible_text") or ""))
    if m:
        return _pretty(m.group(1))
    # A chat: window title or page title carries the conversation name.
    for title in ((ctx.win or {}).get("title", ""), page.get("title", "")):
        who = _title_name(title)
        if who:
            return _pretty(who)
    m = re.search(r"\b([A-Za-z][\w.'-]{1,30})\s+ko\b", ctx.user_text or "")
    if m and m.group(1).lower() not in _TO_STOP:
        return _pretty(m.group(1))
    m = re.search(r"\bto\s+([A-Za-z][\w.'@-]{1,30}(?:\s+[A-Z][\w.'-]+)?)", ctx.user_text or "")
    if m and m.group(1).lower().split()[0] not in _TO_STOP:
        return _pretty(m.group(1))
    return "someone"


def _sending(who: str, what: str = "message") -> str:
    return f"Sending to {who}…" if who and who != "someone" else f"Sending your {what}…"


# ---------------------------------------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------------------------------------

def _total(page: dict | None) -> str:
    m = re.search(r"(?i)(?:order total|grand total|total(?: payable)?|amount payable|you pay|to pay)\D{0,14}"
                  r"((?:₹|rs\.?\s?|inr\s?|\$|usd\s?|€|£)\s?\d[\d,]*(?:\.\d{1,2})?)", str((page or {}).get("visible_text") or ""))
    return re.sub(r"\s+", "", m.group(1)) if m else ""


def _pr_number(name: str, url: str) -> str:
    m = re.search(r"/(?:pull|merge_requests)/(\d+)", url or "") or re.search(r"#(\d+)", name or "")
    return m.group(1) if m else ""


def _label_for(cat: str, key: str, name: str, ctx: DetectCtx, action: dict) -> tuple[str, str]:
    """(pill label, short)."""
    h, _ = _loc(ctx)
    n = norm(name)
    if cat in ("message", "email"):
        return _sending(recipient_of(action, ctx), "email" if cat == "email" else "message"), "send"
    if cat == "post":
        if key == "comment" or n.startswith("comment") or key == "reply":
            return "Posting your comment…", "post"
        if key == "publish":
            return "Publishing…", "publish"
        disp = HOST_NAMES.get(h) or HOST_NAMES.get(h.split(".", 1)[-1] if h.count(".") > 1 else h)
        return (f"Posting to {disp}…" if disp else "Posting…"), "post"
    if cat == "submit":
        if key == "submit_app" or "application" in n:
            return "Submitting your application…", "submit"
        return "Submitting the form…", "submit"
    if cat == "calendar":
        if key in ("decline",):
            return "Declining the invite…", "decline"
        if key == "maybe":
            return "Replying maybe to the invite…", "accept"
        if key in ("calsend", "send"):
            return "Sending the invitation…", "send"
        if key == "savecal":
            return "Saving the event…", "send"
        return "Accepting the invite…", "accept"
    if cat == "git":
        if key == "release":
            return "Publishing the release…", "publish"
        num = _pr_number(name, str((ctx.page or {}).get("url") or ""))
        return (f"Merging PR #{num}…" if num else "Merging the pull request…"), "merge"
    if cat == "order_final":
        total = _total(ctx.page)
        return ("Placing your order" + (f" · {total}" if total else "") + "…"), "order"
    return "Working…", "send"


def _target_for(action: dict, name: str, ctx: DetectCtx) -> Target:
    t = Target(name=name or "", window=str((ctx.win or {}).get("address") or ""))
    do = action.get("do")
    if do == "web_click":
        t.element_n = action.get("n")
    elif do == "web_click_selector":
        t.selector = str(action.get("selector") or "")
    elif do in ("click", "drag") and "x" in action and "y" in action:
        x, y = action["x"], action["y"]
        if ctx.to_layout:
            try:
                x, y = ctx.to_layout(x, y)
            except Exception:
                pass
        t.x, t.y = int(x), int(y)
    return t


# ---------------------------------------------------------------------------------------------------------
# Keyboard sends
# ---------------------------------------------------------------------------------------------------------

_AI_CHAT_APPS = re.compile(r"claude|chatgpt|gemini|copilot|perplexity|deepseek|grok|mistral|le chat|ollama|open ?webui", re.I)
_TERMINAL_APPS = re.compile(r"kitty|foot|alacritty|wezterm|konsole|terminal|ghostty|xterm|tmux|powershell|cmd|st-256|tilix|terminator|urxvt|warp", re.I)
_MAIL_APPS = re.compile(r"thunderbird|betterbird|evolution|geary|kmail|claws|mailspring|outlook|mailbird", re.I)
_CHAT_APPS = re.compile(r"discord|whatsapp|zapzap|wasistlos|slack|telegram|signal|teams|element|messenger|ferdium|skype|viber|line\b", re.I)


def keyboard_send(app: str, text: str = "", to: str = "") -> Candidate:
    """The final Enter of discord / whatsapp / type_in. There is no button to rest on: keyboard=True."""
    who = _pretty(to) if to else ""
    cat = "email" if _MAIL_APPS.search(app or "") else "message"
    label = _sending(who, "email" if cat == "email" else "message")
    return Candidate(category=cat, label=label, short="send", target=Target(name=app or ""), keyboard=True,
                     reason=f"keyboard:{(app or '').lower() or 'app'}")


# ---------------------------------------------------------------------------------------------------------
# Shell commands
# ---------------------------------------------------------------------------------------------------------

_EXTREME = "extreme"
_TEMP_PREFIX = ("/tmp/", "/var/tmp/", "/dev/shm/")


def _home(p: str) -> str:
    return os.path.expanduser(p)


def _is_temp(p: str) -> bool:
    p = _home(p).rstrip("/") + "/"
    home_cache = _home("~/.cache/")
    return p.startswith(_TEMP_PREFIX) or p.startswith(home_cache) or p.startswith(os.environ.get("TMPDIR", "/tmp").rstrip("/") + "/")


def _abs(p: str, cwd: str) -> str:
    p = _home(p)
    return p if os.path.isabs(p) or not cwd else os.path.join(cwd, p)


def _has_glob(p: str) -> bool:
    return bool(re.search(r"[*?\[]", p))


def _count_paths(paths: list[str], cwd: str) -> tuple[int, bool, bool]:
    """(files touched, any glob, any directory)."""
    n, anyglob, anydir = 0, False, False
    for p in paths:
        ap = _abs(p, cwd)
        if _has_glob(p):
            anyglob = True
            hits = _glob.glob(ap)
            n += len(hits)
            anydir = anydir or any(os.path.isdir(h) for h in hits)
        else:
            n += 1
            anydir = anydir or os.path.isdir(ap)
    return n, anyglob, anydir


def _tokens(cmd: str) -> list[str]:
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except ValueError:
        return cmd.split()


_SEG_OPS = {";", "&&", "||", "|", "&", "|&", ";;", "\n"}
_PREFIX_WORDS = {"sudo", "doas", "command", "nohup", "time", "exec", "env", "nice", "ionice", "stdbuf", "builtin"}


def _segments(tokens: list[str]) -> list[list[str]]:
    """Simple commands, with a ["|"] marker kept between piped ones."""
    segs: list[list[str]] = []
    cur: list[str] = []
    for t in tokens:
        if t in _SEG_OPS:
            if cur:
                segs.append(cur)
            cur = []
            if t in ("|", "|&"):
                segs.append(["|"])
        else:
            cur.append(t)
    if cur:
        segs.append(cur)
    return segs


def _short_cmd(cmd: str, n: int = 48) -> str:
    c = re.sub(r"\s+", " ", cmd.strip())
    return c if len(c) <= n else c[: n - 1] + "…"


def _opts(tokens: list[str]) -> tuple[set[str], list[str]]:
    """(flags as a set of letters and long names, positional args)."""
    flags: set[str] = set()
    args: list[str] = []
    done = False
    for t in tokens:
        if t == "--" and not done:
            done = True
        elif not done and t.startswith("--") and len(t) > 2:
            flags.add(t.split("=")[0])
        elif not done and t.startswith("-") and len(t) > 1 and not t[1].isdigit():
            flags.update(t[1:])
        else:
            args.append(t)
    return flags, args


def _unwrap(seg: list[str]) -> tuple[list[str], bool]:
    """Drop sudo / env assignments / nohup; True when sudo was among them."""
    sudo, i = False, 0
    while i < len(seg):
        t = seg[i]
        if re.fullmatch(r"\w+=.*", t):
            i += 1
        elif t in _PREFIX_WORDS:
            sudo = sudo or t in ("sudo", "doas")
            i += 1
            while i < len(seg) and seg[i].startswith("-"):      # sudo -u user / -E
                i += 2 if seg[i] in ("-u", "-g", "-n", "-C", "-h") and t in ("sudo", "doas") else 1
        else:
            break
    return seg[i:], sudo


_PRIO = {"git": 3, "bulk_delete": 2, "command": 1}


def _seg_verdict(seg: list[str], cwd: str, redirects: list[str]) -> tuple[str | None, str, str]:
    """(category | _EXTREME | None, label, short) for one simple command."""
    seg, sudo = _unwrap(seg)
    if not seg:
        return None, "", ""
    prog = os.path.basename(seg[0]).lower()
    rest = seg[1:]
    flags, args = _opts(rest)
    low = " ".join(seg).lower()

    # bash -c "..." / sh -c "...": look inside
    if prog in ("bash", "sh", "zsh", "fish", "dash") and "-c" in rest:
        i = rest.index("-c")
        if i + 1 < len(rest):
            return _command_verdict(rest[i + 1], cwd)[:3]
    if prog in ("python", "python3") and "twine" in rest and "upload" in rest:
        return "git", "Publishing the package…", "publish"
    if prog in ("mkfs", "wipefs", "shred", "fdisk", "sfdisk", "parted", "cryptsetup", "blkdiscard", "badblocks") or prog.startswith("mkfs."):
        return _EXTREME, "", ""
    if prog == "dd":
        of = next((t[3:] for t in rest if t.startswith("of=")), "")
        if of.startswith("/dev/") and of != "/dev/null":
            return _EXTREME, "", ""
        if of and of != "/dev/null":
            return "command", "", "run"
        return None, "", ""
    if prog == "find" and ("-delete" in rest):
        return _EXTREME, "", ""
    if prog in ("chmod", "chown", "chgrp") and (flags & {"R", "--recursive"}):
        if any(a in ("/", "/*", "~", "~/", "$HOME", "/home", "/etc", "/usr") for a in args):
            return _EXTREME, "", ""
        return "command", "", "run"

    if prog == "git":
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 2 if rest[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
        sub, subargs = (rest[i] if i < len(rest) else ""), rest[i + 1:]
        sf, sargs = _opts(subargs)
        if sub == "push":
            if sf & {"f", "--force", "--force-with-lease", "--delete", "d", "--mirror", "--prune"} or any(a.startswith(("+", ":")) for a in sargs):
                return _EXTREME, "", ""
            remote = sargs[0] if sargs else "origin"
            branch = sargs[1].split(":")[-1] if len(sargs) > 1 else ""
            return "git", (f"Pushing to {remote} {branch}…" if branch else f"Pushing to {remote}…"), "push"
        if sub == "merge" and not (sf & {"--abort", "--quit"}):
            return "git", "Merging " + (sargs[0] if sargs else "the branch") + "…", "merge"
        if sub == "rebase" and "--continue" in sf:
            return "git", "Continuing the rebase…", "merge"
        if sub == "tag" and sf & {"d", "--delete"}:
            return "git", "Deleting the tag…", "delete"
        return None, "", ""
    if prog == "gh":
        if args[:2] == ["pr", "merge"]:
            num = next((a for a in args[2:] if re.fullmatch(r"#?\d+", a)), "")
            return "git", (f"Merging PR #{num.lstrip('#')}…" if num else "Merging the pull request…"), "merge"
        if args[:2] == ["release", "create"]:
            return "git", "Creating the release…", "publish"
        return None, "", ""
    if prog in ("npm", "yarn", "pnpm", "bun") and "publish" in args[:1]:
        return "git", "Publishing the package…", "publish"
    if prog == "cargo" and args[:1] == ["publish"]:
        return "git", "Publishing the crate…", "publish"
    if prog == "twine" and args[:1] == ["upload"]:
        return "git", "Publishing the package…", "publish"
    if prog in ("docker", "podman") and args[:1] == ["push"]:
        return "git", "Pushing the image…", "push"
    if prog in ("docker", "podman") and len(args) >= 2 and args[0] in ("system", "image", "volume", "container", "network") and args[1] == "prune":
        return "command", "", "run"

    if prog == "rm":
        recursive = bool(flags & {"r", "R", "--recursive"})
        if not args:
            return None, "", ""
        if recursive:
            if all(_is_temp(_abs(a, cwd)) for a in args):
                return None, "", ""
            return _EXTREME, "", ""
        n, anyglob, anydir = _count_paths(args, cwd)
        if n > 5 or (anyglob and n != 1):
            return "bulk_delete", (f"Deleting {n} files…" if n else "Deleting files…"), "delete"
        return None, "", ""
    if prog in ("trash", "trash-put", "gio", "kioclient5", "kioclient", "gvfs-trash"):
        targs = args
        if prog == "gio":
            if args[:1] != ["trash"]:
                return None, "", ""
            targs = args[1:]
        elif prog.startswith("kioclient"):
            return None, "", ""
        n, anyglob, anydir = _count_paths(targs, cwd)
        if n > 5 or anyglob or anydir:
            what = "items" if anydir else "files"
            return "bulk_delete", (f"Moving {n} {what} to Trash…" if n else "Moving files to Trash…"), "delete"
        return None, "", ""

    if prog == "rsync" and any(f.startswith("--delete") for f in flags):
        return "command", "", "run"
    if prog == "systemctl" and any(a in ("stop", "disable", "mask", "kill") for a in args[:2]):
        return "command", "", "run"
    if prog in ("pacman", "yay", "paru") and ("R" in flags or "--remove" in flags):
        return "command", "", "run"
    if prog in ("apt", "apt-get", "aptitude", "dnf", "yum", "zypper") and any(a in ("remove", "purge", "autoremove", "erase", "rm") for a in args[:2]):
        return "command", "", "run"
    if prog in ("pip", "pip3") and args[:1] == ["uninstall"]:
        return "command", "", "run"
    if prog in ("kill", "pkill", "killall"):
        return "command", "", "run"
    if prog == "truncate":
        return "command", "", "run"
    if prog == "crontab" and "r" in flags:
        return "command", "", "run"
    if prog == "mv" and not (flags & {"n", "--no-clobber"}):
        pos = [a for a in args if not a.startswith("-")]
        if len(pos) >= 2:
            dst = _abs(pos[-1], cwd)
            for src in pos[:-1]:
                tgt = os.path.join(dst, os.path.basename(src.rstrip("/"))) if os.path.isdir(dst) else dst
                if os.path.exists(tgt):
                    return "command", "", "run"
        return None, "", ""
    if sudo:
        return "command", "", "run"
    return None, "", ""


def _redirect_overwrites(tokens: list[str], cwd: str) -> bool:
    for i, t in enumerate(tokens):
        if t == ">" and i + 1 < len(tokens):
            if i > 0 and tokens[i - 1].isdigit():
                continue
            tgt = tokens[i + 1]
            if tgt.startswith("/dev/") or tgt.startswith("&"):
                continue
            ap = _abs(tgt, cwd)
            if os.path.isfile(ap) and os.path.getsize(ap) > 0:
                return True
    return False


def _command_verdict(cmd: str, cwd: str = "") -> tuple[str | None, str, str]:
    """Classify a whole shell command line: (category | None, label, short). Extreme -> None."""
    toks = _tokens(cmd)
    if not toks:
        return None, "", ""
    # curl ... | sh : unknown code as root or not, this is the ask tier
    segs = _segments(toks)
    for i, s in enumerate(segs):
        if s == ["|"] and i + 1 < len(segs):
            nxt, _ = _unwrap(segs[i + 1])
            if nxt and os.path.basename(nxt[0]) in ("sh", "bash", "zsh", "python", "python3") and i > 0 and \
                    os.path.basename(segs[i - 1][0]) in ("curl", "wget", "fetch"):
                return None, "", ""
    best: tuple[str, str, str] | None = None
    for s in segs:
        if s in (["|"], ["|&"]):
            continue
        cat, label, short = _seg_verdict(s, cwd, [])
        if cat == _EXTREME:
            return None, "", ""
        if cat and (best is None or _PRIO.get(cat, 0) > _PRIO.get(best[0], 0)):
            best = (cat, label, short)
    if best is None and _redirect_overwrites(toks, cwd):
        best = ("command", "", "run")
    if best is None:
        return None, "", ""
    cat, label, short = best
    if cat == "command" or not label:
        label = "Running: " + _short_cmd(cmd)
    return cat, label, short


def classify_command(cmd: str, ctx: DetectCtx | None = None, keyboard: bool = False) -> Candidate | None:
    cat, label, short = _command_verdict(str(cmd or ""), (ctx.cwd if ctx else "") or "")
    if not cat:
        return None
    return Candidate(category=cat, label=label, short=short, target=Target(name=_short_cmd(cmd, 60)), keyboard=keyboard,
                     reason=f"command:{cat}")


# ---------------------------------------------------------------------------------------------------------
# Selection counts for mail deletes
# ---------------------------------------------------------------------------------------------------------

_DELETE_LABEL = re.compile(r"(?:delete|move to (?:trash|bin)|trash|bin|delete selected|hatayein|हटाएं)")
_SELECTED_RX = [re.compile(r"(\d+)\s+(?:conversations?|threads?|emails?|messages?|items?)\s+(?:on this page\s+)?(?:are\s+)?selected", re.I),
                re.compile(r"(\d+)\s+selected", re.I), re.compile(r"selected\s*[:(]\s*(\d+)", re.I)]


def _selected_count(page: dict | None) -> int:
    page = page or {}
    for k in ("selected", "selected_count"):
        if isinstance(page.get(k), int):
            return page[k]
    txt = str(page.get("visible_text") or "")
    for rx in _SELECTED_RX:
        m = rx.search(txt)
        if m:
            return int(m.group(1))
    return 0


def _bulk_delete_control(name: str, cats: set[str], ctx: DetectCtx) -> Candidate | None:
    n = norm(name)
    if "email" not in cats or not _DELETE_LABEL.fullmatch(n) or re.search(r"forever|permanent|empty|spam", n):
        return None
    c = _selected_count(ctx.page)
    if c <= 1:
        return None
    return Candidate(category="bulk_delete", label=f"Moving {c} emails to Trash…", short="delete", reason=f"mail-delete:{c}")


# ---------------------------------------------------------------------------------------------------------
# Main entry
# ---------------------------------------------------------------------------------------------------------

_CTRL_CHORD = {"ctrl", "control", "super", "meta", "cmd", "command"}
_ENTER = {"enter", "return", "kp_enter"}


def _chord(keys: str) -> set[str]:
    return {k.strip().lower() for k in re.split(r"[+\s]", str(keys or "")) if k.strip()}


def _selector_text(sel: str) -> str:
    m = re.search(r"(?:aria-label|title|name|value|data-tooltip|data-testid)\s*[~^$*|]?=\s*[\"']([^\"']+)[\"']", sel or "")
    return m.group(1) if m else ""


def _from_control(action: dict, name: str, role: str, ctx: DetectCtx) -> tuple[Candidate | None, float]:
    h, p = _loc(ctx)
    cats = host_categories(h, p, _app(ctx))
    bulk = _bulk_delete_control(name, cats, ctx)
    if bulk:
        bulk.target = _target_for(action, name, ctx)
        return bulk, 1.0
    cat, score = classify_control(name, role, host="", ctx=ctx)
    if not cat or score < PAUSE_AT:
        return None, score
    if cat == "order_final" and not ctx.paid_ok:
        return None, score                       # a payment asks first (policy); never review in its place
    if _is_self(action, ctx) and cat in ("message", "email"):
        return None, score
    key = next((k for k, rx, _ in _VERBS if rx.fullmatch(norm(name))), "")
    label, short = _label_for(cat, key, name, ctx, action)
    cand = Candidate(category=cat, label=label, short=short, target=_target_for(action, name, ctx),
                     reason=f"control:{key}@{cat} score={score:.2f}")
    return cand, score


def classify_scored(action: dict, ctx: DetectCtx | None = None) -> tuple[Candidate | None, float]:
    """classify() plus the control confidence (1.0 for non-control hits, 0.0 for no hit)."""
    ctx = ctx or DetectCtx()
    a = action or {}
    do = a.get("do")
    if ctx.cfg.get("sandbox") or ctx.cfg.get("tainted") or a.get("dry"):
        return None, 0.0
    if do in ("discord", "whatsapp"):
        if _is_self(a, ctx):
            return None, 0.0
        c = keyboard_send(do, str(a.get("text", "")), str(a.get("to", "")))
        c.reason = f"keyboard:{do}"
        return c, 1.0
    if do == "type_in":
        if not a.get("send"):
            return None, 0.0
        app = str(a.get("app") or "")
        if _AI_CHAT_APPS.search(app):
            return None, 0.0
        if _TERMINAL_APPS.search(app):
            c = classify_command(str(a.get("text", "")), ctx, keyboard=True)
            return (c, 1.0) if c else (None, 0.0)
        if _CHAT_APPS.search(app) or _MAIL_APPS.search(app):
            if _is_self({**a, "to": a.get("to", "")}, ctx):
                return None, 0.0
            to = a.get("to") or recipient_of({"do": "type_in"}, ctx)
            c = keyboard_send(app, str(a.get("text", "")), "" if to == "someone" else to)
            return c, 1.0
        return None, 0.0
    if do == "run":
        c = classify_command(str(a.get("cmd", "")), ctx)
        return (c, 1.0) if c else (None, 0.0)
    if do == "key":
        ch = _chord(a.get("keys", ""))
        if ch & _ENTER and ch & _CTRL_CHORD and len(ch) == 2:
            h, p = _loc(ctx)
            cats = host_categories(h, p, _app(ctx))
            if "email" in cats or (not h and _MAIL_APPS.search(_app(ctx))):
                if _is_self(a, ctx):
                    return None, 0.0
                who = recipient_of(a, ctx)
                return Candidate(category="email", label=_sending(who, "email"), short="send", keyboard=True,
                                 target=Target(window=str((ctx.win or {}).get("address") or "")), reason="chord:ctrl+enter@email"), 1.0
        return None, 0.0
    if do == "web_click":
        el = ctx.element
        if el is None:
            el = next((e for e in (ctx.page or {}).get("elements", []) or [] if e.get("n") == a.get("n")), None)
        ctx = DetectCtx(**{**ctx.__dict__, "element": el})
        return _from_control(a, str((el or {}).get("name") or a.get("label") or ""), str((el or {}).get("role") or ""), ctx)
    if do == "web_click_selector":
        sel = str(a.get("selector") or "")
        name = str(a.get("label") or "") or _selector_text(sel)
        if re.search(r"(?:button|input)\[type=[\"']?submit", sel):
            ctx = DetectCtx(**{**ctx.__dict__, "element": {**(ctx.element or {}), "type": "submit"}})
        return _from_control(a, name, "", ctx)
    if do == "click":
        if int(a.get("count", 1) or 1) != 1 or a.get("button", "left") != "left":
            return None, 0.0
        return _from_control(a, _model_label(str(a.get("label") or "")), "", ctx)
    return None, 0.0


# A pixel click's label is written by the model ("Send button", "the blue Send icon"), not read off the page:
# drop the describing words so the final-button vocabulary still matches it whole.
_LABEL_LEAD = re.compile(r"^(?:click(?: on)?|press|tap|hit|the|a|blue|green|primary|(?:gmail|outlook)(?: s)?)\s+", re.I)
_LABEL_TAIL = re.compile(r"\s+(?:button|btn|icon|link|key|arrow|option|control|pill)$", re.I)


# ...and it often says where the control is: "Send button at bottom left", "Send button, blue", "Send in compose window".
_LABEL_CONTROL_WORD = re.compile(r"\b(?:button|btn|icon|arrow|link)\s+(?:\S+\s*)+$", re.I)
_LABEL_WHERE = re.compile(r"\s+(?:at|in|on|near|by|to|under|below|above|beside)\s+(?:the\s+)?(?:bottom|top|left|right|centre|center|lower|upper|middle|corner|compose|message|reply|window)\b.*$", re.I)


def _model_label(label: str) -> str:
    s = norm(label)
    s = _LABEL_WHERE.sub("", s)
    m = _LABEL_CONTROL_WORD.search(s)
    if m:
        s = s[:m.start() + len(m.group(0).split()[0])].strip()
    for _ in range(4):
        t = _LABEL_TAIL.sub("", _LABEL_LEAD.sub("", s)).strip()
        if t == s:
            break
        s = t
    return s or norm(label)


def classify(action: dict, ctx: DetectCtx | None = None) -> Candidate | None:
    """The act() hook: does this action deserve a review pause, and with what wording. None = no pause."""
    return classify_scored(action, ctx)[0]
