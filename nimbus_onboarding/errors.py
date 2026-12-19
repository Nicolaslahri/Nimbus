"""Map any failure to one stable error code, and strip secrets from whatever detail travels with it.

    from nimbus_onboarding.errors import classify, describe, sanitize

    code = classify(exc_or_text, ctx)        # always one of CODES, never raises
    ev = describe(exc_or_text, ctx)          # {"code": ..., "detail": <sanitised, short>}

`ctx` is an optional dict of hints from the caller. Recognised keys:
    code     an explicit code to trust (ignored when it is not in CODES)
    source   where the failure came from: brain, key, signin, claude, local, mic, voice, download, hotkey, hypr,
             input, screen, bridge, pair, premiere, tts, daemon
    status   an HTTP status (int or str) when the caller already has one
    errno    an OS errno when the caller already has one
    url      the address being called (used to tell a local server from the internet)
    secrets  extra strings to blank out of the detail (a key the caller just handled)

The QML side keeps the user-facing words in OnboardingWizard/Copy.qml, keyed by the same codes.
tests/test_onboarding_errors.py keeps the two lists in step.
"""
from __future__ import annotations

import errno as _errno
import re
import socket

CODES = (
    "no_claude", "signin_failed", "signin_timeout",
    "key_invalid", "key_forbidden", "no_network", "rate_limited", "server_unreachable", "model_missing",
    "mic_denied", "mic_none", "mic_busy",
    "voice_engine_failed", "model_download_failed", "no_gpu_cpu_fallback",
    "hotkey_conflict", "hotkey_register_failed",
    "uinput_missing", "ydotool_missing", "screen_denied",
    "bridge_port_busy", "pair_expired", "ext_not_connected",
    "premiere_missing", "premiere_install_failed",
    "tts_unavailable", "daemon_down", "unknown",
)

MAX_DETAIL = 300
MASK = "***"

# ---------------------------------------------------------------------------------------------------------------
# Secret stripping. Order matters: structured forms first, then bare tokens.
# ---------------------------------------------------------------------------------------------------------------
_SECRET_PATTERNS = [
    # Header or JSON style: "x-api-key": "abc", Authorization: Bearer abc, api_key=abc, token: abc, password=abc
    (re.compile(r"""(?ix)
        (?P<k>["']?\b(?:x-api-key|api[_\-\s]?key|apikey|authorization|auth[_\-]?token|access[_\-]?token|refresh[_\-]?token
            |id[_\-]?token|token|secret|client[_\-]?secret|password|passwd|pwd|pairing[_\-]?code|pair[_\-]?code)\b["']?
         \s*[:=]\s*["']?)
        (?:bearer\s+|basic\s+)?
        (?P<v>[^\s"',;&}\]]+)
        """), lambda m: m.group("k") + MASK),
    # "Bearer abc" on its own
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{8,}"), lambda m: m.group(1) + " " + MASK),
    # URL credentials: scheme://user:pass@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@"), lambda m: m.group(1) + MASK + "@"),
    # URL query secrets: ?key=abc&token=abc
    (re.compile(r"(?i)([?&](?:key|api_key|apikey|token|access_token|secret|password|code)=)[^&\s#]+"),
     lambda m: m.group(1) + MASK),
    # Known provider key shapes
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), lambda m: MASK),
    (re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{8,}"), lambda m: MASK),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"), lambda m: MASK),
    (re.compile(r"\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{16,}"), lambda m: MASK),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{8,}"), lambda m: MASK),
    (re.compile(r"\bhf_[A-Za-z0-9]{16,}"), lambda m: MASK),
    (re.compile(r"\bgsk_[A-Za-z0-9]{16,}"), lambda m: MASK),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"), lambda m: MASK),  # JWT
    # Pairing codes: three groups of four, e.g. 7KQ2-M4XP-93DA
    (re.compile(r"\b(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9]{4}-[A-Za-z0-9]{4}-[A-Za-z0-9]{4}\b"), lambda m: MASK),
    # Any other long opaque token (needs a digit and a letter, so ordinary words and paths survive)
    (re.compile(r"(?<![A-Za-z0-9/_.\-])(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9/_.\-])"),
     lambda m: MASK),
]
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize(text, secrets=(), limit: int = MAX_DETAIL) -> str:
    """Return `text` as one short line with keys, tokens and pairing codes blanked. Never raises."""
    try:
        s = text if isinstance(text, str) else str(text)
        for sec in secrets or ():
            if isinstance(sec, str) and len(sec) >= 4:
                s = s.replace(sec, MASK)
        for pat, rep in _SECRET_PATTERNS:
            s = pat.sub(rep, s)
        s = _CONTROL.sub(" ", s)
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) > limit:
            s = s[: limit - 1].rstrip() + "…"
        return s
    except Exception:
        return ""


