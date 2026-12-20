"""More instant commands (no model, a few ms): the ones that used to cost a model round trip of 4-8 s.

  "play the borg video"              YouTube search, first result
  "go back to youtube" / "switch to zoho mail" / "open my zohomail" / "open (50) YouTube"
                                     back to the tab that site is already in (or open it)
  "click add a walk-in" / "click on the save button"
                                     press the page element with that visible text

Pure: no imports of nimbusd (no cycle), no I/O. nimbusd.fast_path calls `match(low, bridge_up, ctx)`; the caller's
`act` runs the two new actions:
  {"do": "web_tab_site", "host": h, "url": u}   switch to a tab on host h, else open url u (also the web_go fallback)
  {"do": "web_click_text", "text": t}           `find_element(page elements, t)` then web_click; no unique match ->
                                                the caller hands the task to the model (never guesses)
Anything that could spend money or delete never matches here: those go through the normal gated route.
"""
from __future__ import annotations

import difflib
import re
import urllib.parse

# the sites a person says by name. Keys are what is spoken (lower case, spaces); personal ones can be added at boot
# with set_aliases(config["site_aliases"]).
SITE_HOSTS = {
    "youtube": "www.youtube.com", "you tube": "www.youtube.com", "yt": "www.youtube.com",
    "youtube music": "music.youtube.com", "gmail": "mail.google.com", "google mail": "mail.google.com",
    "google": "www.google.com", "google maps": "maps.google.com", "maps": "maps.google.com",
    "google drive": "drive.google.com", "drive": "drive.google.com", "google docs": "docs.google.com",
    "google calendar": "calendar.google.com", "calendar": "calendar.google.com",
    "github": "github.com", "git hub": "github.com", "reddit": "www.reddit.com", "chatgpt": "chatgpt.com",
    "whatsapp web": "web.whatsapp.com", "netflix": "www.netflix.com", "twitter": "x.com", "x": "x.com",
    "linkedin": "www.linkedin.com", "facebook": "www.facebook.com", "instagram": "www.instagram.com",
    "amazon": "www.amazon.in", "flipkart": "www.flipkart.com", "spotify": "open.spotify.com",
    "zoho mail": "mail.zoho.com", "zohomail": "mail.zoho.com", "zoho": "mail.zoho.com", "zoho mel": "mail.zoho.com",
    "zoho inbox": "mail.zoho.com",
    "zohomel": "mail.zoho.com",
}
# personal names the nimbusd SITES table does not know: "open my zohomail" is taken here, not by the model
_PERSONAL = {"zoho mail", "zohomail", "zoho", "zoho mel", "zoho inbox", "zohomel"}

_aliases: dict[str, str] = {}


def set_aliases(extra: dict | None) -> None:
    """Add or override site names from config ({"my shop": "admin.shopify.com"}). Replaces the previous extras."""
    _aliases.clear()
    for k, v in (extra or {}).items():
        k, v = re.sub(r"\s+", " ", str(k).strip().lower()), str(v).strip()
        if k and v:
            _aliases[k] = re.sub(r"^https?://", "", v).split("/")[0]


def _clean_site(s: str) -> str:
    s = re.sub(r"\(\d+\+?\)\s*", "", s.lower())          # "(50) youtube": the tab's unread count, not part of the name
    s = re.sub(r"^(?:the|my|our)\s+", "", s.strip())
    s = re.sub(r"\s+(?:tab|site|website|page|window|in (?:the )?browser|on chrome|in chrome)$", "", s)
    return re.sub(r"\s+", " ", s).strip(" .,!?")


def site_host(name: str) -> str | None:
    """Host for a spoken site name ("zoho mail", "(50) YouTube"), or None."""
    n = _clean_site(name)
    spoken = re.sub(r"\s+", " ", re.sub(r"\(\d+\+?\)\s*", "", name.lower())).strip(" .,!?")
    for k in (spoken, n):
        if k in _aliases:
            return _aliases[k]
    if n in SITE_HOSTS:
        return SITE_HOSTS[n]
    if n.endswith("mail") and n[:-4].strip() + " mail" in SITE_HOSTS:  # "zohomail" spoken as one word
        return SITE_HOSTS[n[:-4].strip() + " mail"]
    return None


def _tab_action(host: str) -> dict:
    return {"do": "web_tab_site", "host": host, "url": "https://" + host}


# ---------------------------------------------------------------- words that never match here

