# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Origin logic for the wallet: may this page receive this item?

Pure functions, no I/O except reading the bundled Public Suffix List once. The extension has a JavaScript twin;
both must pass tests/vectors/origin.json (cases, skeletons, eTLD+1 and the confusable table itself).

The rule is an EXACT origin match: https scheme, ASCII host, same port, host listed in the binding. Everything else
is a refusal. The eTLD+1 and skeleton logic does not widen what is allowed. It only decides WHY we refuse, so the UI
can show a loud "look-alike site" warning instead of a quiet mismatch, and so every look-alike is refused even if
somebody later adds a laxer rule elsewhere.

Refused always, even when the binding lists them: punycode (xn--) and non-ASCII hosts, IP hosts, single-label and
public-suffix hosts, userinfo, paths, non-https, trailing dots, odd ports.

The skeleton is a SUBSET of the UTS #39 confusable table (Latin look-alikes from Cyrillic, Greek, Armenian, plus
ASCII tricks such as rn/m, vv/w, 0/o, 1/l). Over-mapping only causes extra refusals, never extra fills.

The Public Suffix List (wallet/data/public_suffix_list.dat.gz) is MPL 2.0, copied unmodified; its licence header
is kept inside the file."""
from __future__ import annotations

import functools
import gzip
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Optional

__all__ = ["Verdict", "ParsedOrigin", "OriginError", "parse_origin", "origin_matches", "public_suffix", "etld1",
           "skeleton", "scripts_of", "is_mixed_script", "origin_of_url", "validate_binding_origin", "warning_text",
           "CONFUSABLES", "SUSPICIOUS_REASONS", "load_psl"]

PSL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "public_suffix_list.dat.gz")
MAX_ORIGIN_LEN = 300

# Reasons that mean "this looks like an attack", not just "not the listed site". The UI shows the warning card.
SUSPICIOUS_REASONS = frozenset({"punycode", "mixed_script", "confusable", "lookalike", "embedded_domain", "userinfo",
                                "brand_in_domain"})

_WARN = {
    "ok": "Origin matches.",
    "malformed": "The page address is not a valid web origin.",
    "not_https": "This page is not on https, so nothing will be filled.",
    "userinfo": "The address contains a user name part (user@host), a classic phishing trick.",
    "not_an_origin": "Expected an origin (scheme and host), got a path or query.",
    "ip_host": "The page is on a raw IP address.",
    "bad_port": "The page uses an invalid port.",
    "trailing_dot": "The host name ends with a dot.",
    "invalid_host": "The host name is not valid.",
    "no_registrable_domain": "The host is not a normal registrable domain.",
    "public_suffix": "The host is a public suffix, not a site.",
    "punycode": "The host uses international (punycode) characters, which can imitate a real site.",
    "mixed_script": "The host mixes alphabets (for example Latin and Cyrillic), which can imitate a real site.",
    "confusable": "The host looks like a saved site but is a different address.",
    "lookalike": "The host looks like a saved site but is a different domain.",
    "embedded_domain": "The saved site's name appears inside a different domain.",
    "brand_in_domain": "The host contains the saved site's name but belongs to another domain.",
    "port_mismatch": "Same host as the saved site but a different port.",
    "subdomain_not_listed": "Same domain as the saved site but a subdomain you did not allow.",
    "origin_mismatch": "This is not a site the item is saved for.",
    "no_binding": "The item has no allowed sites.",
}


def warning_text(reason: str) -> str:
    return _WARN.get(reason, _WARN["origin_mismatch"])


class OriginError(ValueError):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str
    origin: Optional[str] = None      # normalised origin of the page, when it parsed
    etld1: Optional[str] = None
    matched: Optional[str] = None     # the binding entry that matched

    def __bool__(self) -> bool:
        return self.ok

    @property
    def suspicious(self) -> bool:
        return (not self.ok) and self.reason in SUSPICIOUS_REASONS


@dataclass(frozen=True)
class ParsedOrigin:
    origin: str          # "https://host[:port]" with default port dropped
    host: str            # ASCII (punycode form) when idn is False; the Unicode host when the input was non-ASCII
    port: Optional[int]
    idn: bool            # any xn-- label or non-ASCII character
    unicode_host: str    # host with xn-- labels decoded (equals host when not idn)


# ------------------------------------------------------------------------------------------------ public suffix list

@dataclass(frozen=True)
class _Psl:
    rules: frozenset
    wild: frozenset      # "*.x" stored as "x"
    exc: frozenset       # "!x" stored as "x"


def _to_ascii_rule(rule: str) -> str:
    out = []
    for lab in rule.split("."):
        if lab.isascii():
            out.append(lab)
        else:
            out.append("xn--" + unicodedata.normalize("NFC", lab).lower().encode("punycode").decode("ascii"))
    return ".".join(out)


def load_psl(path: str = PSL_PATH, include_private: bool = True) -> _Psl:
    opener = gzip.open if path.endswith(".gz") else open
    rules, wild, exc = set(), set(), set()
    private = False
    with opener(path, "rt", encoding="utf-8") as f:  # type: ignore[operator]
        for raw in f:
            line = raw.strip()
            if line.startswith("// ===BEGIN PRIVATE"):
                private = True
            if not line or line.startswith("//"):
                continue
            if private and not include_private:
                continue
            line = line.split()[0]
            if line.startswith("!"):
                exc.add(_to_ascii_rule(line[1:]))
            elif line.startswith("*."):
                wild.add(_to_ascii_rule(line[2:]))
            else:
                rules.add(_to_ascii_rule(line))
    return _Psl(frozenset(rules), frozenset(wild), frozenset(exc))


@functools.lru_cache(maxsize=1)
def _psl() -> _Psl:
    return load_psl()


def public_suffix(host: str, psl: Optional[_Psl] = None) -> str:
    """The public suffix of an ASCII host (PSL algorithm; unknown TLDs count as suffixes via the default * rule)."""
    p = psl or _psl()
    labels = host.lower().split(".")
    n = len(labels)
    best = 1  # default rule "*"
    for i in range(n):
        cand = ".".join(labels[i:])
        k = n - i
        if cand in p.exc:
            return ".".join(labels[i + 1:])
        if cand in p.rules and k > best:
            best = k
        parent = ".".join(labels[i + 1:])
        if i + 1 < n and parent in p.wild and k > best:
            best = k
    return ".".join(labels[n - best:])


def etld1(host: str, psl: Optional[_Psl] = None) -> Optional[str]:
    """Registrable domain (public suffix plus one label), or None when host is itself a public suffix."""
    labels = host.lower().split(".")
    suffix = public_suffix(host, psl)
    k = len(suffix.split("."))
    if len(labels) <= k:
        return None
    return ".".join(labels[len(labels) - k - 1:])


# ------------------------------------------------------------------------------------------------ scripts, skeleton

_SCRIPT_FIRST = {"CJK": "HAN", "IDEOGRAPHIC": "HAN", "HALFWIDTH": "KATAKANA", "FULLWIDTH": "LATIN"}
_ALLOWED_COMBOS = (frozenset({"HAN", "HIRAGANA", "KATAKANA"}), frozenset({"HAN", "BOPOMOFO"}), frozenset({"HAN", "HANGUL"}))


def _script(ch: str) -> Optional[str]:
    if ch.isascii():
        return "LATIN" if ch.isalpha() else None
    cat = unicodedata.category(ch)
    if cat.startswith("M") or cat.startswith("N") or cat.startswith("P") or cat.startswith("S") or cat.startswith("Z"):
        return None
    try:
        first = unicodedata.name(ch).split()[0]
    except ValueError:
        return "UNKNOWN"
    return _SCRIPT_FIRST.get(first, first)


def scripts_of(label: str) -> frozenset:
    return frozenset(s for s in (_script(c) for c in label) if s)


def is_mixed_script(label: str) -> bool:
    """True when one label mixes scripts, except the UTS #39 allowed East Asian combinations."""
    s = scripts_of(label)
    if len(s) <= 1:
        return False
    return not any(s <= combo for combo in _ALLOWED_COMBOS)


