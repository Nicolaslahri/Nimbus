"""Onboarding part 3: brain choice and keys.

Commands (see plan section 9):
  brain_test {kind: claude|key|local, provider, url?, key?}  -> event brain_result
  local_scan                                                 -> event servers_found {servers[{name, url, kind}]}

brain_test makes a REAL minimal round trip:
  claude  the Claude CLI with a one-line prompt
  key     the provider's cheapest authenticated request (Anthropic: a 1-token message, others: the model list)
  local   GET /models, then a 1-token chat completion against the first model
A key is saved through the existing `save_api_key` path only after the round trip said ok. A local server is
saved through the existing `connect` path the same way.

brain_result {ok, kind, last4?, ms?, model?, code?, detail?}. Failures carry one of: key_invalid, key_forbidden,
no_network, rate_limited, server_unreachable, model_missing, signin_failed, no_claude (or `unknown`).

Secrets: every log line and every emitted event goes through redact(); the key is never put in a URL.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

log = logging.getLogger("nimbus.onboarding.brain")

KEY_TIMEOUT = 15.0       # a pasted key must be answered within 15 s
LOCAL_TIMEOUT = 15.0
CLAUDE_TIMEOUT = 30.0    # the CLI has to start first
SCAN_TIMEOUT = 0.4
CLAUDE_TEST_MODEL = "claude-haiku-5-5"
SCAN_PORTS = [(8080, "llama.cpp", "llamacpp"), (11434, "Ollama", "ollama"), (1234, "LM Studio", "lmstudio"),
              (5001, "KoboldCpp", "other")]
CODES = {"key_invalid", "key_forbidden", "no_network", "rate_limited", "server_unreachable", "model_missing",
         "signin_failed", "no_claude", "unknown"}

SYNC = False             # tests: run the work inline instead of in a thread
HOST = None              # tests: a stand-in for the nimbusd module
_urlopen = urllib.request.urlopen   # tests patch this
_run = subprocess.run               # tests patch this
_LAST: dict = {}                    # last known brain_result (read by CHECKS, no network)
_lock = threading.Lock()
_running: set = set()


# ---------------------------------------------------------------- redaction
_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{4,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{16,}"),
    re.compile(r"\b(?:gsk|xai|pplx|hf|tgp)[_\-][A-Za-z0-9_\-]{10,}"),
    re.compile(r"(?i)\bbearer\s+[^\s\"',;]+"),
    re.compile(r"(?i)([\"']?(?:x-api-key|api[_-]?key|authorization|access[_-]?token|token|secret|key)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]+"),
    re.compile(r"(?i)([?&](?:key|api_key|apikey|token)=)[^&\s]+"),
    re.compile(r"\b(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{40,}\b"),
]
_known: set = set()


def remember_secret(key: str) -> None:
    key = (key or "").strip()
    if len(key) >= 6:
        _known.add(key)


def redact(text, secrets=()) -> str:
    """Strip anything that looks like an API key from a string (and any exact secret we were handed)."""
    s = "" if text is None else str(text)
    for k in {*(secrets or ()), *_known}:
        if k and len(k) >= 6:
            s = s.replace(k, "[hidden]")
    for p in _PATTERNS:
        s = p.sub(lambda m: (m.group(1) + "[hidden]") if p.groups else "[hidden]", s)
    return s


def _scrub(obj, secrets=()):
    if isinstance(obj, str):
        return redact(obj, secrets)
    if isinstance(obj, dict):
        return {k: _scrub(v, secrets) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v, secrets) for v in obj]
    return obj


class _RedactFilter(logging.Filter):
    def filter(self, record):
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:  # noqa: BLE001
            record.msg, record.args = "[log line dropped]", ()
        return True


log.addFilter(_RedactFilter())


def _emit(daemon, ev: str, data, secrets=()) -> None:
    daemon.emit(ev, _scrub(data, secrets))


# ---------------------------------------------------------------- host (nimbusd) access
def _host():
    if HOST is not None:
        return HOST
    for name in ("nimbusd", "__main__"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "PRESETS") and hasattr(m, "save_api_key"):
            return m
    import nimbusd  # noqa: PLC0415
    return nimbusd


def _cfg(daemon) -> dict:
    return getattr(daemon, "cfg", None) or {}


# ---------------------------------------------------------------- classification
def _local_code(status=None, exc=None, text: str = "", kind: str = "key") -> str:
    t = (text or "").lower()
    if status is not None:
        if status == 401:
            return "key_invalid"
        if status == 403:
            return "key_forbidden"
        if status == 429:
            return "rate_limited"
        if status == 404 and "model" in t:
            return "model_missing"
        if status == 404 and kind == "local":
            return "server_unreachable"
        if status >= 500 or status == 404:
            return "server_unreachable"
        return "key_invalid" if kind == "key" else "server_unreachable"
    if exc is not None:
        if isinstance(exc, FileNotFoundError):
            return "no_claude"
        if kind == "local":
            return "server_unreachable"
        return "no_network"
    if re.search(r"invalid api key|not logged in|please run /login|log ?in|sign ?in|authenticat|credential|oauth|unauthori[sz]ed", t):
        return "signin_failed"
    if re.search(r"rate.?limit|\b429\b|overloaded|usage limit", t):
        return "rate_limited"
    if "model" in t and re.search(r"not found|does not exist|unknown|not available|invalid", t):
        return "model_missing"
    if re.search(r"enotfound|econn|network|timed out|timeout|unable to connect|fetch failed|offline|getaddrinfo", t):
        return "no_network"
    return "unknown"


_SOURCE = {"key": "key", "local": "local", "claude": "signin"}


def classify(kind: str, status=None, exc=None, text: str = "", url: str = "", secrets=()) -> str:
    """One failure code. Asks nimbus_onboarding.errors.classify (part 12) first; its answer is used when it is one of
    the codes this part reports, otherwise the local mapping decides."""
    try:
        from nimbus_onboarding.errors import classify as shared  # noqa: PLC0415
        ctx = {"source": _SOURCE.get(kind, kind), "secrets": [str(x) for x in secrets if x] + sorted(_known)}
        if status is not None:
            ctx["status"] = status
        if url:
            ctx["url"] = url
        got = shared(exc if exc is not None else text, ctx)
        if isinstance(got, str) and got in CODES and got != "unknown":
            return got
    except Exception:  # noqa: BLE001
        pass
    return _local_code(status, exc, text, kind)


# ---------------------------------------------------------------- http
class _Failure(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail


def _http(kind: str, url: str, headers: dict | None = None, body: dict | None = None, timeout: float = 15.0):
    """One request. Returns (parsed json or {}, elapsed ms). Raises _Failure with a classified code."""
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": "Nimbus desktop assistant", **(headers or {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST" if data is not None else "GET")
    t0 = time.monotonic()
    try:
        with _urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            msg = e.read().decode("utf-8", "replace")[:300]
        except Exception:  # noqa: BLE001
            msg = ""
        try:
            e.close()
        except Exception:  # noqa: BLE001
            pass
        raise _Failure(classify(kind, status=e.code, text=msg, url=url), f"HTTP {e.code} {msg}") from None
    except Exception as e:  # noqa: BLE001
        raise _Failure(classify(kind, exc=e, text=str(e), url=url), f"{type(e).__name__}: {e}") from None
    ms = int((time.monotonic() - t0) * 1000)
    try:
        return (json.loads(raw.decode("utf-8", "replace")) if raw else {}), ms
    except ValueError:
        return {}, ms


def _with_deadline(fn, secs: float, kind: str):
    """Run fn() but give up after `secs` seconds in total (a hung socket must not hang the wizard)."""
    box: dict = {}

    def work():
        try:
            box["v"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["e"] = e

    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(secs)
    if th.is_alive():
        code = "server_unreachable" if kind == "local" else "no_network"
        raise _Failure(code, f"No answer within {int(secs)} s")
    if "e" in box:
        raise box["e"]
    return box["v"]


# ---------------------------------------------------------------- the three round trips
def _test_claude(daemon, p: dict) -> dict:
    host = _host()
    cli = host.find_cli("claude")
    if not cli:
        raise _Failure("no_claude", "Claude Code was not found")
    base = [cli, "-p", "Reply with the single word ok.", "--output-format", "json"]
    flags = {"creationflags": 0x08000000} if os.name == "nt" else {}

    def go(model: bool):
        cmd = base + (["--model", CLAUDE_TEST_MODEL] if model else [])
        return _run(cmd, capture_output=True, text=True, timeout=CLAUDE_TIMEOUT, stdin=subprocess.DEVNULL, **flags)

    t0 = time.monotonic()
    try:
        r = go(True)
        if r.returncode != 0 and re.search(r"unknown option|unrecognized", (r.stderr or "") + (r.stdout or ""), re.I):
            r = go(False)
    except subprocess.TimeoutExpired:
        raise _Failure("no_network", f"Claude did not answer within {int(CLAUDE_TIMEOUT)} s") from None
    except FileNotFoundError:
        raise _Failure("no_claude", "Claude Code was not found") from None
    except OSError as e:
        raise _Failure("no_claude", str(e)) from None
    ms = int((time.monotonic() - t0) * 1000)
    out = (r.stdout or "").strip()
    parsed = {}
    try:
        parsed = json.loads(out.splitlines()[-1]) if out else {}
    except (ValueError, IndexError):
        parsed = {}
    text = " ".join(str(x) for x in (parsed.get("result", ""), r.stderr or "", "" if parsed else out))
    if r.returncode != 0 or parsed.get("is_error"):
        code = _local_code(text=text, kind="claude")
        raise _Failure("signin_failed" if code == "unknown" else classify("claude", text=text), text[:200])
    if not parsed.get("result") and not out:
        raise _Failure("signin_failed", "Claude returned nothing")
    return {"ms": ms, "model": parsed.get("model") or CLAUDE_TEST_MODEL}


def _test_key(daemon, p: dict) -> dict:
    host = _host()
    pid = str(p.get("provider", ""))
    key = str(p.get("key", "")).strip().strip('"').strip("'")
    if pid not in host.PRESETS:
        raise _Failure("unknown", "Pick a provider first")
    from_store = not key  # no key sent: test the one already saved (it stays on the daemon side)
    if from_store:
        key = host.preset_key(pid, _cfg(daemon)).strip()
        remember_secret(key)
    if len(key) < 8 or re.search(r"\s", key):
        raise _Failure("key_invalid", "That does not look like an API key")
    pre = {**host.PRESETS[pid], **(_cfg(daemon).get("presets", {}).get(pid) or {})}
    base = pre["url"].rstrip("/")

    def trip():
        if pre.get("list") == "anthropic":
            hdr = {"x-api-key": key, "anthropic-version": "2023-06-01"}
            _, ms = _http("key", base + "/messages", hdr, {"model": CLAUDE_TEST_MODEL, "max_tokens": 1,
                                                           "messages": [{"role": "user", "content": "ok"}]}, KEY_TIMEOUT)
            return {"ms": ms, "model": CLAUDE_TEST_MODEL}
        d, ms = _http("key", base + "/models", {"Authorization": f"Bearer {key}"}, None, KEY_TIMEOUT)
        ids = [{"id": str(m.get("id") or m.get("name")), "created": m.get("created") or 0}
               for m in (d.get("data", d.get("models", [])) if isinstance(d, dict) else []) or []
               if isinstance(m, dict) and (m.get("id") or m.get("name"))]
        model = pre.get("model") or ((host.pick_models(pid, pre, ids) or [None])[0] if ids else None)
        return {"ms": ms, "model": model}

    res = _with_deadline(trip, KEY_TIMEOUT, "key")
    res["last4"] = key[-4:]
    if not from_store:
        res["_key"] = key  # only a freshly pasted key is saved
    return res


def _candidates(url: str) -> list[str]:
    url = (url or "").strip().rstrip("/")
    if not url:
        return []
    if not re.match(r"^https?://", url, re.I):
        url = "http://" + url
    return [url] if re.search(r"/v\d+$", url) else [url + "/v1", url]


def _test_local(daemon, p: dict) -> dict:
    key = str(p.get("key", "")).strip()
    cands = _candidates(str(p.get("url", "")))
    if not cands:
        raise _Failure("server_unreachable", "Add a server address first")
    hdr = {"Authorization": f"Bearer {key}"} if key else {}

    def trip():
        last: _Failure | None = None
        for base in cands:
            try:
                d, ms1 = _http("local", base + "/models", hdr, None, LOCAL_TIMEOUT)
            except _Failure as f:
                last = last or f
                if f.code in ("key_invalid", "key_forbidden", "rate_limited"):
                    raise
                continue
            ids = [str(m["id"]) for m in (d.get("data", []) if isinstance(d, dict) else []) if isinstance(m, dict) and m.get("id")]
            if not ids:
                raise _Failure("model_missing", "The server has no model loaded")
            _, ms2 = _http("local", base + "/chat/completions", hdr,
                           {"model": ids[0], "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]}, LOCAL_TIMEOUT)
            return {"ms": ms1 + ms2, "model": ids[0], "_base": base}
        raise last or _Failure("server_unreachable", "No model server answered")

    return _with_deadline(trip, LOCAL_TIMEOUT, "local")


# ---------------------------------------------------------------- brain_test
def _save_after_ok(daemon, kind: str, p: dict, res: dict) -> None:
    """Save only after a real round trip said ok, through nimbusd's own functions."""
    host = _host()
    cfg = _cfg(daemon)
    if kind == "key" and "_key" in res:
        r = host.save_api_key(str(p["provider"]), res["_key"], cfg)
        if not r.get("ok"):
            msg = str(r.get("error", ""))
            code = _local_code(text=msg, kind="key")
            if "refused" in msg.lower():
                code = "key_invalid"
            raise _Failure("no_network" if code == "unknown" else code, msg)
        _emit(daemon, "keys", host.api_keys(cfg), [res["_key"]])
    elif kind == "local":
        base = res.get("_base", "")
        known = {u for _, u in getattr(host, "LOCAL_SERVERS", [])}
        if base and base not in known:
            r = host.connect(cfg, base + (" " + p["key"] if p.get("key") else ""))
            if not r.get("ok"):
                raise _Failure("server_unreachable", str(r.get("error", "")))
    try:
        _emit(daemon, "models", {"models": host.model_list(cfg), "model": getattr(daemon, "model", None)}, [res.get("_key", "")])
        _emit(daemon, "setup", host.setup_state(cfg, daemon.bridge.up), [res.get("_key", "")])
    except Exception:  # noqa: BLE001  (the result matters more than the refresh)
        log.debug("refresh after save skipped")