# ---------------------------------------------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------------------------------------------
_HTTP = re.compile(r"(?i)(?:\bhttp(?:\s+error)?|\bstatus(?:\s+code)?|\bcode|\berror)\D{0,3}(\d{3})\b|\b(4\d\d|5\d\d)\s+(?:client|server)\s+error|\b(401|403|404|429|502|503|504|529)\b")

_LOCAL_HOST = re.compile(r"(?i)(?:localhost|127\.\d+\.\d+\.\d+|0\.0\.0\.0|\[::1\]|192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+|\.local\b|\.home\b)")


def _text_of(x) -> str:
    try:
        if isinstance(x, BaseException):
            parts = [type(x).__name__, str(x)]
            cause = getattr(x, "__cause__", None) or getattr(x, "__context__", None)
            if isinstance(cause, BaseException) and cause is not x:
                parts += [type(cause).__name__, str(cause)]
            for attr in ("body", "message", "reason", "stderr", "output"):
                v = getattr(x, attr, None)
                if isinstance(v, (str, bytes)):
                    parts.append(v.decode("utf-8", "replace") if isinstance(v, bytes) else v)
            return " ".join(parts)
        if isinstance(x, bytes):
            return x.decode("utf-8", "replace")
        if isinstance(x, dict):
            return " ".join(_text_of(v) for v in x.values() if isinstance(v, (str, bytes, dict, BaseException)))
        if isinstance(x, (list, tuple)):
            return " ".join(_text_of(v) for v in x)
        return "" if x is None else str(x)
    except Exception:
        return ""


def _status_of(x, ctx: dict, text: str):
    for v in (ctx.get("status"),):
        try:
            if v is not None and 100 <= int(v) <= 599:
                return int(v)
        except (TypeError, ValueError):
            pass
    if isinstance(x, BaseException):
        for attr in ("status", "status_code", "http_status", "code"):
            v = getattr(x, attr, None)
            if isinstance(v, int) and 100 <= v <= 599:
                return v
        resp = getattr(x, "response", None)
        v = getattr(resp, "status_code", None) or getattr(resp, "status", None)
        if isinstance(v, int) and 100 <= v <= 599:
            return v
    m = _HTTP.search(text)
    if m:
        for g in m.groups():
            if g and 100 <= int(g) <= 599:
                return int(g)
    return None


def _errno_of(x, ctx: dict):
    v = ctx.get("errno")
    if isinstance(v, int):
        return v
    if isinstance(x, OSError) and isinstance(x.errno, int):
        return x.errno
    return None


