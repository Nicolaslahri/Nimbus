"""secrets_guard: detect and refuse secrets before anything is learned.

Nothing that looks like a secret is ever stored, not even redacted: callers reject with REFUSAL
("I will not store that"). `redact` exists only for logs, UI echo and error messages.

Service (registered as both 'secrets_guard', which core.propose calls, and 'secrets'):
  scan(text)            -> list[Finding]            non-empty means reject
  contains_secret(text) -> bool
  redact(text)          -> str                      secret spans replaced by [redacted]
  scan_action(action)   -> list[Finding]            walks every value of an action dict, flags password fields
  is_password_field(x)  -> bool                     element dict / label string / ctx
  prewrite(ctx, draft)  -> str | None               REFUSAL when a draft (text, triggers, body) holds a secret
  precheck(text)        -> str | None               same for plain text
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any

REFUSAL = "I will not store that"
REDACTED = "[redacted]"
HIGH, MEDIUM = "high", "medium"


@dataclass(frozen=True)
class Finding:
    kind: str
    span: tuple
    severity: str = HIGH


# ---------------------------------------------------------------- patterns
# nimbusd.SECRET / debug_report keyword pattern, copied (nimbusd must not be imported). Only the value is the span.
_KEYWORD_RE = re.compile(r"(?i)\b(?P<kw>key|secret|token|password|passwd|pwd|pw|api[_-]?key|client_secret)\b\s*[\"':=][\"':= ]*"
                         r"(?P<v>[^\s\"',}]+)")
_WEAK_KW = {"key", "secret", "token"}                      # ordinary words too: "shortcut key: ctrl+t"
_PREFIXES = [  # (kind, regex) - well-known credential formats
    ("openai-style key", r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}"),
    ("github token", r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})"),
    ("slack token", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    ("aws key id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    ("google api key", r"\bAIza[0-9A-Za-z_\-]{30,}"),
    ("stripe key", r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"),
    ("private key block", r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----(?:[\s\S]*?-----END (?:[A-Z0-9]+ )*"
                          r"PRIVATE KEY(?: BLOCK)?-----|[\s\S]*)"),
    ("bearer token", r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]{16,}=*"),
]
_PREFIX_RE = [(k, re.compile(p)) for k, p in _PREFIXES]
_NOT_PASSWORDS = {"required", "wrong", "incorrect", "invalid", "empty", "hidden", "missing", "correct", "expired",
                  "too", "not", "the", "a", "an", "your", "my", "case", "stored", "saved", "visible", "shown",
                  "blank", "optional", "mandatory", "weak", "strong", "fine", "ok", "okay", "set", "none", "null"}
_PASSWORD_RE = re.compile(r"(?i)\b(?P<kw>pass(?:word|wd|code|phrase)?|pwd|pw|secret|api[ _-]?key|apikey|access[ _-]?token|token)\b"
                          r"(?:\s+for\s+[\w.@-]+(?:\s+[\w.@-]+)?)?\s*(?:is|are|=|:)\s*[\"'`]?(?P<v>\S{4,})")
# "password Tr0ub4dor&3" with no separator: only when the next word looks like a credential (digit or symbol in it)
_PASSWORD_BARE_RE = re.compile(r"(?i)\b(?:password|passwd|pwd|passcode|passphrase|pw|creds|credentials?)\s+(?:is\s+)?[\"'`]?(?P<v>(?=\S*[0-9!@#$%^&*])\S{6,})")
# "log in with hunter2xyz as my password": the value comes first
_PASSWORD_REV_RE = re.compile(r"(?i)(?<!\S)(?P<v>\S{4,200})\s+(?:as|is|for)\s+(?:my|the|his|her|our|your)\s+(?:\w+\s+)?"
                              r"(?:pass(?:word|wd|code|phrase)?|pwd|pin|otp|secret|api[ _-]?key|token)\b")
_URLCRED_RE = re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s/:@]+:(?P<v>[^\s/@]+)@")
_BASIC_RE = re.compile(r"(?i)\bbasic\s+(?P<v>[A-Za-z0-9+/]{16,}={0,2})")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CVV_RE = re.compile(r"(?i)\b(?:cvv2?|cvc2?|security code)\b\W{0,3}(?:is\s+)?(?P<v>\d{3,4})\b")
_ID_RE = re.compile(r"(?i)\b(?:ssn|social security(?: number)?|aadha?ar(?: number)?|passport(?: number)?|account number|"
                    r"routing number|sort code)\b\W{0,3}(?:is\s+)?(?P<v>(?=[A-Z0-9 -]*\d)[A-Z0-9][A-Z0-9 -]{5,})")
_SEED_RE = re.compile(r"(?i)\b(?:seed|recovery|mnemonic|secret recovery)\s+(?:phrase|words?)\b\W{0,3}(?:is\s+)?"
                      r"(?P<v>(?:[a-z]{3,8}\s+){11,}[a-z]{3,8})")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_HEXKEY_RE = re.compile(r"\b0x[0-9a-fA-F]{64}\b")
_OTP_RE = re.compile(r"(?i)\b(?:otp|one[- ]time (?:code|password)|verification code|security code|2fa code|pin)\b"
                     r"\s*(?:is|=|:)?\s*[\"']?(\d{4,8})\b")
_CARD_RE = re.compile(r"(?<![\w.])(?:\d[ -]?){13,19}(?![\w.-])")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_+=\-]{24,}")
_URL_RE = re.compile(r"\b[a-z][a-z0-9+.\-]*://\S+|\bwww\.\S+", re.I)
_PATH_RE = re.compile(r"(?:(?<=[\s\"'(=:])|^)(?:~|\.{1,2})?(?:/[^\s/\"']+)+/?|[A-Za-z]:\\[^\s\"']+")
_ENTROPY_MIN, _ENTROPY_LEN = 4.0, 24


def _weak_ok(v: str) -> bool:
    """A value after a weak keyword (key/secret/token) counts only if it looks like a credential, not a word."""
    v = v.strip(".,;!?)\"'`")
    if len(v) >= 16:
        return True
    return len(v) >= 6 and (any(c.isdigit() for c in v) or (v != v.lower() and v != v.upper()))


def _iban_ok(v: str) -> bool:
    v = v[4:] + v[:4]
    try:
        return int("".join(str(int(c, 36)) for c in v)) % 97 == 1
    except ValueError:
        return False


def luhn_ok(digits: str) -> bool:
    if not digits.isdigit() or not 13 <= len(digits) <= 19:
        return False
    tot, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        tot, alt = tot + d, not alt
    return tot % 10 == 0


def entropy(s: str) -> float:
    if not s:
        return 0.0
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


def _inside(span: tuple, areas: list) -> bool:
    return any(a <= span[0] and span[1] <= b for a, b in areas)


def _high_entropy(text: str, skip: list) -> list:
    areas = [m.span() for r in (_URL_RE, _PATH_RE) for m in r.finditer(text)]
    out = []
    for m in _TOKEN_RE.finditer(text):
        tok, sp = m.group(0), m.span()
        if _inside(sp, areas) or _inside(sp, skip):
            continue
        before = text[sp[0] - 1] if sp[0] else ""
        after = text[sp[1]] if sp[1] < len(text) else ""
        if (before and before in "/\\.") or (after and after in "/\\") or (after == "." and text[sp[1]:sp[1] + 2].strip(".").isalnum()):
            continue                                       # a path or file/domain piece
        classes = sum(bool(re.search(p, tok)) for p in ("[a-z]", "[A-Z]", "[0-9]"))
        if classes < 2 or not re.search(r"[0-9]", tok) or tok.count("-") + tok.count("_") > len(tok) // 3:
            continue                                       # a slug or snake_case name, not a random token
        if re.fullmatch(r"[0-9a-fA-F]+", tok) and len(tok) in (32, 40, 64):
            continue                                       # md5/sha1/sha256 hex digests and full git hashes
        if re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", tok) and tok[0] in "01":
            continue                                       # a learning item / episode id (ULID), not a credential
        if entropy(tok) >= _ENTROPY_MIN:
            out.append(Finding("high-entropy token", sp, MEDIUM))
    return out


_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))


def _normalise(text: str):
    """NFKC + drop zero-width characters, so fullwidth letters and zero-width splits cannot dodge the patterns.
    Returns (normalised, map) where map[i] is the offset in the original text, or (text, None) when unchanged."""
    if text.isascii():
        return text, None
    out, idx = [], []
    for i, ch in enumerate(text):
        if ord(ch) in _INVISIBLE:
            continue
        n = unicodedata.normalize("NFKC", ch)
        out.append(n)
        idx.extend([i] * len(n))
    norm = "".join(out)
    return (text, None) if norm == text else (norm, idx)


_LEET = str.maketrans("013457@$!", "oleastas" "i")
_KW_WORD = re.compile(r"(?i)\b(?:pass(?:word|wd|code|phrase)|pwd|passw\w{0,5}|p[a@4]ss\w*|s[e3]cr[e3]t|t[o0]k[e3]n|cr[e3]ds?|"
                      r"cr[e3]d[e3]nt[i1!]als?|otp)\b")
_SPACED = re.compile(r"(?i)(?:\b\w[ ._\-*]){3,}\w\b")


def _unleet(text: str) -> str:
    """Length-preserving: leetspeak keywords ("passw0rd", "s3cret") written as plain words, so the patterns see them."""
    def fix(m: "re.Match") -> str:
        w = m.group(0)
        return w.translate(_LEET) if re.search(r"[0-9@$!]", w) else w
    return re.sub(r"(?i)\b[\w@$!]*[0-9@$!][\w@$!]*\b", lambda m: fix(m) if _KW_WORD.fullmatch(m.group(0).translate(_LEET)) or
                  re.fullmatch(r"(?i)(?:pass(?:word|wd|code)|pwd|secret|token|creds?|credentials?|otp)", m.group(0).translate(_LEET)) else m.group(0), text)


_CHUNK, _OVERLAP = 6000, 800


def _scan_chunked(text: str) -> list:
    """The patterns are not all linear: a huge input is scanned in overlapping pieces so one utterance cannot stall the daemon."""
    if len(text) <= _CHUNK + _OVERLAP:
        return _scan(text)
    out: list = []
    pos = 0
    while pos < len(text):
        end = min(len(text), pos + _CHUNK)
        if end < len(text):
            cut = text.rfind(" ", end - 200, end)
            end = cut if cut > pos else end
        piece_end = min(len(text), end + _OVERLAP)
        out += [Finding(f.kind, (f.span[0] + pos, f.span[1] + pos), f.severity) for f in _scan(text[pos:piece_end])]
        if end >= len(text):
            break
        pos = end
    return sorted(set(out), key=lambda f: (f.span[0], -f.span[1]))


def scan(text: Any) -> list:
    """Every secret-looking span in `text` as Finding(kind, span, severity); [] when clean."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    if not text:
        return []
    text, idx = _normalise(text)
    found = _scan_chunked(text)
    if not found and len(text) <= 4000:
        un = _unleet(text)
        if un != text:
            found = _scan(un)
        if not found and _SPACED.search(text):             # "p a s s w o r d is ...": letters spread out to dodge the patterns
            squeezed = _SPACED.sub(lambda m: re.sub(r"[ ._\-*]", "", m.group(0)), text)
            if squeezed != text and (_scan(squeezed) or _scan(_unleet(squeezed))):
                found = [Finding("obfuscated secret", (0, len(text)))]
    if idx is not None:
        n = len(idx)
        found = [Finding(f.kind, (idx[min(f.span[0], n - 1)], idx[min(max(f.span[1], 1) - 1, n - 1)] + 1), f.severity)
                 for f in found]
    return found