_RISKY = re.compile(r"\b(?:buy|pay|purchase|checkout|check out|order|place order|confirm|submit|send|delete|remove|erase|"
                    r"discard|cancel|unsubscribe|sign out|log out|logout|transfer|withdraw|subscribe|post|publish|"
                    r"empty|trash|wipe|format|uninstall|reset|deactivate|close account)\b", re.I)
_DEICTIC = re.compile(r"^(?:it|this|that|here|there|this one|that one|the one|one|something|anything|everything|"
                      r"left|right|up|down|top|bottom|center|centre|middle|mouse|the mouse|screen|button|link|"
                      r"first|second|third|fourth|fifth|last|next|previous|\d+(?:st|nd|rd|th)?|"
                      r"(?:the\s+)?(?:first|second|third|fourth|fifth|last|next|previous)\s+(?:one|result|video|link|button|item|tab|email|mail))$")
_ORDINAL = re.compile(r"\b(?:first|second|third|fourth|fifth|sixth|last|next|previous|\d+(?:st|nd|rd|th))\b")


# ---------------------------------------------------------------- click by visible text

# a bare look or quantity ("the blue button", "all") says which control by sight, not by its text: the model decides
_LOOKS = frozenset("all blue red green yellow orange purple pink black white grey gray big small large round square "
                   "bright dark light top bottom left right".split())
_NOUNS = re.compile(r"\s+(?:button|link|tab|option|icon|menu|checkbox|toggle|field|item)$")
_CLICK = re.compile(r"^(?:please\s+)?(?:click|tap|press)(?:\s+(?:on|the))?(?:\s+(?:on))?\s+(.+?)(?:\s+please)?$")


def click_target(low: str) -> str | None:
    """The visible text asked for in "click on add a walk-in", or None when the sentence is not a plain click."""
    m = _CLICK.match(low.strip())
    if not m:
        return None
    t = re.sub(r"^(?:the|on|a|an)\s+", "", m.group(1).strip())
    t = _NOUNS.sub("", t).strip(" .,!?\"'")
    if t in _LOOKS or not t or len(t.split()) > 6 or _DEICTIC.match(t) or _ORDINAL.search(t) or _RISKY.search(t):
        return None
    if re.search(r"\b(?:and|then)\b|,|\bkey\b|\benter\b|\bescape\b|\bmouse\b|\bcoordinates?\b|\bat\b\s+\d", t):
        return None   # more than one thing, a key press, or a screen position: the normal route
    return t


_CLICKABLE = frozenset("button link tab menuitem menuitemcheckbox menuitemradio option checkbox radio switch "
                       "treeitem combobox textbox searchbox submit a input select summary".split())


def unfence(s) -> str:
    """Page text arrives wrapped in "<<<UNTRUSTED_PAGE nonce=...>> ... <<<END nonce=...": the label is what is inside."""
    s = str(s or "")
    s = re.sub(r"<<<UNTRUSTED_PAGE[^\n]*?nonce=\S*\s*", "", s)
    s = re.sub(r"\s*<<<END[^\n]*", "", s)
    return s.strip()


def _norm(s: str) -> str:
    s = re.sub(r"[^\w\s]", " ", unfence(s).lower().replace("-", " "))
    s = re.sub(r"\b(?:the|a|an)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def find_element(elements, text: str):
    """The one page element whose visible text is `text`, or None (no match, or more than one: the model decides).
    Order: exact name; then the name containing the words; then a close spelling (speech). Elements whose name is a
    risky control (pay, delete, send...) only match an exact request."""
    want = _norm(text)
    if not want:
        return None
    cands = []
    for e in elements or []:
        if not isinstance(e, dict) or e.get("hidden") or e.get("disabled"):
            continue
        role = str(e.get("role") or "").lower()
        if role and role not in _CLICKABLE:
            continue
        name = _norm(e.get("name") or e.get("text") or e.get("label") or "")
        if name:
            cands.append((e, name))

    def only(hits):
        keys = {(e.get("n"), name) for e, name in hits}
        return hits[0][0] if len(keys) == 1 and hits else None

    exact = [(e, n) for e, n in cands if n == want]
    if exact:
        one = only(exact)
        if one is not None or _RISKY.search(want):
            return one   # a risky label seen twice stays ambiguous: never a guess
        # Same safe label twice (YouTube shows "Shorts" in the sidebar and the mini guide): when they all go to the same
        # place (same link, or same role with no link), any of them does the job; take the one on screen first.
        hrefs = {str(e.get("href") or "") for e, _ in exact}
        roles = {str(e.get("role") or "").lower() for e, _ in exact}
        # links (navigation) with one label go to one place; two buttons with one label may do different things
        if roles <= {"link", "tab"} and len(hrefs) == 1:
            seen = [e for e, _ in exact if e.get("inView") or e.get("visible") or e.get("in_view")]
            return (seen or [exact[0][0]])[0]
        return None
    safe = [(e, n) for e, n in cands if not _RISKY.search(n)]
    pat = re.compile(rf"(?:^|\s){re.escape(want)}(?:\s|$)")
    inside = [(e, n) for e, n in safe if pat.search(n)]
    if inside:
        return only(inside)
    if len(want) >= 4:
        scored = sorted(((difflib.SequenceMatcher(None, want, n).ratio(), i) for i, (e, n) in enumerate(safe)), reverse=True)
        if scored and scored[0][0] >= 0.86 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
            return safe[scored[0][1]][0]
    return None


# ---------------------------------------------------------------- the entry point

_PLAY_VIDEO = re.compile(r"^(?:please\s+)?(?:play|put on|watch|start)\s+(?:the\s+|that\s+|a\s+)?(.+?)\s+(?:video|clip|song|track)(?:\s+on\s+youtube)?$")
_BACK_TO = re.compile(r"^(?:please\s+)?(?:go\s+back\s+to|back\s+to|switch\s+(?:back\s+)?to|take me back\s+to|"
                      r"return\s+to)\s+(.+?)(?:\s+please)?$")
_OPEN_MY = re.compile(r"^(?:please\s+)?(?:open|launch|start|show)(?:\s+up)?\s+(.+?)(?:\s+(?:in\s+this|here|for me|please))*$")
_QUOTE = urllib.parse.quote_plus
_ORD_N = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
          "ninth": 9, "tenth": 10, "1st": 1, "2nd": 2, "3rd": 3}