# (code, regex) in priority order; the first hit wins. All run on lower-cased text.
_RULES = [
    ("no_claude", r"claude(?: code| cli)?[^.\n]{0,40}(?:not found|not installed|command not found|is not recognized|no such file)"
                  r"|(?:cannot|can't|could not|unable to) (?:find|locate) (?:the )?claude|no claude (?:cli|code)"),
    ("signin_timeout", r"(?:sign[- ]?in|log[- ]?in|oauth|auth\w*)[^.\n]{0,30}timed? ?out|timed? ?out[^.\n]{0,30}(?:sign[- ]?in|log[- ]?in)|waiting for (?:sign|log)[- ]?in"),
    ("signin_failed", r"not (?:logged|signed) in|please run /?login|run `?claude login|invalid_grant|oauth[^.\n]{0,30}(?:fail|denied|error)"
                      r"|(?:sign[- ]?in|log[- ]?in|login)[^.\n]{0,20}(?:failed|error|denied|cancel|expired)|session expired|credentials? (?:expired|missing)"),
    ("model_missing", r"model[^.\n]{0,40}(?:not found|does not exist|not installed|not pulled|is not available|unavailable)"
                      r"|(?:no such|unknown|invalid) model|model_not_found|try pulling it|pull the model"),
    ("rate_limited", r"rate[ _-]?limit|too many requests|\b429\b|insufficient_quota|quota (?:exceeded|exhausted)|usage limit|credit balance|overloaded"),
    ("key_forbidden", r"\b403\b|forbidden|permission_error|does not have access|not allowed to use|access denied for (?:this )?(?:key|model|organi[sz]ation)"
                      r"|organi[sz]ation[^.\n]{0,30}(?:disabled|restricted)"),
    ("key_invalid", r"\b401\b|unauthori[sz]ed|invalid[ _-]?(?:x-)?api[ _-]?key|incorrect api key|authentication_error|invalid (?:key|token|credentials)|bad api key|api key (?:is )?(?:not valid|invalid|missing|required)"),
    ("bridge_port_busy", r"address already in use|eaddrinuse|only one usage of each socket address|port \d+ (?:is )?(?:already )?(?:in use|busy|taken)|bridge[^.\n]{0,30}(?:port|bind)[^.\n]{0,20}(?:busy|in use|failed)"),
    ("pair_expired", r"pair\w*[^.\n]{0,30}(?:expired|invalid|not valid|unknown|wrong)|(?:code|token)[^.\n]{0,20}(?:expired|has expired)|expired (?:pairing )?code"),
    ("ext_not_connected", r"extension[^.\n]{0,30}(?:not connected|isn't connected|is not connected|not paired|disconnected)|no (?:browser|extension)[^.\n]{0,20}(?:connected|paired|attached)|bridge[^.\n]{0,20}no client"),
    ("premiere_install_failed", r"fail(?:ed|ure)? to install[^.\n]{0,30}(?:premiere|panel|cep)|(?:premiere|cep|zxp|panel)[^.\n]{0,50}install[^.\n]{0,30}(?:fail|error|denied)|install[^.\n]{0,20}(?:premiere )?(?:panel|extension)[^.\n]{0,20}(?:fail|error)|playerdebugmode|extension manager"),
    ("premiere_missing", r"premiere[^.\n]{0,30}(?:not found|not installed|isn't installed|missing|no installation)|no premiere"),
    ("uinput_missing", r"/dev/uinput|\buinput\b"),
    ("ydotool_missing", r"ydotool"),
    ("screen_denied", r"screencast|screen[ _-]?(?:capture|record|share|shot)[^.\n]{0,40}(?:denied|cancel|refus|not allowed|permission)|xdg-desktop-portal|org\.freedesktop\.portal|portal[^.\n]{0,30}(?:denied|cancel|not available|unavailable)|screen recording permission"),
    ("hotkey_conflict", r"hot ?key[^.\n]{0,40}(?:already|conflict|in use|taken)|already registered|error(?: code)? 1409|shortcut[^.\n]{0,40}(?:already|conflict|in use|taken)|conflicts? with"),
    ("hotkey_register_failed", r"registerhotkey|register[^.\n]{0,20}hot ?key|failed to (?:register|bind)|could not (?:register|bind)|hyprctl[^.\n]{0,40}(?:fail|error|bind)|global ?shortcuts?[^.\n]{0,30}(?:fail|error|denied)|bind[^.\n]{0,10}(?:rejected|failed)"),
    ("mic_none", r"no (?:microphone|mic|audio input|input device|default input|default source|capture device|recording device)"
                 r"|(?:microphone|input device)[^.\n]{0,20}(?:not found|missing|unplugged|disconnected)|error querying device -1|no default (?:input|source)|invalid number of channels|no sources? (?:found|available)"),
    ("mic_busy", r"device or resource busy|ebusy|device (?:is )?(?:busy|in use|unavailable)|exclusive mode|already in use by another|paerrorcode[^.\n]{0,5}-9985|-9985"),
    ("mic_denied", r"(?:microphone|mic|audio capture|recording)[^.\n]{0,40}(?:denied|not allowed|blocked|permission|disabled|privacy)|notallowederror|consent ?store|access is denied[^.\n]{0,30}(?:audio|mic)|privacy[^.\n]{0,30}microphone"),
    ("model_download_failed", r"(?:download|fetch|pull)[^.\n]{0,50}(?:fail|error|incomplete|interrupt|timed? ?out|corrupt|checksum|hash|no space|disk)|(?:checksum|hash) mismatch|no space left|huggingface|hf_hub|incomplete download|could not (?:download|fetch)"),
    ("no_gpu_cpu_fallback", r"fall(?:ing|s)? back to cpu|using cpu|running on cpu|cuda[^.\n]{0,30}(?:not available|unavailable|not found|not detected|no device)|no cuda|no gpu|cpu fallback|no (?:nvidia )?gpu (?:found|detected)"),
    ("voice_engine_failed", r"voice (?:engine|process)|whisper|ctranslate2|faster[_-]?whisper|cublas|cudnn|cuda (?:error|failed|out of memory)|out of memory|speech (?:model|engine)|stt (?:engine|process)|sounddevice|portaudio|voice[^.\n]{0,20}(?:crash|exit|died|failed)"),
    ("tts_unavailable", r"\btts\b|text[- ]to[- ]speech|piper|espeak|speech-dispatcher|spd-say|\bsapi\b|no (?:tts )?voices?|voice[^.\n]{0,20}not installed|talkback[^.\n]{0,30}(?:unavailable|missing|fail)"),
    ("daemon_down", r"daemon[^.\n]{0,30}(?:not running|down|stopped|exited|crashed|died|unreachable|not responding|disconnected)|nimbusd[^.\n]{0,30}(?:not running|exited|crashed|died|not responding)|(?:lost|no) (?:connection|link) to (?:the )?(?:daemon|nimbusd)|ipc[^.\n]{0,20}(?:closed|broken|refused)|broken pipe"),
    ("server_unreachable", r"connection refused|econnrefused|connect(?:ion)? (?:failed|error)[^.\n]{0,40}(?:localhost|127\.|server)|server[^.\n]{0,30}(?:unreachable|not responding|not reachable|down)|bad gateway|service unavailable|gateway time-?out|remote end closed|connection reset"),
    ("no_network", r"name or service not known|getaddrinfo|nodename nor servname|temporary failure in name resolution|network (?:is )?unreachable|no route to host|no internet|offline|dns (?:fail|error|lookup)|failed to resolve|could not resolve|errno 11001|errno -2\b|ssl[^.\n]{0,30}(?:error|fail)|certificate verify|timed? ?out|timeout"),
]
_COMPILED = [(c, re.compile(p)) for c, p in _RULES]

