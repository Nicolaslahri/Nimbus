# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""The single redaction choke point. Applied at every sink: emit(), log_line(), model notes, logging, crash hooks.

Two layers:
  1. A registry of live secrets (registered when a SecretBuf is created, unregistered on wipe) matched in every
     common encoding: raw, JSON-escaped, base64 (all 3 alignments, std and urlsafe), hex, URL-encoded, reversed,
     digit-grouped card forms and a 6-char tail fragment.
  2. A pattern layer for secrets the registry never saw: Luhn-valid card numbers, UPI ids, CVV/OTP in context,
     bearer tokens, JWTs, BW_SESSION-style strings and password=... pairs.

Limits (stated honestly): a secret that was transformed in some other way (encrypted, split across fields, typed
one character per event) is not recognised. Secrets shorter than 6 characters (a CVV, an OTP) are matched only as
whole tokens, which can also hide an unrelated number with the same digits in a log line; that is the safe side.
Python cannot zero strings, so copies of a secret made by callers outside SecretBuf are outside this module's reach.
"""
from __future__ import annotations

import base64
import binascii
import dataclasses
import json
import logging
import re
import sys
import threading
import urllib.parse
from typing import Any

MARK = "[redacted"
_lock = threading.RLock()
_registry: dict[int, tuple[str, list[str]]] = {}   # token -> (kind, variants)
_next_token = 1
_compiled: "re.Pattern[str] | None" = None
_kind_of: dict[str, str] = {}                      # variant -> kind (for the label)
_dirty = True


class RedactionError(Exception):
    pass


# ---------------------------------------------------------------- registry

def _b64_alignments(raw: bytes) -> list[str]:
    out: list[str] = []
    for urlsafe in (False, True):
        enc = base64.urlsafe_b64encode if urlsafe else base64.b64encode
        for k in (0, 1, 2):
            data = b"\x00" * k + raw
            e = enc(data).decode("ascii")
            start = {0: 0, 1: 2, 2: 3}[k]
            e = e.rstrip("=")
            if len(data) % 3:
                e = e[:-1]  # the last char also carries bits of whatever follows
            e = e[start:]
            if len(e) >= 6:
                out.append(e)
    return out


def _variants(secret: "str | bytes | bytearray", kind: str) -> list[str]:
    raw = bytes(secret) if not isinstance(secret, str) else secret.encode("utf-8")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    v: set[str] = {text}
    v.add(json.dumps(text, ensure_ascii=True)[1:-1])
    v.add(json.dumps(text, ensure_ascii=False)[1:-1])
    v.update(_b64_alignments(raw))
    v.add(raw.hex())
    v.add(raw.hex().upper())
    v.add(urllib.parse.quote(text, safe=""))
    v.add(urllib.parse.quote_plus(text))
    v.add(urllib.parse.quote(text, safe="").lower())
    v.add(text[::-1])
    digits = re.sub(r"[ -]", "", text)
    if digits.isdigit() and 13 <= len(digits) <= 19:
        for sep in (" ", "-"):
            v.add(sep.join(digits[i:i + 4] for i in range(0, len(digits), 4)))
        if len(digits) == 15:  # Amex 4-6-5
            for sep in (" ", "-"):
                v.add(sep.join((digits[:4], digits[4:10], digits[10:])))
        v.add(digits)
    if len(text) >= 12:
        v.add(text[-6:])  # last-N fragment; masked hints show only 4, so these never collide with them
    v.discard("")
    return sorted(v, key=len, reverse=True)


def register(secret: "str | bytes | bytearray | None", kind: str = "secret") -> int:
    """Start redacting this value (and its encodings). Returns a token for unregister()."""
    global _next_token, _dirty
    if secret is None or len(secret) == 0:
        return 0
    variants = _variants(secret, kind)
    with _lock:
        tok = _next_token
        _next_token += 1
        _registry[tok] = (kind, variants)
        _dirty = True
    return tok


def unregister(token: int) -> None:
    global _dirty
    if not token:
        return
    with _lock:
        if _registry.pop(token, None) is not None:
            _dirty = True


def clear_registry() -> None:
    global _dirty
    with _lock:
        _registry.clear()
        _dirty = True


def registered_count() -> int:
    with _lock:
        return len(_registry)


def _compile() -> "re.Pattern[str] | None":
    global _compiled, _dirty, _kind_of
    with _lock:
        if not _dirty:
            return _compiled
        kinds: dict[str, str] = {}
        for kind, vs in _registry.values():
            for x in vs:
                kinds.setdefault(x, kind)
        parts = []
        for x in sorted(kinds, key=len, reverse=True):
            e = re.escape(x)
            parts.append(f"(?<![A-Za-z0-9]){e}(?![A-Za-z0-9])" if len(x) < 6 else e)
        _kind_of = kinds
        _compiled = re.compile("|".join(parts)) if parts else None
        _dirty = False
        return _compiled


# ---------------------------------------------------------------- pattern layer

def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = ord(ch) - 48
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


_CARD_RUN = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_CARD_FIRST = set("234568")  # epoch-millisecond timestamps start with 1, so they are not mistaken for cards
_UPI = re.compile(r"(?<![\w.+-])[\w.-]{2,64}@[A-Za-z][A-Za-z0-9]{1,30}(?![A-Za-z0-9-])(?!\.[A-Za-z0-9])")
_CVV = re.compile(r"(?i)(\b(?:cvv2?|cvc2?|csc|cid|card security code|security code)\b[\"']?\s*[:=\-]?\s*[\"']?)(\d{3,4})(?!\d)")
_OTP_FWD = re.compile(r"(?i)(\b(?:otp|one[- ]?time (?:code|password|pin)|verification code|passcode|2fa code|auth(?:entication)? code)\b[^\d\n]{0,24})(\d{4,8})(?!\d)")
_OTP_REV = re.compile(r"(?i)(?<![\d.])(\d{4,8})(?!\d)(?=[^\n]{0,24}\b(?:is your (?:otp|code|verification code)|otp|one[- ]?time)\b)")
_BEARER = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{16,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")
_ENVSECRET = re.compile(r"(?i)(\b(?:BW_SESSION|BW_PASSWORD|BW_CLIENTSECRET|BITWARDENCLI_[A-Z_]*|OP_SERVICE_ACCOUNT_TOKEN|OP_SESSION_\w+)\b[\"']?\s*[=:]\s*[\"']?)[^\s\"',;}]+")
_BW_SESSION_VALUE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{86}==(?![A-Za-z0-9+/=])")
_KEYVAL = re.compile(r"(?i)(\b(?:password|passwd|passphrase|master[_ -]?password|secret|api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|pay[_-]?token|nonce)\b[\"']?\s*[=:]\s*[\"']?)[^\s\"',;}&]+")
_APIKEY = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|xox[abp]-[A-Za-z0-9-]{20,})\b")

SENSITIVE_KEYS = re.compile(r"(?i)^(password|passwd|pwd|passphrase|master_?password|cvv2?|cvc2?|csc|otp|pin|secret|token|"
                            r"pay_?token|api_?key|apikey|authorization|card_?number|cc_?number|cc-number|cc-csc|upi_?id|"
                            r"bw_session|session_key|dek|wrapping_?key|nonce)$")
CONTEXT_KEYS = frozenset({"value", "payload"})  # masked only when a sibling key says the value is a secret


def _scrub_cards(s: str) -> str:
    def f(m: "re.Match[str]") -> str:
        digits = re.sub(r"[ -]", "", m.group(0))
        if 13 <= len(digits) <= 19 and digits[0] in _CARD_FIRST and _luhn(digits):
            return MARK + ":card]"
        return m.group(0)
    return _CARD_RUN.sub(f, s)


def _scrub_patterns(s: str) -> str:
    s = _scrub_cards(s)
    s = _CVV.sub(lambda m: m.group(1) + MARK + ":cvv]", s)
    s = _OTP_FWD.sub(lambda m: m.group(1) + MARK + ":otp]", s)
    s = _OTP_REV.sub(MARK + ":otp]", s)
    s = _BEARER.sub(lambda m: m.group(1) + MARK + ":token]", s)
    s = _JWT.sub(MARK + ":token]", s)
    s = _ENVSECRET.sub(lambda m: m.group(1) + MARK + ":token]", s)
    s = _BW_SESSION_VALUE.sub(MARK + ":token]", s)
    s = _KEYVAL.sub(lambda m: m.group(1) + MARK + ":secret]", s)
    s = _APIKEY.sub(MARK + ":token]", s)
    s = _UPI.sub(MARK + ":upi]", s)
    return s


def scrub_line(line: str) -> str:
    """Redact one string. Never raises on str input; raises RedactionError only for programming errors."""
    if not isinstance(line, str):
        raise RedactionError("scrub_line needs str")
    try:
        rx = _compile()
        if rx is not None:
            line = rx.sub(lambda m: f"{MARK}:{_kind_of.get(m.group(0), 'secret')}]", line)
        return _scrub_patterns(line)
    except re.error as e:  # pragma: no cover
        raise RedactionError(str(e)) from None


# ---------------------------------------------------------------- deep scrub

_MAX_DEPTH = 40


def scrub(obj: Any, _depth: int = 0, _seen: "set[int] | None" = None) -> Any:
    """Deep copy of obj with every string redacted. Handles str, bytes, dict (keys and values), list, tuple, set,
    dataclasses, exceptions (returned as 'Type: message' text) and SecretBuf-like objects (replaced by a marker)."""
    if _depth > _MAX_DEPTH:
        return MARK + ":depth]"
    if obj is None or isinstance(obj, (bool, float)):
        return obj
    if isinstance(obj, int):
        s = str(obj)
        out = scrub_line(s)
        return obj if out == s else MARK + "]"
    if isinstance(obj, str):
        return scrub_line(obj)
    if getattr(obj, "__nimbus_secret__", False):
        return MARK + ":secret]"
    if isinstance(obj, (bytes, bytearray, memoryview)):
        raw = bytes(obj)
        out = scrub_line(raw.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape")
        return out if isinstance(obj, bytes) else bytearray(out)
    if isinstance(obj, BaseException):
        return scrub_line(f"{type(obj).__name__}: {obj}")
    seen = _seen if _seen is not None else set()
    if id(obj) in seen:
        return MARK + ":cycle]"
    seen = seen | {id(obj)}
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return scrub({f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}, _depth + 1, seen)
    if isinstance(obj, dict):
        out: dict = {}
        for k, v in obj.items():
            key = scrub(k, _depth + 1, seen) if isinstance(k, (str, bytes)) else k
            lk = k.lower() if isinstance(k, str) else ""
            empty = v is None or v is False or v == "" or v == 0
            if not empty and isinstance(k, str) and (SENSITIVE_KEYS.match(k) or (lk in CONTEXT_KEYS and _is_sensitive_context(obj))):
                out[key] = MARK + ":secret]"
            else:
                out[key] = scrub(v, _depth + 1, seen)
        return out
    if isinstance(obj, (list, tuple, set, frozenset)):
        items = [scrub(v, _depth + 1, seen) for v in obj]
        return items if isinstance(obj, list) else (tuple(items) if isinstance(obj, tuple) else set(map(_hashable, items)))
    return scrub_line(str(obj))


def _hashable(x: Any) -> Any:
    try:
        hash(x)
        return x
    except TypeError:
        return repr(x)


def _is_sensitive_context(d: dict) -> bool:
    for k in ("role", "field", "kind", "autocomplete", "name", "type"):
        v = d.get(k)
        if isinstance(v, str) and re.search(r"(?i)pass|cc-|card|cvv|csc|otp|one-time|upi|secret|totp", v):
            return True
    return False


# ---------------------------------------------------------------- hooks for logging and crash reports

class _Factory:
    def __init__(self, prev: Any) -> None:
        self.prev = prev

    def __call__(self, *a: Any, **kw: Any) -> logging.LogRecord:
        rec = self.prev(*a, **kw)
        try:
            msg = rec.getMessage()
            rec.msg, rec.args = scrub_line(msg), None
            if rec.exc_info:
                import traceback
                rec.exc_text = scrub_line("".join(traceback.format_exception(*rec.exc_info)).rstrip())
        except Exception:  # noqa: BLE001  fail safe: drop the content, never pass it raw
            rec.msg, rec.args, rec.exc_text = MARK + ": log record dropped]", None, None
        return rec


_installed = False


def install_logging_hook() -> None:
    """Every logging record is redacted when it is created (message, args and traceback)."""
    global _installed
    if _installed:
        return
    logging.setLogRecordFactory(_Factory(logging.getLogRecordFactory()))
    _installed = True


def install_crash_hooks() -> None:
    """Uncaught exceptions (main thread and threads) print a redacted traceback."""
    import threading as _t
    import traceback

    def hook(et: Any, ev: Any, tb: Any) -> None:
        try:
            text = scrub_line("".join(traceback.format_exception(et, ev, tb)))
        except Exception:  # noqa: BLE001
            text = MARK + ": crash report dropped]\n"
        sys.stderr.write(text)

    def thook(args: Any) -> None:
        hook(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = hook
    _t.excepthook = thook
