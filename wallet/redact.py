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
import html
import json
import logging
import re
import sys
import threading
import unicodedata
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
    v.add(text.lower())
    v.add(text.upper())
    v.add(html.escape(text))                                  # &amp; &lt; &quot; &#x27;
    v.add(html.escape(text, quote=False))
    v.add(html.escape(text).replace("&#x27;", "&#39;"))
    v.add(urllib.parse.quote(urllib.parse.quote(text, safe=""), safe=""))    # double URL-encoded (redirect chains)
    v.add(repr(text)[1:-1])                                   # repr() of the str, in a traceback or an f"{x!r}"
    v.add(repr(raw)[2:-1])                                    # repr() of the bytes
    v.add(text.encode("unicode_escape").decode("ascii"))
    v.add(json.dumps(json.dumps(text, ensure_ascii=True)[1:-1])[1:-1])      # JSON inside a JSON string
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


_CARD_RUN = re.compile(r"(?<!\d)(?:\d[ \-._]?){12,18}\d(?!\d)")
_CARD_CTX = re.compile(r"(?i)(\b(?:(?:credit|debit)\s+)?card\s*(?:number|no\.?|num)\b|\bcc\s*(?:number|num|no)\b|\bcc-number\b)[\"']?\s*(?:is|was|[:=#-])?\s*[\"']?(?:\d[ \-._]?){11,18}\d(?!\d)")
_AADHAAR_RUN = re.compile(r"(?<!\d)[2-9]\d{3}([ -]?)\d{4}\1\d{4}(?!\d)")
_AADHAAR_CTX = re.compile(r"(?i)(\b(?:aadhaar|aadhar|uidai|uid)\b[^\d\n]{0,24})(?:\d[ -]?){11}\d(?!\d)")
_PAN = re.compile(r"\b[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]\b")
_PWIS = re.compile(r"(?i)(\b(?:password|passcode|passphrase|upi\s*pin|secret)\s+(?:is|was)\s+[\"']?)(?=[^\s\"',;]*[^A-Za-z\s\"',;.])[^\s\"',;]{4,}")   # "password is incorrect" stays readable
_AUTH_SCHEME = re.compile(r"(?i)(\bauthorization[\"']?\s*[:=]\s*[\"']?(?:basic|digest|negotiate|token|apikey)\s+)[^\s\"',;]+")
_COOKIE = re.compile(r"(?i)(\b(?:set-)?cookie[\"']?\s*[:=]\s*[\"']?)[^\r\n\"]+")
_CARD_FIRST = set("234568")  # epoch-millisecond timestamps start with 1, so they are not mistaken for cards
_UPI = re.compile(r"(?<![\w.+-])[\w.-]{2,64}@[A-Za-z][A-Za-z0-9]{1,30}(?![A-Za-z0-9-])(?!\.[A-Za-z0-9])")
_CVV = re.compile(r"(?i)(\b(?:cvv2?|cvc2?|csc|cid|card security code|security code)\b[\"']?\s*(?:[:=\-]|is|was)?\s*[\"']?)(\d{3,4})(?!\d)")
_OTP_FWD = re.compile(r"(?i)(\b(?:otp|one[- ]?time (?:code|password|pin)|verification code|passcode|2fa code|auth(?:entication)? code)\b[^\d\n]{0,24})(\d{4,8})(?!\d)")
_OTP_REV = re.compile(r"(?i)(?<![\d.])(\d{4,8})(?!\d)(?=[^\n]{0,24}\b(?:is your (?:otp|code|verification code)|otp|one[- ]?time)\b)")
_BEARER = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/=-]{16,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}")
_ENVSECRET = re.compile(r"(?i)(\b(?:BW_SESSION|BW_PASSWORD|BW_CLIENTSECRET|BITWARDENCLI_[A-Z_]*|OP_SERVICE_ACCOUNT_TOKEN|OP_SESSION_\w+)\b[\"']?\s*[=:]\s*[\"']?)[^\s\"',;}]+")
_BW_SESSION_VALUE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{86}==(?![A-Za-z0-9+/=])")
_KEYVAL = re.compile(r"(?i)(\b(?:password|passwd|pwd|pass|passphrase|master[_ -]?password|secret|api[_-]?key|access[_-]?token|auth[_-]?token|refresh[_-]?token|pay[_-]?token|id[_-]?token|session[_-]?(?:id|token|key)|sessionid|csrf[_-]?token|xsrf[_-]?token|token|nonce)\b[\"']?\s*[=:]\s*[\"']?)[^\s\"',;}&]+")
_APIKEY = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|xox[abp]-[A-Za-z0-9-]{20,})\b")

SENSITIVE_KEYS = re.compile(r"(?i)^(password|passwd|pwd|passphrase|master_?password|cvv2?|cvc2?|csc|otp|pin|secret|token|"
                            r"pay_?token|api_?key|apikey|authorization|card_?number|cc_?number|cc-number|cc-csc|upi_?id|"
                            r"bw_session|session_key|dek|wrapping_?key|nonce)$")