def run_brain_test(daemon, p: dict) -> dict:
    kind = str(p.get("kind", ""))
    secrets = [str(p.get("key", ""))] if p.get("key") else []
    remember_secret(str(p.get("key", "")))
    out: dict
    try:
        if kind == "claude":
            res = _test_claude(daemon, p)
        elif kind == "key":
            res = _test_key(daemon, p)
        elif kind == "local":
            res = _test_local(daemon, p)
        else:
            raise _Failure("unknown", "Unknown brain kind")
        _save_after_ok(daemon, kind, p, res)
        out = {"ok": True, "kind": kind, "ms": res.get("ms"), "model": res.get("model")}
        if res.get("last4"):
            out["last4"] = res["last4"]
    except _Failure as f:
        out = {"ok": False, "kind": kind, "code": f.code if f.code in CODES else "unknown", "detail": redact(f.detail, secrets)[:200]}
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "kind": kind, "code": "unknown", "detail": redact(f"{type(e).__name__}: {e}", secrets)[:200]}
    out = _scrub({k: v for k, v in out.items() if v is not None}, secrets)
    log.info("brain_test kind=%s ok=%s code=%s ms=%s", kind, out["ok"], out.get("code"), out.get("ms"))
    _LAST.clear()
    _LAST.update(out, at=time.time())
    _emit(daemon, "brain_result", out, secrets)
    return out


