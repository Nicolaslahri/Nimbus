"""Any model provider: custom OpenAI-compatible, Anthropic-compatible and Gemini-native endpoints, local server
detection (Ollama, LM Studio, llama.cpp, Jan), and a per-provider test.

Pure Python, standard library only, no import of nimbusd. nimbusd.py calls into this module through a few small hooks:
  * ApiBrain._ask   -> native_request() / open_stream() for the "anthropic" and "gemini" kinds
  * providers()     -> custom_entries() puts the user's added providers in the model list
  * api_keys()      -> key_rows() lists them next to the built-in presets in settings
  * the daemon      -> add_provider / remove_provider / set_key / test_provider / detect_local commands

Provider records (no secrets) live in <config dir>/custom-providers.json. Each key lives in its own file in the
config dir, owner-only (chmod 600; on Windows the config dir is under the user's profile). Keys are sent only in
request headers, never in URLs, and never appear in a returned error.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Nimbus desktop assistant"
KINDS = {
    "openai": "OpenAI-compatible",
    "anthropic": "Anthropic-compatible",
    "gemini": "Gemini (native)",
}
NATIVE = ("anthropic", "gemini")  # kinds that are not the OpenAI chat format
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
STORE = "custom-providers.json"
# Not chat models: kept out of the bar's list.
NOT_CHAT = re.compile(r"embed|rerank|whisper|tts|transcribe|moderation|dall-e|image|imagen|veo|audio|realtime|guard|aqa",
                      re.I)



def _make_safe_redirect():
    # built when first needed: a class body at import time would load urllib.request at start-up (see lazyboot)
    class _SafeRedirect(urllib.request.HTTPRedirectHandler):
        """urllib copies every header (the API key too) to wherever a redirect points. Drop the key headers when the
        target is another site, or the same site on plain http, so a key never leaves the provider it was typed for."""
        KEYS = ("authorization", "x-api-key", "x-goog-api-key")

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            new = super().redirect_request(req, fp, code, msg, headers, newurl)
            if new is None:
                return None
            a, b = urllib.parse.urlparse(req.full_url), urllib.parse.urlparse(newurl)
            if (a.scheme, a.netloc) != (b.scheme, b.netloc):
                for h in list(new.headers):
                    if h.lower() in self.KEYS:
                        del new.headers[h]
                for h in list(new.unredirected_hdrs):
                    if h.lower() in self.KEYS:
                        del new.unredirected_hdrs[h]
            return new
    return _SafeRedirect


_lazy: dict = {}


def __getattr__(name):  # mp._SafeRedirect, made on first use
    if name == "_SafeRedirect":
        if name not in _lazy:
            _lazy[name] = _make_safe_redirect()
        return _lazy[name]
    raise AttributeError(name)


def _safe_urlopen(req, timeout=None):
    if "opener" not in _lazy:
        _lazy["opener"] = urllib.request.build_opener(__getattr__("_SafeRedirect"))
    return _lazy["opener"].open(req, timeout=timeout)


_urlopen = _safe_urlopen  # tests replace this


# ---------------------------------------------------------------- small helpers
def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:32] or "provider"


def _chmod_private(path: str) -> None:
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _write_private(path: str, text: str) -> None:
    """Write a file only its owner can read, with no moment where it is world-readable."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(tmp, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    _chmod_private(tmp)
    os.replace(tmp, path)


def clean_url(url: str) -> str:
    """The URL the user typed, with a scheme and no trailing slash. Raises ValueError for anything that is not http(s)."""
    url = (url or "").strip().rstrip("/")
    if not url:
        raise ValueError("Enter the base URL of the provider")
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I):
        url = "http://" + url if re.match(r"^(127\.|localhost|192\.168\.|10\.|\[::1\])", url) else "https://" + url
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("The URL must start with http:// or https://")
    return url


def _private_or_https(url: str) -> bool:
    """True for https, or http to this PC / a home network / a bare LAN name (where a key never crosses the internet)."""
    import ipaddress
    p = urllib.parse.urlparse(url)
    if p.scheme == "https":
        return True
    host = (p.hostname or "").lower()
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")  # + Tailscale
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".home", ".internal", ".ts.net"))


def candidate_bases(kind: str, url: str) -> list[str]:
    """API base URLs worth trying for what the user typed: a bare host gets the usual version path added."""
    url = clean_url(url)
    path = urllib.parse.urlparse(url).path.strip("/")
    if kind == "gemini":
        return [url] if path else [url + "/v1beta"]
    if path:  # already points somewhere ('/v1', '/openai/v1', '/api/paas/v4'...): trust it
        return [url]
    return [url + "/v1", url]