def _scan(text: str) -> list:
    found: list = []
    for kind, rx in _PREFIX_RE:
        found += [Finding(kind, m.span()) for m in rx.finditer(text)]
    for m in _KEYWORD_RE.finditer(text):
        v = m.group("v")
        if len(v) >= 4 and v.lower() not in _NOT_PASSWORDS and not v.startswith("[") and \
                (m.group("kw").lower() not in _WEAK_KW or _weak_ok(v)):
            found.append(Finding("credential value", m.span("v")))
    for m in _PASSWORD_RE.finditer(text):
        v = m.group("v").strip(".,;!?)\"'`")
        if len(v) >= 4 and v.lower() not in _NOT_PASSWORDS and v != REDACTED and not v.startswith("[") and \
                (m.group("kw").lower() not in _WEAK_KW or _weak_ok(v)):
            found.append(Finding("password", (m.start("v"), m.start("v") + len(v))))
    for m in _PASSWORD_REV_RE.finditer(text):
        v = m.group("v").strip(".,;!?)\"'`")
        if len(v) >= 4 and v.lower() not in _NOT_PASSWORDS and not v.startswith("[") and (_weak_ok(v) or any(c.isdigit() for c in v)):
            found.append(Finding("password", (m.start("v"), m.start("v") + len(v))))
    for rx, kind in ((_PASSWORD_BARE_RE, "password"), (_URLCRED_RE, "url credential"), (_BASIC_RE, "basic auth"),
                     (_CVV_RE, "card code"), (_ID_RE, "identity number"), (_SEED_RE, "recovery phrase")):
        found += [Finding(kind, m.span("v")) for m in rx.finditer(text) if not m.group("v").startswith("[")]
    found += [Finding("identity number", m.span()) for m in _SSN_RE.finditer(text)]
    found += [Finding("bank account", m.span()) for m in _IBAN_RE.finditer(text) if _iban_ok(m.group(0))]
    found += [Finding("private key", m.span()) for m in _HEXKEY_RE.finditer(text)]
    for m in _OTP_RE.finditer(text):
        found.append(Finding("one-time code", m.span(1)))
    for m in _CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if luhn_ok(digits) and len(set(digits)) > 1:
            found.append(Finding("card number", m.span()))
    found += _high_entropy(text, [f.span for f in found])
    found.sort(key=lambda f: (f.span[0], -f.span[1]))
    return found