def _spawn(fn, *a) -> None:
    if SYNC:
        fn(*a)
    else:
        threading.Thread(target=fn, args=a, daemon=True).start()


def cmd_brain_test(daemon, payload) -> None:
    p = dict(payload or {})
    kind = str(p.get("kind", ""))
    with _lock:
        if kind in _running:
            return
        _running.add(kind)

    def work():
        try:
            run_brain_test(daemon, p)
        finally:
            with _lock:
                _running.discard(kind)

    _spawn(work)


# ---------------------------------------------------------------- local_scan
def _probe(base: str, timeout: float) -> bool:
    try:
        with _urlopen(urllib.request.Request(base + "/models", headers={"User-Agent": "Nimbus desktop assistant"}), timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace") or "{}")
        return isinstance(d, dict) and isinstance(d.get("data", d.get("models")), list)
    except Exception:  # noqa: BLE001
        return False


def scan_local(daemon=None) -> list[dict]:
    targets = [(f"http://127.0.0.1:{port}/v1", name, kind) for port, name, kind in SCAN_PORTS]
    for s in (_cfg(daemon).get("servers", []) if daemon is not None else []):
        url = str(s.get("url", ""))
        if url:
            targets.append((url, re.sub(r"^https?://", "", url).split("/")[0], "other"))
    with ThreadPoolExecutor(max_workers=max(1, len(targets))) as ex:
        up = list(ex.map(lambda t: _probe(t[0], SCAN_TIMEOUT), targets))
    return [{"name": n, "url": u, "kind": k} for (u, n, k), ok in zip(targets, up) if ok]


def cmd_local_scan(daemon, payload) -> None:
    def work():
        try:
            servers = scan_local(daemon)
        except Exception:  # noqa: BLE001
            servers = []
        _emit(daemon, "servers_found", {"servers": servers})

    _spawn(work)


# ---------------------------------------------------------------- checks
def check_brain_roundtrip() -> dict:
    """Last known result only. No network, no subprocess."""
    if not _LAST:
        return {"status": "todo", "detail": "Not tested yet", "fix": {"label": "Pick a brain", "do": "brain"}}
    if _LAST.get("ok"):
        return {"status": "ok", "detail": f"{_LAST.get('kind')} answered", "fix": None}
    return {"status": "fail", "detail": str(_LAST.get("code") or "unknown"), "fix": {"label": "Fix", "do": "brain"}}


COMMANDS = {"brain_test": cmd_brain_test, "local_scan": cmd_local_scan}
CHECKS = {"brain_roundtrip": check_brain_roundtrip}