# Latin look-alikes (UTS #39 confusables subset). Keys are single characters.
CONFUSABLES: dict = {}
for _src, _dst in (
    ("аɑαａ", "a"), ("ьƅ", "b"), ("сϲϲⅽ", "c"), ("ԁⅾ", "d"), ("еҽℯ", "e"), ("ғ", "f"), ("ɡց", "g"), ("һհ", "h"),
    ("іıιⅰӏ", "i"), ("јϳ", "j"), ("κкқ", "k"), ("ⅼ", "l"), ("ṃⅿм", "m"), ("ոո", "n"), ("оοօ०", "o"), ("рρ", "p"),
    ("ԛ", "q"), ("г", "r"), ("ѕ", "s"), ("τт", "t"), ("υս", "u"), ("νѵ", "v"), ("ѡԝ", "w"), ("хχ", "x"),
    ("уγү", "y"), ("ᴢ", "z"),
):
    for _c in _src:
        CONFUSABLES[_c] = "l" if _dst == "i" else _dst
for _c, _d in (("ǀ", "l"), ("l", "l"), ("1", "l"), ("i", "l"), ("0", "o"), ("ɩ", "l")):
    CONFUSABLES[_c] = _d
_MULTI = (("rn", "m"), ("vv", "w"), ("cl", "d"))