def contains_secret(text: Any) -> bool:
    return bool(scan(text))


def redact(text: Any) -> str:
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    spans = sorted(f.span for f in scan(text))
    out, pos = [], 0
    for a, b in spans:
        if b <= pos:
            continue
        out.append(text[pos:max(a, pos)])
        out.append(REDACTED)
        pos = b
    out.append(text[pos:])
    return "".join(out)


# ---------------------------------------------------------------- password fields
_PW_NAME_RE = re.compile(r"(?i)\b(?:pass(?:word|wd|code|phrase)?|pwd|pin|cvv|cvc|security code|otp|2fa|passkey|"
                         r"secret|master key)\b|current-password|new-password|one-time-code")
_PW_ROLES = {"password", "password text", "password_text", "password edit", "password_edit", "passwordedit"}
_PW_TITLE_RE = re.compile(r"(?i)\bpassword|passphrase|authentication required|unlock (?:keyring|login|wallet)|polkit|"
                          r"\bsudo\b|enter pin")
_NOT_INPUT = {"link", "button", "heading", "label", "text", "statictext", "static", "menu item", "menuitem", "image",
              "push button", "hyperlink", "paragraph"}
_ATTRS = ("type", "input_type", "inputtype", "role", "name", "label", "aria_label", "aria-label", "placeholder",
          "autocomplete", "id", "title", "description", "hint", "text_field_type", "css", "selector", "sel", "xpath", "query",
          "field", "element_name")