CONTEXT_KEYS = frozenset({"value", "payload"})  # masked only when a sibling key says the value is a secret


_D = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 2, 3, 4, 0, 6, 7, 8, 9, 5), (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
      (3, 4, 0, 1, 2, 8, 9, 5, 6, 7), (4, 0, 1, 2, 3, 9, 5, 6, 7, 8), (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
      (6, 5, 9, 8, 7, 1, 0, 4, 3, 2), (7, 6, 5, 9, 8, 2, 1, 0, 4, 3), (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
      (9, 8, 7, 6, 5, 4, 3, 2, 1, 0))
_P = ((0, 1, 2, 3, 4, 5, 6, 7, 8, 9), (1, 5, 7, 6, 2, 8, 3, 0, 9, 4), (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
      (8, 9, 1, 6, 0, 4, 3, 5, 2, 7), (9, 4, 5, 3, 1, 2, 6, 8, 7, 0), (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
      (2, 7, 9, 3, 8, 0, 6, 4, 1, 5), (7, 0, 4, 6, 9, 1, 3, 2, 5, 8))


def _verhoeff(digits: str) -> bool:
    """The check digit Aadhaar numbers carry (12 digits, first 2-9)."""
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][ord(ch) - 48]]
    return c == 0


def _scrub_cards(s: str) -> str:
    def f(m: "re.Match[str]") -> str:
        digits = re.sub(r"[ \-._]", "", m.group(0))
        if 13 <= len(digits) <= 19 and digits[0] in _CARD_FIRST and _luhn(digits):
            return MARK + ":card]"
        return m.group(0)
    s = _CARD_RUN.sub(f, s)
    s = _CARD_CTX.sub(lambda m: m.group(1) + MARK + ":card]", s)   # after a "card number" label no Luhn check is needed

    def aad(m: "re.Match[str]") -> str:
        d = re.sub(r"[ -]", "", m.group(0))
        return MARK + ":id]" if _verhoeff(d) else m.group(0)
    s = _AADHAAR_RUN.sub(aad, s)
    s = _AADHAAR_CTX.sub(lambda m: m.group(1) + MARK + ":id]", s)
    return _PAN.sub(MARK + ":id]", s)


def _scrub_patterns(s: str) -> str:
    s = _scrub_cards(s)
    s = _CVV.sub(lambda m: m.group(1) + MARK + ":cvv]", s)
    s = _OTP_FWD.sub(lambda m: m.group(1) + MARK + ":otp]", s)
    s = _OTP_REV.sub(MARK + ":otp]", s)
    s = _BEARER.sub(lambda m: m.group(1) + MARK + ":token]", s)
    s = _JWT.sub(MARK + ":token]", s)
    s = _ENVSECRET.sub(lambda m: m.group(1) + MARK + ":token]", s)
    s = _BW_SESSION_VALUE.sub(MARK + ":token]", s)
    s = _AUTH_SCHEME.sub(lambda m: m.group(1) + MARK + ":token]", s)
    s = _COOKIE.sub(lambda m: m.group(1) + MARK + ":token]", s)
    s = _PWIS.sub(lambda m: m.group(1) + MARK + ":secret]", s)
    s = _KEYVAL.sub(lambda m: m.group(1) + MARK + ":secret]", s)
    s = _APIKEY.sub(MARK + ":token]", s)
    s = _UPI.sub(MARK + ":upi]", s)
    return s


def _scrub_once(line: str) -> str:
    rx = _compile()
    if rx is not None:
        line = rx.sub(lambda m: f"{MARK}:{_kind_of.get(m.group(0), 'secret')}]", line)
    return _scrub_patterns(line)


def _squash(line: str) -> str:
    """The text as a reader would see it once the tricks are undone: compatibility forms (full-width digits),
    zero-width and other format characters, %XX escapes and HTML entities."""
    n = unicodedata.normalize("NFKC", line)
    n = "".join(c for c in n if unicodedata.category(c) != "Cf")
    if "%" in n:
        n = urllib.parse.unquote(n)
    if "&" in n and ";" in n:
        n = html.unescape(n)
    return n


def scrub_line(line: str) -> str:
    """Redact one string. Never raises on str input; raises RedactionError only for programming errors.
    The string is also checked in its squashed form (see _squash); when that finds a secret the plain one missed,
    the squashed and redacted text is returned (it can differ from the input in escapes, never in meaning)."""
    if not isinstance(line, str):
        raise RedactionError("scrub_line needs str")
    try:
        out = _scrub_once(line)
        if not line.isascii() or "%" in line or "&" in line:
            sq = _squash(line)
            if sq != line:
                out2 = _scrub_once(sq)
                if out2.count(MARK) > out.count(MARK):
                    return out2
        return out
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
            key = _hashable(scrub(k, _depth + 1, seen)) if isinstance(k, (str, bytes, tuple, frozenset)) else k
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

_STD_ATTRS = frozenset(logging.LogRecord("n", 0, "p", 0, "m", None, None).__dict__) | {"message", "asctime", "taskName"}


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
            if rec.stack_info:
                rec.stack_info = scrub_line(rec.stack_info)
            for k in [k for k in rec.__dict__ if k not in _STD_ATTRS]:   # logger.info("x", extra={"password": ...})
                rec.__dict__[k] = scrub({k: rec.__dict__[k]})[k]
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
    orig = logging.Logger.makeRecord

    def make_record(self: Any, *a: Any, **kw: Any) -> logging.LogRecord:
        rec = orig(self, *a, **kw)      # Logger.makeRecord copies `extra` onto the record AFTER the factory ran
        try:
            for k in [k for k in rec.__dict__ if k not in _STD_ATTRS]:
                rec.__dict__[k] = scrub({k: rec.__dict__[k]})[k]
        except Exception:  # noqa: BLE001
            for k in [k for k in rec.__dict__ if k not in _STD_ATTRS]:
                rec.__dict__[k] = MARK + ": dropped]"
        return rec
    logging.Logger.makeRecord = make_record  # type: ignore[assignment]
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

    def uhook(u: Any) -> None:
        try:
            text = scrub_line(f"Exception ignored in: {u.object!r}\n" + "".join(
                traceback.format_exception(u.exc_type, u.exc_value, u.exc_traceback)) + (u.err_msg or ""))
        except Exception:  # noqa: BLE001
            text = MARK + ": crash report dropped]\n"
        sys.stderr.write(text)

    sys.excepthook = hook
    _t.excepthook = thook
    sys.unraisablehook = uhook


class _ScrubStream:
    """Wraps stderr: warnings, faulthandler-free tracebacks and stray print(..., file=sys.stderr) are redacted per
    line before they leave the process. Anything it cannot redact is dropped, not passed."""

    def __init__(self, inner: Any) -> None:
        self._inner, self._buf = inner, ""
        self._mu = threading.Lock()

    def write(self, s: Any) -> int:
        if not isinstance(s, str):
            s = bytes(s).decode("utf-8", "replace")
        n = len(s)
        with self._mu:
            self._buf += s
            *lines, self._buf = self._buf.split("\n")
            if len(self._buf) > 20000:           # a line with no end: flush it rather than grow forever
                lines.append(self._buf)
                self._buf = ""
        for ln in lines:
            self._emit(ln + "\n")
        return n

    def _emit(self, text: str) -> None:
        try:
            out = scrub_line(text)
        except Exception:  # noqa: BLE001
            out = MARK + ": line dropped]\n"
        self._inner.write(out)

    def flush(self) -> None:
        with self._mu:
            rest, self._buf = self._buf, ""
        if rest:
            self._emit(rest)
        self._inner.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def install_stream_hook() -> None:
    """Redact everything written to sys.stderr. (stdout is the event channel: emit() sanitises before it writes.)"""
    if not isinstance(sys.stderr, _ScrubStream):
        sys.stderr = _ScrubStream(sys.stderr)


def harden_process() -> bool:
    """No core dump (and on Linux no same-user ptrace or /proc/PID/mem read) of a process that held a secret.
    Returns True when every step that exists on this platform worked. Set NIMBUS_DEBUG=1 to skip it."""
    import os
    if os.environ.get("NIMBUS_DEBUG"):
        return False
    ok = True
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except ImportError:
        pass                  # Windows: no rlimits; crash dumps are off unless WER LocalDumps is configured
    except (ValueError, OSError):
        ok = False
    if sys.platform.startswith("linux"):
        try:
            import ctypes
            ok = ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0) == 0 and ok   # PR_SET_DUMPABLE = 0
        except Exception:  # noqa: BLE001
            ok = False
    return ok


_URLISH = re.compile(r"(?i)^(?:[a-z][a-z0-9+.-]*://|www\.|[\w.+-]+@[\w-]+\.[\w.-]+$|[~./\\]|[A-Za-z]:\\)")


def looks_like_password(text: str) -> bool:
    """A lone string a password manager would copy: one token, 8-128 chars, at least three of lower, upper, digit
    and symbol, not a URL, e-mail address or path. Used for the clipboard and the selection, where the user may
    have copied a password from a manager Nimbus knows nothing about."""
    t = text.strip()
    if not 8 <= len(t) <= 128 or re.search(r"\s", t) or _URLISH.match(t):
        return False
    classes = sum(bool(re.search(p, t)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    return classes >= 3 or (classes == 2 and len(t) >= 20 and not re.fullmatch(r"[A-Za-z]+", t))


WITHHELD = "(the copied text is one short string that looks like a password or key, so Nimbus did not read it)"


def guard_clipboard(text: str) -> str:
    """What may be shown to a model from the clipboard or selection."""
    return WITHHELD if looks_like_password(text) else text