def skeleton(s: str) -> str:
    """Compare-only form: NFKC, casefold, strip combining marks, map look-alikes to a canonical letter."""
    s = unicodedata.normalize("NFKC", s).casefold()
    s = "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.category(c).startswith("M"))
    s = "".join(CONFUSABLES.get(c, c) for c in s)
    for a, b in _MULTI:
        s = s.replace(a, b)
    return s


def _loose(s: str) -> str:
    return skeleton(s).replace("-", "")


# ------------------------------------------------------------------------------------------------ parsing

_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_PORT_RE = re.compile(r"^[1-9][0-9]{0,4}$")


def _looks_numeric_host(host: str) -> bool:
    last = host.rsplit(".", 1)[-1]
    return bool(re.fullmatch(r"[0-9]+", last) or re.fullmatch(r"0[xX][0-9a-fA-F]*", last))


def parse_origin(s: Any) -> ParsedOrigin:
    """Strict parse of "https://host[:port]" (one trailing slash tolerated). Raises OriginError(reason)."""
    if not isinstance(s, str) or not s or len(s) > MAX_ORIGIN_LEN:
        raise OriginError("malformed")
    if any(ord(c) < 0x21 or ord(c) == 0x7F for c in s) or "\\" in s or "%" in s:
        raise OriginError("malformed")
    low_head = s[:8].lower()
    if low_head != "https://":
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", s):
            raise OriginError("not_https")
        raise OriginError("malformed")
    rest = s[8:]
    if "@" in rest.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]:
        raise OriginError("userinfo")
    if rest.endswith("/") and not any(c in rest[:-1] for c in "/?#"):
        rest = rest[:-1]
    if not rest or any(c in rest for c in "/?#"):
        raise OriginError("not_an_origin" if rest else "malformed")
    if rest.startswith("["):
        raise OriginError("ip_host")
    host, port_s = rest, None
    if ":" in rest:
        host, port_s = rest.rsplit(":", 1)
        if ":" in host:
            raise OriginError("malformed")
        if not _PORT_RE.match(port_s) or int(port_s) > 65535:
            raise OriginError("bad_port")
    if not host:
        raise OriginError("malformed")
    if host.endswith("."):
        raise OriginError("trailing_dot")
    port = None if port_s is None or int(port_s) == 443 else int(port_s)
    idn = False
    ascii_only = host.isascii()
    host_l = host.lower() if ascii_only else unicodedata.normalize("NFC", host).casefold()
    if ascii_only and _looks_numeric_host(host_l):
        raise OriginError("ip_host")
    labels = host_l.split(".")
    if any(l == "" for l in labels):
        raise OriginError("invalid_host")
    uni_labels, ascii_labels = [], []
    for lab in labels:
        if lab.isascii():
            if not _LABEL_RE.match(lab):
                raise OriginError("invalid_host")
            if lab.startswith("xn--"):
                idn = True
                try:
                    dec = lab[4:].encode("ascii").decode("punycode")
                except (UnicodeError, ValueError):
                    raise OriginError("invalid_host") from None
                if not dec or dec.isascii():
                    raise OriginError("invalid_host")
                uni_labels.append(dec)
            else:
                uni_labels.append(lab)
            ascii_labels.append(lab)
        else:
            idn = True
            if any(not (c.isalnum() or c == "-" or unicodedata.category(c).startswith("M")) for c in lab) or lab.startswith("-") or lab.endswith("-"):
                raise OriginError("invalid_host")
            uni_labels.append(lab)
            try:
                ascii_labels.append("xn--" + lab.encode("punycode").decode("ascii"))
            except UnicodeError:
                raise OriginError("invalid_host") from None
    ascii_host = ".".join(ascii_labels)
    if len(ascii_host) > 253 or any(len(l) > 63 for l in ascii_labels):
        raise OriginError("invalid_host")
    if "." not in ascii_host:
        raise OriginError("no_registrable_domain")
    origin = "https://" + ascii_host + (f":{port}" if port else "")
    return ParsedOrigin(origin, ascii_host, port, idn, ".".join(uni_labels))