def is_password_field(x: Any) -> bool:
    """True for a password-like element dict, a bare label string, or a ctx/element object."""
    if x is None:
        return False
    if isinstance(x, str):
        return bool(_PW_NAME_RE.search(x))
    if isinstance(x, dict):
        d = {str(k).lower(): v for k, v in x.items()}
        if d.get("is_password") or d.get("password") is True or d.get("secure") is True or d.get("secure_text") is True:
            return True
        for key in ("element", "focused", "field", "target"):
            if isinstance(d.get(key), (dict, str)) and is_password_field(d[key]):
                return True
        role = str(d.get("role") or "").lower()
        typ = str(d.get("type") or d.get("input_type") or d.get("inputtype") or "").lower()
        if typ == "password" or role in _PW_ROLES or "password" in role:
            return True
        if role in _NOT_INPUT or typ in ("button", "submit", "link", "checkbox", "radio"):
            return False                                   # "Forgot password?" link, "Show password" checkbox
        return any(isinstance(d.get(k), str) and _PW_NAME_RE.search(d[k]) for k in _ATTRS if k not in ("type", "role"))
    for key in ("element", "focused", "field"):
        v = getattr(x, key, None)
        if v is not None and is_password_field(v):
            return True
    if hasattr(x, "window") or hasattr(x, "app"):         # a TurnCtx: only the window title can hint at it
        return bool(_PW_TITLE_RE.search(str(getattr(x, "window", "") or "")))
    return False