def spec(kind: str, url: str, key: str = "", model: str = "", **more) -> dict:
    return {"kind": kind, "url": url.rstrip("/"), "key": key, "model": model, **more}


# ---------------------------------------------------------------- request building
def _headers(sp: dict) -> dict:
    h = {"Content-Type": "application/json", "User-Agent": UA}
    key, kind = sp.get("key", ""), sp.get("kind", "openai")
    if kind == "anthropic":
        h["anthropic-version"] = "2023-06-01"
        if key:
            h["x-api-key"] = key
            if "api.anthropic.com" not in sp["url"]:  # compatible gateways differ on which header they read
                h["Authorization"] = f"Bearer {key}"
    elif kind == "gemini":
        if key:
            h["x-goog-api-key"] = key
    elif key:
        h["Authorization"] = f"Bearer {key}"
    return h


def _parts(content, kind: str) -> list:
    """OpenAI-style message content (a string, or text / image_url parts) as Anthropic or Gemini parts."""
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    out = []
    for c in content or []:
        if c.get("type") == "text":
            if c.get("text"):
                out.append({"type": "text", "text": c["text"]} if kind == "anthropic" else {"text": c["text"]})
        elif c.get("type") == "image_url":
            m = re.match(r"data:([^;]+);base64,(.*)$", (c.get("image_url") or {}).get("url", ""), re.S)
            if not m:
                continue
            if kind == "anthropic":
                out.append({"type": "image", "source": {"type": "base64", "media_type": m.group(1), "data": m.group(2)}})
            else:
                out.append({"inlineData": {"mimeType": m.group(1), "data": m.group(2)}})
    return out


def _turns(messages: list, kind: str) -> tuple[str, list]:
    """(system text, alternating user/assistant turns) from OpenAI-style messages; same-role neighbours are merged
    because both native APIs insist on alternation."""
    system, turns = [], []
    for m in messages:
        text_parts = _parts(m.get("content"), kind)
        if m.get("role") == "system":
            system += [p.get("text", "") for p in text_parts]
            continue
        role = "assistant" if m.get("role") == "assistant" else "user"
        if not text_parts:
            continue
        if turns and turns[-1][0] == role:
            turns[-1][1].extend(text_parts)
        else:
            turns.append((role, list(text_parts)))
    return "\n\n".join(s for s in system if s), turns