def origin_of_url(url: Any) -> Optional[str]:
    """Origin string of a full https URL via the same strict rules (path, query and fragment dropped), or None."""
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        return None
    m = re.match(r"^(https://[^/?#]*)", url, re.I)
    try:
        return parse_origin(m.group(1)).origin if m else None
    except OriginError:
        return None


# ------------------------------------------------------------------------------------------------ the gate

def _safe_parse(o: Any) -> Optional[ParsedOrigin]:
    try:
        return parse_origin(o)
    except OriginError:
        return None


def _bound(binding: Any) -> list:
    lists: Iterable = (getattr(binding, "origins", None) or [], getattr(binding, "payment_iframe_origins", None) or [])
    out = []
    for lst in lists:
        for o in lst:
            p = _safe_parse(o)
            if p is not None and not p.idn:
                out.append(p)
    return out


def _sld(host: str) -> Optional[str]:
    e = etld1(host)
    return e.split(".")[0] if e else None


def _why_not(page: ParsedOrigin, bound: list) -> str:
    """Pick the most informative refusal reason (all of them refuse)."""
    page_e = etld1(page.host)
    for b in bound:
        if page.host == b.host and page.port != b.port:
            return "port_mismatch"
    for b in bound:
        if page_e and page_e == etld1(b.host):
            return "subdomain_not_listed"
    page_sld = _sld(page.host) or ""
    for b in bound:
        b_e = etld1(b.host) or b.host
        if ("." + b_e + ".") in ("." + page.host + "."):
            return "embedded_domain"
    for b in bound:
        b_sld = _sld(b.host) or ""
        if page_sld and b_sld and _loose(page_sld) == _loose(b_sld):
            return "lookalike"
    for b in bound:
        b_sld = _sld(b.host) or ""
        if len(b_sld) >= 4 and b_sld in page.host.replace("-", "").replace(".", ""):
            return "brand_in_domain"
    return "origin_mismatch"


def origin_matches(origin: Any, binding: Any) -> Verdict:
    """The wallet's origin gate. binding is anything with .origins and .payment_iframe_origins (OriginBinding)."""
    try:
        page = parse_origin(origin)
    except OriginError as e:
        return Verdict(False, e.reason)
    e1 = etld1(page.host)
    bound = _bound(binding)
    if page.idn:
        reason = "punycode"
        if any(is_mixed_script(l) for l in page.unicode_host.split(".")):
            reason = "mixed_script"
        else:
            sk = _loose(page.unicode_host)
            if any(sk == _loose(b.host) or sk.split(".")[0] == _loose((_sld(b.host) or "")) for b in bound):
                reason = "confusable"
        return Verdict(False, reason, page.origin, e1)
    if e1 is None:
        return Verdict(False, "public_suffix", page.origin, None)
    if not bound:
        return Verdict(False, "no_binding", page.origin, e1)
    for b in bound:
        if b.origin == page.origin:
            return Verdict(True, "ok", page.origin, e1, b.origin)
    return Verdict(False, _why_not(page, bound), page.origin, e1)


def validate_binding_origin(origin: Any) -> Verdict:
    """For put/set_binding: an origin may be bound only if it could ever match (https, ASCII, a real site)."""
    try:
        p = parse_origin(origin)
    except OriginError as e:
        return Verdict(False, e.reason)
    if p.idn:
        return Verdict(False, "punycode", p.origin)
    e1 = etld1(p.host)
    if e1 is None:
        return Verdict(False, "public_suffix", p.origin)
    return Verdict(True, "ok", p.origin, e1)