# ---------------------------------------------------------------- actions and drafts
_SECRET_KEYS = re.compile(r"(?i)^(?:password|passwd|pwd|passphrase|secret|token|api[_-]?key|apikey|access[_-]?token|"
                          r"client[_-]?secret|otp|pin|cvv|cvc|card[_-]?number)$")


def _walk(o: Any, path: str = ""):
    if isinstance(o, dict):
        for k, v in o.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k))
    elif isinstance(o, (list, tuple)):
        for i, v in enumerate(o):
            yield from _walk(v, f"{path}[{i}]")
    else:
        yield path, o


def scan_action(action: Any) -> list:
    """Secrets inside an action dict (any depth), or an action aimed at a password field."""
    if not isinstance(action, dict):
        return scan(action if isinstance(action, str) else json.dumps(action, default=str))
    found: list = []
    do = str(action.get("do") or action.get("call") or "")
    flat = action
    if isinstance(action.get("args"), dict):                  # the stored form {"do": ..., "args": {...}}
        flat = {**{k: v for k, v in action.items() if k != "args"}, **action["args"]}
    if flat.get("password") or (do in ("type", "type_in", "web_type", "key", "paste", "web_fill", "fill", "web_input") and is_password_field(flat)):
        found.append(Finding("password field input", (0, 0)))
    for path, v in _walk(action):
        last = re.split(r"[.\[]", path)[-1].rstrip("]")
        if isinstance(v, str):
            if _SECRET_KEYS.match(last) and len(v.strip()) >= 4 and v.strip().lower() not in _NOT_PASSWORDS:
                found.append(Finding(f"secret in '{last}'", (0, len(v))))
            else:
                found += [Finding(f.kind, f.span, f.severity) for f in scan(v)]
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and _SECRET_KEYS.match(last):
            found.append(Finding(f"secret in '{last}'", (0, len(str(v)))))
    return found


def precheck(text: Any) -> str | None:
    return REFUSAL if contains_secret(text) else None


def prewrite(ctx: Any, draft: Any) -> str | None:
    """Pre-write check: REFUSAL when any part of a draft (text, triggers, body) holds a secret, else None."""
    parts = []
    for name in ("text", "trigger"):
        parts.append(str(getattr(draft, name, "") or ""))
    trig = getattr(draft, "triggers", None)
    if callable(trig):
        try:
            parts += [str(t) for t in trig()]
        except Exception:  # noqa: BLE001
            pass
    body = getattr(draft, "body", None)
    if isinstance(body, dict):
        steps = body.get("steps")
        for s in steps if isinstance(steps, list) else []:
            if isinstance(s, dict) and scan_action(s):
                return REFUSAL
        parts.append(json.dumps(body, ensure_ascii=False, default=str))
    elif body:
        parts.append(str(body))
    return REFUSAL if scan(" \n".join(parts)) else None


class Service:
    """Registered as L.service('secrets_guard') and L.service('secrets')."""
    REFUSAL = REFUSAL
    scan = staticmethod(scan)
    contains_secret = staticmethod(contains_secret)
    redact = staticmethod(redact)
    scan_action = staticmethod(scan_action)
    is_password_field = staticmethod(is_password_field)
    precheck = staticmethod(precheck)
    prewrite = staticmethod(prewrite)


def register(L) -> None:
    svc = Service()
    L.register_service("secrets_guard", svc)
    L.register_service("secrets", svc)