_SOURCE_DEFAULT = {  # when only a source is known and the text says nothing useful
    "mic": "mic_denied", "voice": "voice_engine_failed", "download": "model_download_failed", "hotkey": "hotkey_register_failed",
    "hypr": "hotkey_register_failed", "pair": "pair_expired", "bridge": "bridge_port_busy", "premiere": "premiere_install_failed",
    "tts": "tts_unavailable", "daemon": "daemon_down", "signin": "signin_failed", "screen": "screen_denied",
    "claude": "no_claude",
}


def _classify(x, ctx: dict) -> str:
    explicit = ctx.get("code")
    if isinstance(explicit, str) and explicit in CODES:
        return explicit
    source = str(ctx.get("source") or "").lower()
    text = _text_of(x).lower()
    status = _status_of(x, ctx, text)
    en = _errno_of(x, ctx)
    url = str(ctx.get("url") or "")
    local = bool(_LOCAL_HOST.search(url)) or source in ("local", "server")

    # Exception types and errnos that are unambiguous
    if isinstance(x, (socket.gaierror,)):
        return "no_network"
    if isinstance(x, (TimeoutError, socket.timeout)):
        if source in ("signin", "claude"):
            return "signin_timeout"
        return "server_unreachable" if local else "no_network"
    if en in (_errno.EADDRINUSE, 10048):
        return "bridge_port_busy" if source not in ("hotkey", "hypr") else "hotkey_conflict"
    if en == _errno.EBUSY:
        return "mic_busy"
    if en == _errno.ENETUNREACH or en == _errno.EHOSTUNREACH:
        return "no_network"
    if isinstance(x, ConnectionRefusedError) or en == _errno.ECONNREFUSED:
        if source in ("daemon", "ipc"):
            return "daemon_down"
        return "server_unreachable"
    if isinstance(x, (BrokenPipeError, ConnectionResetError)) and source in ("daemon", "ipc"):
        return "daemon_down"

    # HTTP status
    if status is not None:
        if status == 401:
            return "signin_failed" if source in ("signin", "claude") else "key_invalid"
        if status == 403:
            return "key_forbidden"
        if status in (429, 529):
            return "rate_limited"
        if status == 404 and ("model" in text or source in ("brain", "key", "local")):
            return "model_missing"
        if status in (502, 503, 504) or (status >= 500 and local):
            return "server_unreachable"

    # File and permission errors depend on what the caller was doing
    if isinstance(x, FileNotFoundError) or en == _errno.ENOENT:
        if "claude" in text or source in ("claude", "signin"):
            return "no_claude"
        if "ydotool" in text:
            return "ydotool_missing"
        if "uinput" in text:
            return "uinput_missing"
        if "premiere" in text or source == "premiere":
            return "premiere_missing"
        if source in ("tts",):
            return "tts_unavailable"
    if isinstance(x, PermissionError) or en in (_errno.EACCES, _errno.EPERM):
        if "uinput" in text or source == "input":
            return "uinput_missing"
        if source == "mic" or "audio" in text or "microphone" in text:
            return "mic_denied"
        if source == "screen":
            return "screen_denied"
        if source == "premiere":
            return "premiere_install_failed"

    # Source-specific nudges before the generic text rules (same words mean different things in different places)
    if source in ("mic",) and re.search(r"permission|denied|not allowed|blocked|consent", text):
        return "mic_denied"
    if source in ("hotkey", "hypr") and re.search(r"already|conflict|in use|taken|1409", text):
        return "hotkey_conflict"
    if source in ("signin", "claude") and re.search(r"time[ds]? ?out|timeout", text):
        return "signin_timeout"
    if source in ("pair", "bridge") and re.search(r"expired|invalid|wrong|unknown code", text):
        return "pair_expired"
    if source in ("voice", "download") and re.search(r"download|fetch|checksum|no space|disk", text):
        return "model_download_failed"

    for code, rx in _COMPILED:
        if rx.search(text):
            if code == "no_network" and local:
                return "server_unreachable"
            return code

    return _SOURCE_DEFAULT.get(source, "unknown") if text.strip() or source else "unknown"


def classify(exc_or_text, ctx=None) -> str:
    """Return one of CODES for an exception, a message, or a dict. Unknown or garbage input returns "unknown"."""
    try:
        c = ctx if isinstance(ctx, dict) else {}
        code = _classify(exc_or_text, c)
        return code if code in CODES else "unknown"
    except Exception:
        return "unknown"


def describe(exc_or_text, ctx=None) -> dict:
    """The payload shape events carry: {"code", "detail"}. Detail is sanitised and short."""
    c = ctx if isinstance(ctx, dict) else {}
    code = classify(exc_or_text, c)
    try:
        text = _text_of(exc_or_text)
        if isinstance(exc_or_text, BaseException):
            msg = str(exc_or_text) or type(exc_or_text).__name__
            text = msg if msg.startswith(type(exc_or_text).__name__) else f"{type(exc_or_text).__name__}: {msg}"
        secrets = list(c.get("secrets") or [])
    except Exception:
        text, secrets = "", []
    return {"code": code, "detail": sanitize(text, secrets)}