_NTH_VIDEO = re.compile(r"^(?:please\s+)?(?:play|open|click(?:\s+on)?|watch|start)\s+(?:the\s+)?"
                        r"(first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|\d{1,2}(?:st|nd|rd|th)?)\s+"
                        r"(?:video|one|result|clip)(?:\s+on\s+youtube)?$")
# video titles on YouTube home, search and channel pages (old and new layouts), one per video, in page order
_YT_TITLES = ("ytd-rich-item-renderer a#video-title-link, ytd-video-renderer a#video-title, "
              "ytd-grid-video-renderer a#video-title, yt-lockup-view-model h3 a[href*='/watch']")


def match(low: str, bridge_up: bool, ctx=None) -> tuple[str, list[dict]] | None:
    """(say, actions) for an instant command in `low` (lower case, no end punctuation), or None. Needs the extension
    for everything here (`bridge_up`)."""
    low = re.sub(r"\s+", " ", (low or "").replace("’", "'").strip().rstrip(".!?").strip())
    if not low or not bridge_up or len(low) > 90:
        return None
    m = _NTH_VIDEO.match(low)
    if m:   # "play the first video", "open the 3rd one": the Nth video title on the YouTube page in front
        w = m.group(1)
        n = _ORD_N.get(w) or int(re.sub(r"\D", "", w) or 0)
        if 1 <= n <= 30:
            return f"Playing video {n}", [{"do": "web_click_selector", "selector": _YT_TITLES, "nth": n,
                                           "label": f"Video {n}"}]
        return None
    m = _PLAY_VIDEO.match(low)
    if m:
        name = re.sub(r"^(?:the|my)\s+", "", m.group(1).strip())
        if (name and name not in ("the", "a", "my", "that", "video") and len(name.split()) <= 6 and not _DEICTIC.match(name) and not _ORDINAL.search(name)
                and not re.search(r"\b(?:this|that|it|current|same|next|previous|last)\b", name)):
            return f"Playing {name}", [
                {"do": "quiet"},
                {"do": "web_go", "url": f"https://www.youtube.com/results?search_query={_QUOTE(name)}"},
                {"do": "web_click_selector", "selector": "ytd-video-renderer a#video-title, a#video-title", "label": "First video"}]
        return None
    m = _BACK_TO.match(low)
    if m:
        host = site_host(m.group(1))
        if host:
            return f"Back to {_clean_site(m.group(1))}", [_tab_action(host)]
        return None
    m = _OPEN_MY.match(low)
    if m:
        raw = m.group(1)
        counted = bool(re.search(r"\(\d+\+?\)", raw))
        n = _clean_site(raw)
        host = site_host(raw)
        if host and (n in _PERSONAL or n in _aliases or raw.strip() in _aliases or counted):
            return f"Opening {n}", [_tab_action(host)]
        return None
    t = click_target(low)
    if t:
        return f"Clicking {t}", [{"do": "web_click_text", "text": t}]
    return None