def build_request(sp: dict, messages: list, *, stream: bool, max_tokens: int = 1500, temperature: float = 0.2,
                  extra: dict | None = None) -> urllib.request.Request:
    """The chat request for a provider spec, in that provider's own format."""
    kind, base = sp.get("kind", "openai"), sp["url"].rstrip("/")
    model = sp["model"]
    if kind == "anthropic":
        system, turns = _turns(messages, "anthropic")
        body = {"model": model, "max_tokens": max_tokens, "temperature": temperature, "stream": stream,
                "messages": [{"role": r, "content": p} for r, p in turns]}
        if system:
            body["system"] = system
        url = base + "/messages"
    elif kind == "gemini":
        system, turns = _turns(messages, "gemini")
        body = {"contents": [{"role": "model" if r == "assistant" else "user", "parts": p} for r, p in turns],
                "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        mid = model if model.startswith("models/") else "models/" + model
        url = f"{base}/{mid}:" + ("streamGenerateContent?alt=sse" if stream else "generateContent")
    else:
        body = {"model": model, "messages": messages, "stream": stream, "temperature": temperature,
                "max_tokens": max_tokens, **(extra or {})}
        url = base + "/chat/completions"
    return urllib.request.Request(url, data=json.dumps(body).encode(), headers=_headers(sp))


def parse_reply(kind: str, d: dict) -> str:
    """The text of a non-streamed reply."""
    if kind == "anthropic":
        return "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
    if kind == "gemini":
        c = (d.get("candidates") or [{}])[0].get("content") or {}
        return "".join(p.get("text", "") for p in c.get("parts", []) if not p.get("thought"))
    return ((d.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


# ---------------------------------------------------------------- streaming: native events -> OpenAI-shaped lines
def _delta_line(text: str) -> bytes:
    return b"data: " + json.dumps({"choices": [{"delta": {"content": text}}]}).encode() + b"\n"


def _translate(resp, kind: str):
    """Yield OpenAI-style SSE lines ('data: {choices:[{delta:{content}}]}', then '[DONE]') for a native stream, so
    ApiBrain's one reader works for every kind. Reasoning ('thinking') text is dropped."""
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data:
            continue
        try:
            d = json.loads(data)
        except ValueError:
            continue
        if kind == "anthropic":
            t = d.get("type")
            if t == "error":
                raise OSError((d.get("error") or {}).get("message", "the provider reported an error"))
            if t == "content_block_delta" and (d.get("delta") or {}).get("type") == "text_delta":
                yield _delta_line(d["delta"].get("text", ""))
            elif t == "message_stop":
                break
        else:  # gemini
            if d.get("error"):
                raise OSError(str(d["error"].get("message", "the provider reported an error")))
            for cand in d.get("candidates") or []:
                for p in (cand.get("content") or {}).get("parts") or []:
                    if p.get("text") and not p.get("thought"):
                        yield _delta_line(p["text"])
    yield b"data: [DONE]\n"


class _Stream:
    def __init__(self, resp, kind):
        self.resp, self.kind = resp, kind

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.resp.close()
        return False

    def __iter__(self):
        return _translate(self.resp, self.kind)


def open_stream(req, kind: str = "openai", timeout: float = 120):
    """urlopen for a chat request; native kinds come back as OpenAI-shaped lines."""
    resp = _urlopen(req, timeout=timeout)
    return resp if kind not in NATIVE else _Stream(resp, kind)


def native_request(prov: dict, key: str, body: dict):
    """For ApiBrain: the request for a provider of a native kind, or None for OpenAI-compatible ones."""
    if prov.get("kind") not in NATIVE:
        return None
    sp = spec(prov["kind"], prov["url"], key, prov["model"])
    return build_request(sp, body["messages"], stream=True, max_tokens=body.get("max_tokens", 1500),
                         temperature=body.get("temperature", 0.2))


# ---------------------------------------------------------------- listing models
def list_models(sp: dict, timeout: float = 10) -> list[dict]:
    """[{'id', 'created'}] from the provider's own model list (raises on a bad key or an unreachable server)."""
    kind, base = sp.get("kind", "openai"), sp["url"].rstrip("/")
    anth = kind == "anthropic" or sp.get("list") == "anthropic"
    if kind == "gemini":
        url = base + "/models?pageSize=1000"
    else:
        url = base + "/models" + ("?limit=100" if anth else "")
    h = _headers({**sp, "kind": "anthropic" if anth else kind})
    h.pop("Content-Type", None)
    with _urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
        d = json.load(r)
    out = []
    for m in d.get("data", d.get("models", [])) or []:
        if not isinstance(m, dict) or not (m.get("id") or m.get("name")):
            continue
        if kind == "gemini" and "generateContent" not in (m.get("supportedGenerationMethods") or ["generateContent"]):
            continue
        mid = str(m.get("id") or m.get("name"))
        mid = mid[len("models/"):] if mid.startswith("models/") else mid
        created = m.get("created") or m.get("created_at") or 0
        if isinstance(created, str):
            created = int(re.sub(r"\D", "", created[:10]) or 0)
        out.append({"id": mid, "created": created})
    return out


def pick_chat(listed: list[dict], limit: int = 12) -> list[str]:
    keep = sorted((m for m in listed if not NOT_CHAT.search(m["id"])), key=lambda m: (-(m.get("created") or 0), m["id"]))
    seen, out = set(), []
    for m in keep:
        if m["id"] not in seen:
            seen.add(m["id"])
            out.append(m["id"])
    return out[:limit]


def explain(e: Exception, name: str = "the provider") -> str:
    """A short, key-free reason for a failed call."""
    if isinstance(e, urllib.error.HTTPError):
        if e.code in (401, 403):
            return "the key was refused"
        if e.code == 404:
            return f"{name} answered 404 (check the base URL and the model name)"
        if e.code == 429:
            return f"{name} says rate limit or no credit (429)"
        return f"{name} answered {e.code}"
    if isinstance(e, urllib.error.URLError):
        return f"could not reach {name} ({str(e.reason)[:60]})"
    return f"{name}: {str(e)[:80]}"


# ---------------------------------------------------------------- the test button
def test_provider(sp: dict, timeout: float = 15) -> dict:
    """Check a provider end to end: list its models (when it has a list), then one tiny chat turn on the first model.
    Returns {'ok', 'models', 'model', 'ms', 'reply', 'error'}. Never raises."""
    name = sp.get("name") or "the provider"
    out = {"ok": False, "models": 0, "model": sp.get("model", ""), "ms": 0, "reply": "", "error": ""}
    listed: list[str] = []
    try:
        listed = pick_chat(list_models(sp, timeout), 50)
        out["models"] = len(listed)
    except Exception as e:  # noqa: BLE001
        if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403):
            out["error"] = explain(e, name)
            return out
        out["list_error"] = explain(e, name)  # some servers have no list: the chat turn below decides
    model = sp.get("model") or (sp.get("models") or listed or [""])[0]
    if not model:
        out["error"] = out.get("list_error") or "no model to try: add a model name"
        return out
    out["model"] = model
    t0 = time.time()
    chat_kind = "openai" if sp.get("list") == "anthropic" else sp.get("kind", "openai")  # the Anthropic preset's chat path
    try:
        req = build_request({**sp, "kind": chat_kind, "model": model},
                            [{"role": "user", "content": "Reply with the single word: ok"}],
                            stream=False, max_tokens=16, temperature=0)
        with _urlopen(req, timeout=timeout) as r:
            reply = parse_reply(chat_kind, json.load(r))
    except Exception as e:  # noqa: BLE001
        out["error"] = explain(e, name)
        return out
    out.update(ok=True, ms=int((time.time() - t0) * 1000), reply=reply.strip()[:40])
    return out


# ---------------------------------------------------------------- local servers
def local_servers(env: dict | None = None) -> list[tuple[str, str]]:
    """Servers worth probing on this PC, as (name, OpenAI-style base). 127.0.0.1 and not 'localhost': on Windows
    'localhost' tries IPv6 first and each probe then waits for a timeout."""
    env = os.environ if env is None else env
    ollama = "http://127.0.0.1:11434/v1"
    host = (env.get("OLLAMA_HOST") or "").strip()
    if host:  # '0.0.0.0:11435', 'http://box:11434', ':11434'
        host = re.sub(r"^https?://", "", host).rstrip("/")
        host = re.sub(r"^(0\.0\.0\.0|\[::\])", "127.0.0.1", host)
        host = "127.0.0.1" + host if host.startswith(":") else host
        host = host if ":" in host else host + ":11434"
        ollama = f"http://{host}/v1"
    return [("Ollama", ollama), ("LM Studio", "http://127.0.0.1:1234/v1"),
            ("llama.cpp", "http://127.0.0.1:8080/v1"), ("Jan", "http://127.0.0.1:1337/v1")]


def detect_local(env: dict | None = None, timeout: float = 0.6) -> list[dict]:
    """Which of the local servers answer right now: [{'name', 'url', 'models': [ids]}]."""
    out = []
    for name, base in local_servers(env):
        try:
            ids = [m["id"] for m in list_models(spec("openai", base), timeout)]
        except Exception:  # noqa: BLE001  (not running)
            continue
        out.append({"name": name, "url": base, "models": ids})
    return out


# ---------------------------------------------------------------- the user's added providers
def _store(cdir: str) -> str:
    return os.path.join(cdir, STORE)


def key_path(cdir: str, pid: str) -> str:
    return os.path.join(cdir, f"{pid}-key")


def load_custom(cdir: str) -> list[dict]:
    try:
        with open(_store(cdir), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    return [p for p in d if isinstance(p, dict) and p.get("id") and p.get("url") and p.get("kind") in KINDS] \
        if isinstance(d, list) else []


def _save_custom(cdir: str, items: list[dict]) -> None:
    _write_private(_store(cdir), json.dumps(items, indent=2))


def is_custom(cdir: str, pid: str) -> bool:
    return any(p["id"] == pid for p in load_custom(cdir))


def read_key(cdir: str, pid: str) -> str:
    try:
        with open(key_path(cdir, pid), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _models_from_text(text: str) -> list[str]:
    return [m for m in re.split(r"[,\s]+", text or "") if m]


def add_provider(cdir: str, name: str, kind: str, url: str, key: str = "", models_text: str = "",
                 timeout: float = 10) -> dict:
    """Settings: add (or update, when the name already exists) a provider. The key and the model list are checked
    with the provider first; nothing is saved when that fails. A manual model list works for servers that have no
    /models endpoint."""
    name = (name or "").strip()
    key = (key or "").strip().strip('"').strip("'")
    if kind not in KINDS:
        return {"ok": False, "error": "Pick a provider type"}
    if not name:
        return {"ok": False, "error": "Give the provider a name"}
    if key and re.search(r"\s", key):
        return {"ok": False, "error": "That doesn't look like an API key"}
    manual = _models_from_text(models_text)
    try:
        bases = candidate_bases(kind, url)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if key and not all(_private_or_https(b) for b in bases):
        return {"ok": False, "error": "Not saved: that address is plain http on the internet, so the key would travel "
                                       "unencrypted. Use https://"}
    models, base, last = [], "", ""
    for b in bases:
        try:
            models = pick_chat(list_models(spec(kind, b, key), timeout), 20)
            base = b
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return {"ok": False, "error": f"Not saved: {explain(e, name)}"}
            last = explain(e, name)
        except Exception as e:  # noqa: BLE001
            last = explain(e, name)
    if not base:
        if not manual:
            return {"ok": False, "error": f"Not saved: {last}. If it has no model list, type the model names too."}
        base = bases[0]
    models = manual or models
    if not models:
        return {"ok": False, "error": "Not saved: the provider listed no chat models. Type a model name."}
    items = load_custom(cdir)
    old = next((p for p in items if p["name"].lower() == name.lower()), None)
    pid = old["id"] if old else "custom-" + slug(name)
    while not old and any(p["id"] == pid for p in items):
        pid += "x"
    rec = {"id": pid, "name": name, "kind": kind, "url": base, "models": models, "vision": True}
    items = [p for p in items if p["id"] != pid] + [rec]
    if key:
        _write_private(key_path(cdir, pid), key + "\n")
    _save_custom(cdir, items)
    return {"ok": True, "provider": pid, "name": name, "models": len(models), "added": True}


def set_key(cdir: str, pid: str, key: str) -> dict:
    """Replace a custom provider's key, checked with the provider first."""
    rec = next((p for p in load_custom(cdir) if p["id"] == pid), None)
    key = (key or "").strip().strip('"').strip("'")
    if not rec:
        return {"ok": False, "error": "Unknown provider"}
    if len(key) < 4 or re.search(r"\s", key):
        return {"ok": False, "error": "That doesn't look like an API key"}
    try:
        list_models(spec(rec["kind"], rec["url"], key), 10)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {"ok": False, "error": f"Not saved: {explain(e, rec['name'])}"}
    except Exception:  # noqa: BLE001  (no model list on this server: keep the key, the test button shows the rest)
        pass
    _write_private(key_path(cdir, pid), key + "\n")
    return {"ok": True, "provider": pid, "name": rec["name"], "models": len(rec["models"])}


def remove_provider(cdir: str, pid: str) -> dict:
    items = load_custom(cdir)
    if not any(p["id"] == pid for p in items):
        return {"ok": False, "error": "Unknown provider"}
    _save_custom(cdir, [p for p in items if p["id"] != pid])
    try:
        os.remove(key_path(cdir, pid))
    except OSError:
        pass
    return {"ok": True, "provider": pid, "removed": True}


def refresh_models(cdir: str, pid: str, timeout: float = 10) -> list[str]:
    """Fetch the model list again and keep it (raises when the provider cannot be reached)."""
    items = load_custom(cdir)
    rec = next(p for p in items if p["id"] == pid)
    models = pick_chat(list_models(spec(rec["kind"], rec["url"], read_key(cdir, pid)), timeout), 20)
    if models:
        rec["models"] = models
        _save_custom(cdir, items)
    return rec["models"]


def custom_spec(cdir: str, pid: str) -> dict | None:
    rec = next((p for p in load_custom(cdir) if p["id"] == pid), None)
    if not rec:
        return None
    return spec(rec["kind"], rec["url"], read_key(cdir, pid), "", name=rec["name"], models=rec["models"])


def custom_entries(cdir: str) -> list[dict]:
    """Provider dicts for nimbusd's model list: one per model of every added provider (id 'key:<pid>#<model>')."""
    out = []
    for rec in load_custom(cdir):
        key = read_key(cdir, rec["id"])
        for m in rec["models"]:
            out.append({"id": f"key:{rec['id']}#{m}", "name": f"{m} · {rec['name']}", "icon": "hub", "url": rec["url"],
                        "model": m, "kind": rec["kind"], "key": key, "vision": rec.get("vision", True)})
    return out


def key_rows(cdir: str) -> list[dict]:
    """Rows for the settings chips, shaped like nimbusd.api_keys() plus custom/kind/url."""
    rows = []
    for rec in load_custom(cdir):
        k = read_key(cdir, rec["id"])
        rows.append({"id": rec["id"], "name": rec["name"], "has": True, "hint": ("…" + k[-4:]) if len(k) > 12 else "",
                     "help": "", "env": False, "custom": True, "kind": rec["kind"], "url": rec["url"],
                     "needsKey": not k, "models": len(rec["models"])})
    return rows
