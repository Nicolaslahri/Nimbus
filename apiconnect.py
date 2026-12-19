"""Universal API connector: add any REST API and the model can call it.

The user pastes an OpenAPI or Swagger address, a spec file (JSON, or YAML when PyYAML is installed) or a curl example.
Nimbus turns the endpoints into operations the model calls with {"do":"api_call","api":..,"op":..,"args":..}. Credentials
(API key, bearer token, basic login, OAuth client credentials) live in the Nimbus config folder in their own file,
readable by this user only; the model never sees them and they are never put in the prompt, a log line or a result.

Anything but a read (GET, HEAD, OPTIONS) asks the user first; that check is made by the caller with describe_call().
Responses are cut down to a short summary before the model reads them.

Linux, macOS and Windows: the only OS-specific part is where the folder is and how a file is made private
(chmod on POSIX, icacls on Windows); both sit in config_dir() and _protect().
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = {"User-Agent": "Nimbus desktop assistant"}
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
MAX_OPS = 300
MAX_SPEC = 5_000_000
MAX_BODY = 1_000_000
TIMEOUT = 20
SECRET_KEYS = re.compile(r"(?i)pass(word|wd)?|secret|token|api[_-]?key|authorization|credential|private")
_lock = threading.RLock()
_tokens: dict = {}  # OAuth access tokens: api name -> (token, expires_at). Memory only.


class ApiError(Exception):
    """Something the user (or the model) can act on; the message says what."""


# ================================================================ where things live, and keeping them private

def is_windows() -> bool:
    return sys.platform.startswith("win")


def config_dir() -> str:
    home = os.path.expanduser("~")
    if is_windows():
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "nimbus")


def apis_dir() -> str:
    return os.path.join(config_dir(), "apis")


def _index_path() -> str:
    return os.path.join(apis_dir(), "index.json")


def _secrets_path() -> str:
    return os.path.join(apis_dir(), "secrets.json")


def _protect(path: str) -> None:
    """Make a file readable by this user only. POSIX: mode 600. Windows: drop inherited access and grant only the
    current user (best effort: %APPDATA% is already per user, so a failure here is not fatal)."""
    try:
        if is_windows():
            user = os.environ.get("USERNAME") or ""
            if user:
                subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", f"{user}:F"],
                               capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
        else:
            os.chmod(path, 0o600)
    except Exception:  # noqa: BLE001
        pass


def _write_private(path: str, data: dict) -> None:
    """Write JSON atomically; the temp file is created private so a secret is never briefly world-readable."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")  # mkstemp makes it 0600 on POSIX
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        _protect(tmp)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _load() -> dict:
    return _read(_index_path())


def _save(index: dict) -> None:
    _write_private(_index_path(), index)


def _secrets() -> dict:
    return _read(_secrets_path())


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")
    return s[:40] or "api"


# ================================================================ reading a spec

def _yaml_load(text: str):
    try:
        import yaml  # type: ignore
    except ImportError as e:
        raise ApiError("That spec is YAML and PyYAML is not installed. Paste the JSON version of the spec "
                       "(most services offer openapi.json), or run: pip install pyyaml") from e
    return yaml.safe_load(text)


def load_spec_text(text: str):
    t = text.strip().lstrip("﻿")
    if not t:
        raise ApiError("The spec is empty")
    if t[0] in "{[":
        try:
            return json.loads(t)
        except ValueError as e:
            raise ApiError(f"That is not valid JSON ({str(e)[:60]})") from e
    return _yaml_load(t)


def _ref(root: dict, node, depth: int = 0):
    """Follow a local $ref ("#/components/parameters/x") to what it points at; anything else returns as is."""
    while isinstance(node, dict) and "$ref" in node and depth < 8:
        r = str(node["$ref"])
        if not r.startswith("#/"):
            return {}
        cur = root
        for part in r[2:].split("/"):
            part = part.replace("~1", "/").replace("~0", "~")
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        node, depth = cur, depth + 1
    return node


def _props(root: dict, schema, depth: int = 0) -> list:
    """The property names of an object schema, with a short type hint: [{"name","type","required"}]."""
    schema = _ref(root, schema)
    if not isinstance(schema, dict) or depth > 2:
        return []
    out = []
    for sub in schema.get("allOf", []) or []:
        out += _props(root, sub, depth + 1)
    req = set(schema.get("required") or [])
    for k, v in (schema.get("properties") or {}).items():
        v = _ref(root, v)
        out.append({"name": str(k), "type": str((v or {}).get("type", "")), "required": k in req})
    return out[:40]


def _base_url(root: dict, spec_url: str = "") -> str:
    servers = root.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict) and servers[0].get("url"):
        url = str(servers[0]["url"])
        for k, v in (servers[0].get("variables") or {}).items():
            url = url.replace("{" + k + "}", str((v or {}).get("default", "")))
        if spec_url and not re.match(r"^https?://", url):
            return urllib.parse.urljoin(spec_url, url).rstrip("/")
        return url.rstrip("/")
    if root.get("host"):  # Swagger 2
        schemes = root.get("schemes") or ["https"]
        scheme = "https" if "https" in schemes else schemes[0]
        return f"{scheme}://{root['host']}{root.get('basePath', '') or ''}".rstrip("/")
    if spec_url:
        u = urllib.parse.urlparse(spec_url)
        return f"{u.scheme}://{u.netloc}"
    return ""


def _auth_from_spec(root: dict) -> dict:
    """Best guess at the auth scheme a spec declares (the user still supplies the secret)."""
    schemes = (root.get("components") or {}).get("securitySchemes") or root.get("securityDefinitions") or {}
    for s in schemes.values():
        s = _ref(root, s)
        if not isinstance(s, dict):
            continue
        t = str(s.get("type", "")).lower()
        if t == "apikey":
            return {"type": "api_key", "in": "query" if s.get("in") == "query" else "header", "name": s.get("name", "X-API-Key")}
        if t == "http" and str(s.get("scheme", "")).lower() == "basic":
            return {"type": "basic"}
        if t == "http":
            return {"type": "bearer"}
        if t == "basic":
            return {"type": "basic"}
        if t in ("oauth2", "openidconnect"):
            flows = s.get("flows") or {}
            cc = flows.get("clientCredentials") or (s if s.get("flow") == "application" else {})
            if cc.get("tokenUrl"):
                return {"type": "oauth_cc", "token_url": cc["tokenUrl"], "scope": " ".join((cc.get("scopes") or {}).keys())}
            return {"type": "bearer"}
    return {"type": "none"}


def parse_openapi(spec, spec_url: str = "") -> dict:
    """OpenAPI 3.x or Swagger 2.0 (already decoded) -> {"title","base_url","auth","ops":[...]}."""
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ApiError("That does not look like an OpenAPI or Swagger spec (no \"paths\")")
    ops, seen = [], set()
    for path, item in spec["paths"].items():
        item = _ref(spec, item)
        if not isinstance(item, dict) or not str(path).startswith("/"):
            continue
        shared = [_ref(spec, p) for p in item.get("parameters", []) or []]
        for method in ("get", "post", "put", "patch", "delete", "head", "options"):
            o = item.get(method)
            if not isinstance(o, dict):
                continue
            params = {}
            for p in shared + [_ref(spec, p) for p in o.get("parameters", []) or []]:
                if isinstance(p, dict) and p.get("name") and p.get("in") in ("path", "query", "header", "formData"):
                    sch = _ref(spec, p.get("schema") or {})
                    params[(p["in"], p["name"])] = {
                        "name": str(p["name"]), "in": p["in"], "required": bool(p.get("required") or p["in"] == "path"),
                        "type": str(p.get("type") or (sch or {}).get("type") or ""),
                        "doc": str(p.get("description") or "")[:80]}
            body = None
            rb = _ref(spec, o.get("requestBody"))
            if isinstance(rb, dict) and rb.get("content"):
                content = rb["content"]
                ctype = next((c for c in content if "json" in c), None) or next(iter(content))
                body = {"type": "form" if "x-www-form-urlencoded" in ctype else "json",
                        "required": bool(rb.get("required")),
                        "props": _props(spec, (content.get(ctype) or {}).get("schema"))}
            for p in [_ref(spec, p) for p in (o.get("parameters") or [])] + shared:  # Swagger 2 body parameter
                if isinstance(p, dict) and p.get("in") == "body":
                    body = {"type": "json", "required": bool(p.get("required")), "props": _props(spec, p.get("schema"))}
            if any(k[0] == "formData" for k in params):
                body = {"type": "form", "required": False,
                        "props": [{"name": k[1], "type": v["type"], "required": v["required"]} for k, v in params.items() if k[0] == "formData"]}
                params = {k: v for k, v in params.items() if k[0] != "formData"}
            oid = slug(o.get("operationId") or f"{method}_{path}")
            base_id, n = oid, 2
            while oid in seen:
                oid, n = f"{base_id}_{n}", n + 1
            seen.add(oid)
            ops.append({"id": oid, "method": method.upper(), "path": str(path),
                        "summary": str(o.get("summary") or o.get("description") or "").strip().split("\n")[0][:110],
                        "params": list(params.values()), "body": body})
            if len(ops) >= MAX_OPS:
                break
        if len(ops) >= MAX_OPS:
            break
    if not ops:
        raise ApiError("That spec has no endpoints")
    title = str((spec.get("info") or {}).get("title") or "")
    return {"title": title, "base_url": _base_url(spec, spec_url), "auth": _auth_from_spec(spec), "ops": ops}


# ================================================================ reading a curl example

_SECRETISH_HEADER = re.compile(r"(?i)^(x-)?(api[-_]?key|apikey|auth[-_]?token|access[-_]?token|token|secret|x-auth.*|authorization)$")
_SECRETISH_QUERY = re.compile(r"(?i)^(api[-_]?key|apikey|key|token|access[-_]?token|auth|secret)$")


def parse_curl(text: str) -> dict:
    """A curl example (Linux, macOS or Windows quoting) -> the same shape as parse_openapi, one operation."""
    t = re.sub(r"\\\s*\r?\n|\^\s*\r?\n|`\s*\r?\n", " ", text.strip())
    try:
        toks = shlex.split(t, posix=True)
    except ValueError:
        try:
            toks = shlex.split(t.replace('\\"', '"'), posix=True)
        except ValueError as e:
            raise ApiError("Could not read that curl command (unbalanced quotes)") from e
    if not toks or not re.fullmatch(r"(?i)curl(\.exe)?", os.path.basename(toks[0])):
        raise ApiError("That is not a curl command")
    method, url, headers, data, user, get_mode = "", "", [], [], "", False
    i = 1
    takes = {"-X": "m", "--request": "m", "-H": "h", "--header": "h", "-d": "d", "--data": "d", "--data-raw": "d",
             "--data-binary": "d", "--data-urlencode": "d", "--json": "j", "-u": "u", "--user": "u", "--url": "url"}
    while i < len(toks):
        tok = toks[i]
        key, val = (tok.split("=", 1) + [None])[:2] if tok.startswith("--") and "=" in tok else (tok, None)
        if key in takes:
            if val is None:
                i += 1
                val = toks[i] if i < len(toks) else ""
            kind = takes[key]
            if kind == "m":
                method = val.upper()
            elif kind == "h":
                headers.append(val)
            elif kind in ("d", "j"):
                data.append(val)
                if kind == "j":
                    headers.append("Content-Type: application/json")
            elif kind == "u":
                user = val
            else:
                url = val
        elif key in ("-G", "--get"):
            get_mode = True
        elif tok.startswith("-"):
            pass  # -s -L -k -v -i and friends change nothing we model
        elif not url:
            url = tok
        i += 1
    if not url:
        raise ApiError("That curl command has no URL")
    if not re.match(r"^[a-z]+://", url):
        url = "https://" + url
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ApiError("Only http and https addresses can be used")
    if not method:
        method = "GET" if (get_mode or not data) else "POST"
    auth: dict = {"type": "none"}
    secret: dict = {}
    static_headers: dict = {}
    for h in headers:
        if ":" not in h:
            continue
        k, v = (s.strip() for s in h.split(":", 1))
        if k.lower() == "authorization":
            m = re.match(r"(?i)^(bearer|token)\s+(.+)$", v)
            b = re.match(r"(?i)^basic\s+(.+)$", v)
            if m:
                auth, secret = {"type": "bearer"}, {"token": m.group(2).strip()}
            elif b:
                try:
                    uname, _, pw = base64.b64decode(b.group(1) + "===").decode("utf-8", "replace").partition(":")
                    auth, secret = {"type": "basic"}, {"username": uname, "password": pw}
                except Exception:  # noqa: BLE001
                    pass
        elif _SECRETISH_HEADER.match(k):
            auth, secret = {"type": "api_key", "in": "header", "name": k}, {"key": v}
        else:
            static_headers[k] = v
    if user and auth["type"] == "none":
        uname, _, pw = user.partition(":")
        auth, secret = {"type": "basic"}, {"username": uname, "password": pw}
    query = urllib.parse.parse_qsl(u.query, keep_blank_values=True)
    qdefaults = {}
    for k, v in query:
        if _SECRETISH_QUERY.match(k) and auth["type"] == "none":
            auth, secret = {"type": "api_key", "in": "query", "name": k}, {"key": v}
        else:
            qdefaults[k] = v
    body, default_body = None, None
    raw = "&".join(data)
    if raw and get_mode:
        for k, v in urllib.parse.parse_qsl(raw, keep_blank_values=True):
            qdefaults[k] = v
        raw = ""
    if raw:
        ctype = next((v for k, v in static_headers.items() if k.lower() == "content-type"), "")
        try:
            default_body = json.loads(raw)
            body = {"type": "json", "required": False,
                    "props": [{"name": k, "type": type(v).__name__, "required": False} for k, v in default_body.items()]
                    if isinstance(default_body, dict) else []}
        except ValueError:
            default_body = dict(urllib.parse.parse_qsl(raw, keep_blank_values=True)) if "=" in raw else raw
            body = {"type": "form" if "x-www-form" in ctype or isinstance(default_body, dict) else "raw", "required": False, "props": []}
        static_headers.pop(next((k for k in static_headers if k.lower() == "content-type"), ""), None)
    host = u.hostname or "api"
    labels = [p for p in host.split(".") if p not in ("www", "api", "com", "net", "org", "io", "co", "dev", "app")]
    path = u.path or "/"
    params = [{"name": k, "in": "query", "required": False, "type": "string", "doc": f"default {v[:30]}"} for k, v in qdefaults.items()]
    op = {"id": slug(f"{method}_{path}"), "method": method, "path": path, "summary": "From your curl example",
          "params": params, "body": body, "defaults": {"query": qdefaults, "body": default_body}}
    return {"title": (labels[0] if labels else host), "base_url": f"{u.scheme}://{u.netloc}", "auth": auth,
            "secret": secret, "headers": static_headers, "ops": [op]}


# ================================================================ fetching, adding, listing

def _fetch(url: str, headers: dict | None = None, timeout: int = TIMEOUT) -> tuple[str, str]:
    if not re.match(r"^https?://", url):
        raise ApiError("Only http and https addresses can be used")
    req = urllib.request.Request(url, headers={**UA, "Accept": "application/json, application/yaml, */*", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(MAX_SPEC + 1)
        if len(raw) > MAX_SPEC:
            raise ApiError("That spec is too big (over 5 MB)")
        return raw.decode("utf-8", "replace"), r.headers.get("Content-Type", "")


_GUESS_PATHS = ("/openapi.json", "/swagger.json", "/v3/api-docs", "/api-docs", "/openapi.yaml", "/swagger/v1/swagger.json")


def _spec_from_url(url: str) -> tuple[dict, str]:
    """Fetch an address; if it is not a spec itself, look for one at the usual places on that site."""
    tried = [url]
    u = urllib.parse.urlparse(url)
    root = f"{u.scheme}://{u.netloc}"
    first_err = ""
    for cand in tried + [root + p for p in _GUESS_PATHS if root + p != url]:
        try:
            text, _ = _fetch(cand)
            spec = load_spec_text(text)
            if isinstance(spec, dict) and isinstance(spec.get("paths"), dict):
                return spec, cand
            first_err = first_err or "that address is not an API spec"
        except urllib.error.HTTPError as e:
            first_err = first_err or f"the server answered {e.code}"
        except ApiError as e:
            first_err = first_err or str(e)
        except Exception as e:  # noqa: BLE001
            first_err = first_err or f"could not reach it ({str(e)[:60]})"
            if cand == url:
                break
    raise ApiError(f"No OpenAPI or Swagger spec found: {first_err}")


def _insecure(base: str, auth: dict) -> bool:
    u = urllib.parse.urlparse(base)
    return bool(auth.get("type") not in (None, "none") and u.scheme == "http"
                and (u.hostname or "") not in ("localhost", "127.0.0.1", "::1"))


def add_api(source: str, name: str = "", auth: dict | None = None, secret: dict | None = None,
            base_url: str = "") -> dict:
    """Add (or replace) an API from an address, a file path, spec text or a curl command.
    auth: {"type": none|api_key|bearer|basic|oauth_cc, "in": header|query, "name": ..., "token_url": ..., "scope": ...}
    secret: {"key"|"token"|"username"+"password"|"client_id"+"client_secret": ...}. Nothing is called."""
    src = (source or "").strip()
    if not src:
        return {"ok": False, "error": "Paste an OpenAPI address, a spec file or a curl command"}
    try:
        parsed: dict
        if re.match(r"(?i)^curl(\.exe)?\s", src):
            parsed = parse_curl(src)
        elif re.match(r"^https?://", src) and "\n" not in src:
            spec, got = _spec_from_url(src)
            parsed = parse_openapi(spec, got)
        elif src[0] in "{[" or "\n" in src:
            parsed = parse_openapi(load_spec_text(src), "")
        else:
            path = os.path.expanduser(src.strip('"').strip("'"))
            if not os.path.isfile(path):
                return {"ok": False, "error": "Not an address, a file or a curl command"}
            if os.path.getsize(path) > MAX_SPEC:
                return {"ok": False, "error": "That file is too big (over 5 MB)"}
            with open(path, encoding="utf-8") as f:
                parsed = parse_openapi(load_spec_text(f.read()), "")
    except ApiError as e:
        return {"ok": False, "error": str(e)}
    base = (base_url or parsed["base_url"]).rstrip("/")
    if not re.match(r"^https?://[^/\s]+", base):
        return {"ok": False, "error": "That spec does not say where the API lives. Add the server address (https://...) too."}
    nm = slug(name or parsed["title"] or urllib.parse.urlparse(base).hostname or "api")
    use_auth = dict(auth) if auth and auth.get("type") else dict(parsed["auth"])
    if use_auth.get("type") not in ("none", "api_key", "bearer", "basic", "oauth_cc"):
        return {"ok": False, "error": "Auth must be none, api_key, bearer, basic or oauth_cc"}
    sec = {k: str(v) for k, v in (secret or parsed.get("secret") or {}).items() if v}
    entry = {"title": parsed["title"] or nm, "base_url": base, "auth": use_auth, "ops": parsed["ops"],
             "headers": parsed.get("headers", {}), "added": int(time.time())}
    with _lock:
        idx = _load()
        idx.setdefault("apis", {})[nm] = entry
        _save(idx)
        if sec:
            s = _secrets()
            s[nm] = sec
            _write_private(_secrets_path(), s)
    _tokens.pop(nm, None)
    out = {"ok": True, "name": nm, "ops": len(entry["ops"]), "auth": use_auth.get("type", "none"),
           "needs_secret": use_auth.get("type", "none") != "none" and not sec}
    if _insecure(base, use_auth):
        out["warning"] = "This address is http, not https: the credentials would travel unencrypted."
    return out


def set_secret(name: str, auth: dict | None, secret: dict | None) -> dict:
    """Change the auth scheme and/or the saved secret of an API."""
    with _lock:
        idx = _load()
        api = (idx.get("apis") or {}).get(name)
        if not api:
            return {"ok": False, "error": f"No API called {name}"}
        if auth and auth.get("type"):
            if auth["type"] not in ("none", "api_key", "bearer", "basic", "oauth_cc"):
                return {"ok": False, "error": "Auth must be none, api_key, bearer, basic or oauth_cc"}
            api["auth"] = dict(auth)
            _save(idx)
        if secret is not None:
            s = _secrets()
            clean = {k: str(v) for k, v in secret.items() if v}
            if clean:
                s[name] = clean
            else:
                s.pop(name, None)
            _write_private(_secrets_path(), s)
    _tokens.pop(name, None)
    return {"ok": True, "name": name}


def remove_api(name: str) -> dict:
    with _lock:
        idx = _load()
        if name not in (idx.get("apis") or {}):
            return {"ok": False, "error": f"No API called {name}"}
        del idx["apis"][name]
        _save(idx)
        s = _secrets()
        if s.pop(name, None) is not None:
            _write_private(_secrets_path(), s)
    _tokens.pop(name, None)
    return {"ok": True, "name": name, "removed": True}


def list_apis() -> list[dict]:
    """What the settings card shows. No secrets, only whether one is saved."""
    sec = _secrets()
    out = []
    for nm, a in sorted((_load().get("apis") or {}).items()):
        ops = a.get("ops", [])
        out.append({"name": nm, "title": a.get("title", nm), "base_url": a.get("base_url", ""),
                    "auth": (a.get("auth") or {}).get("type", "none"), "has_secret": bool(sec.get(nm)),
                    "ops": len(ops), "writes": sum(1 for o in ops if o["method"] not in SAFE_METHODS)})
    return out


def get_api(name: str) -> dict:
    api = (_load().get("apis") or {}).get(str(name).lower().strip())
    if not api:
        names = ", ".join((_load().get("apis") or {})) or "none added yet"
        raise ApiError(f"No API called {name!r} (connected: {names})")
    return api


def find_op(api: dict, op: str) -> dict:
    ops = api.get("ops", [])
    key = slug(op)
    for o in ops:
        if o["id"] == key:
            return o
    m = re.match(r"^([A-Za-z]+)\s+(/\S*)$", str(op).strip())  # "GET /pets/{id}" works too
    if m:
        for o in ops:
            if o["method"] == m.group(1).upper() and o["path"] == m.group(2):
                return o
    close = [o["id"] for o in ops if key in o["id"] or o["id"] in key][:5]
    raise ApiError(f"No operation {op!r}" + (f"; did you mean {', '.join(close)}?" if close else ""))


def op_line(o: dict) -> str:
    req = [p["name"] for p in o["params"] if p["required"]]
    opt = [p["name"] for p in o["params"] if not p["required"]]
    body = ""
    if o.get("body"):
        names = [p["name"] + ("*" if p["required"] else "") for p in o["body"].get("props", [])][:8]
        body = " body{" + ",".join(names) + "}" if names else " body"
    ps = (" needs " + ",".join(req) if req else "") + (" opt " + ",".join(opt[:5]) if opt else "")
    return f"{o['id']}: {o['method']} {o['path']}{ps}{body}" + (f" - {o['summary']}" if o["summary"] else "")


def find_ops(name: str = "", query: str = "", limit: int = 15) -> str:
    """Text for the model: the operations of one API, or those matching some words."""
    idx = (_load().get("apis") or {})
    pick = {name: idx[name]} if name in idx else idx
    words = [w for w in re.split(r"\W+", query.lower()) if w]
    lines = []
    for nm, a in pick.items():
        for o in a.get("ops", []):
            hay = (o["id"] + " " + o["path"] + " " + o["summary"]).lower()
            if not words or all(w in hay for w in words) or any(w in hay for w in words if len(w) > 3):
                lines.append(f"{nm}.{op_line(o)}")
    if not lines:
        return "no operation matches; try other words" if idx else "no APIs are connected"
    return "\n".join(lines[:limit]) + (f"\n(+{len(lines) - limit} more; narrow the search)" if len(lines) > limit else "")


def prompt_section(max_ops: int = 30) -> str:
    """A short block for the model's system prompt, or "" when no API is connected."""
    idx = (_load().get("apis") or {})
    if not idx:
        return ""
    total = sum(len(a.get("ops", [])) for a in idx.values())
    lines = ["Connected APIs (the user added them; credentials are handled for you, never ask for or type them): call one with "
             '{"do":"api_call","api":"<name>","op":"<operation id>","args":{path/query params by name, "body":{...} for a request body}}. '
             "Anything but a GET asks the user first. The result comes back summarised next turn."]
    for nm, a in idx.items():
        lines.append(f"- {nm} ({a.get('base_url', '')}), {len(a.get('ops', []))} operations")
        if total <= max_ops:
            lines += ["    " + op_line(o) for o in a.get("ops", [])]
    if total > max_ops:
        lines.append('Too many operations to list: look them up with {"do":"api_find","api":"<name>","query":"words"} first.')
    return "\n".join(lines)


# ================================================================ calling

def _scrub(text: str, secrets: dict) -> str:
    for v in secrets.values():
        if isinstance(v, str) and len(v) >= 4:
            text = text.replace(v, "***")
            text = text.replace(urllib.parse.quote(v, safe=""), "***")
    return text


def _redact_args(obj, depth: int = 0):
    if depth > 4:
        return "…"
    if isinstance(obj, dict):
        return {k: ("***" if SECRET_KEYS.search(str(k)) else _redact_args(v, depth + 1)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_args(v, depth + 1) for v in obj[:20]]
    return obj


def _split_args(op: dict, args: dict) -> tuple[dict, dict, dict, object]:
    """args -> (path, query, header, body). An argument named like a parameter goes there; "body" is the request
    body; leftovers become body fields on a write and query parameters on a read."""
    args = dict(args or {})
    path, query, header, body = {}, {}, {}, args.pop("body", None)
    byname = {p["name"]: p for p in op["params"]}
    defaults = (op.get("defaults") or {})
    for k, v in list(args.items()):
        p = byname.get(k)
        if p:
            {"path": path, "query": query, "header": header}.get(p["in"], query)[k] = v
            args.pop(k)
    missing = [p["name"] for p in op["params"] if p["required"] and p["name"] not in {**path, **query, **header}]
    if missing:
        raise ApiError("Missing required: " + ", ".join(missing))
    if args:  # not named parameters
        if op["method"] in SAFE_METHODS or op["method"] == "DELETE" or not op.get("body"):
            query.update({k: v for k, v in args.items()})
        else:
            body = {**(body if isinstance(body, dict) else {}), **args} if (body is None or isinstance(body, dict)) else body
    for k, v in (defaults.get("query") or {}).items():
        query.setdefault(k, v)
    if body is None and defaults.get("body") is not None:
        body = defaults["body"]
    return path, query, header, body


def describe_call(api: str, op: str, args: dict | None) -> dict:
    """What a call would do, without making it: {"write": bool, "summary": str, "details": [str]}. Raises ApiError."""
    a = get_api(api)
    o = find_op(a, op)
    path, query, header, body = _split_args(o, args or {})
    write = o["method"] not in SAFE_METHODS
    url = a["base_url"] + _fill_path(o["path"], path)
    details = [f"{o['method']} {url}"]
    if query:
        details.append("query: " + json.dumps(_redact_args(query), ensure_ascii=False)[:200])
    if body is not None:
        details.append("body: " + json.dumps(_redact_args(body), ensure_ascii=False, default=str)[:300])
    return {"write": write, "method": o["method"], "summary": f"{o['method']} {a.get('title', api)}: {o['summary'] or o['path']}"[:140],
            "details": details}


def _fill_path(template: str, values: dict) -> str:
    def sub(m):
        k = m.group(1)
        if k not in values:
            raise ApiError(f"Missing required: {k}")
        return urllib.parse.quote(str(values[k]), safe="")
    return re.sub(r"\{([^}/]+)\}", sub, template)


def _oauth_token(name: str, auth: dict, sec: dict, timeout: int = TIMEOUT) -> str:
    hit = _tokens.get(name)
    if hit and hit[1] > time.time() + 30:
        return hit[0]
    url = auth.get("token_url", "")
    if not re.match(r"^https?://", url) or not sec.get("client_id") or not sec.get("client_secret"):
        raise ApiError("OAuth needs a token address, a client id and a client secret")
    form = {"grant_type": "client_credentials"}
    if auth.get("scope"):
        form["scope"] = auth["scope"]
    last = ""
    for in_header in (False, True):  # servers differ on where the client secret goes: body first, then Basic
        f = dict(form)
        h = {**UA, "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
        if in_header:
            h["Authorization"] = "Basic " + base64.b64encode(f"{sec['client_id']}:{sec['client_secret']}".encode()).decode()
        else:
            f.update(client_id=sec["client_id"], client_secret=sec["client_secret"])
        try:
            with urllib.request.urlopen(urllib.request.Request(url, urllib.parse.urlencode(f).encode(), h), timeout=timeout) as r:
                d = json.loads(r.read(MAX_BODY).decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            last = f"the token server answered {e.code}"
            if e.code in (400, 401) and not in_header:
                continue
            raise ApiError("Could not get a token: " + last) from None
        except Exception as e:  # noqa: BLE001
            raise ApiError(f"Could not reach the token server ({_scrub(str(e), sec)[:80]})") from None
        tok = d.get("access_token") if isinstance(d, dict) else None
        if not tok:
            raise ApiError("The token server did not return an access_token")
        _tokens[name] = (tok, time.time() + int(d.get("expires_in") or 3000))
        return tok
    raise ApiError("Could not get a token: " + last)


def _auth_apply(name: str, api: dict, sec: dict, headers: dict, query: dict) -> None:
    a = api.get("auth") or {}
    t = a.get("type", "none")
    if t == "none":
        return
    if t == "api_key":
        if not sec.get("key"):
            raise ApiError("No key saved for this API: add it in Settings > APIs")
        (query if a.get("in") == "query" else headers)[a.get("name") or "X-API-Key"] = sec["key"]
    elif t == "bearer":
        if not sec.get("token"):
            raise ApiError("No token saved for this API: add it in Settings > APIs")
        headers["Authorization"] = "Bearer " + sec["token"]
    elif t == "basic":
        if not sec.get("username"):
            raise ApiError("No login saved for this API: add it in Settings > APIs")
        headers["Authorization"] = "Basic " + base64.b64encode(f"{sec['username']}:{sec.get('password', '')}".encode()).decode()
    elif t == "oauth_cc":
        headers["Authorization"] = "Bearer " + _oauth_token(name, a, sec)


def _no_redirect_opener():
    # built when first needed: a class body at import time would load urllib.request at start-up (see lazyboot)
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):  # we follow redirects ourselves, same host only, so a key never leaves
            return None
    return urllib.request.build_opener(_NoRedirect)


def _http(method: str, url: str, headers: dict, data: bytes | None, timeout: int) -> tuple[int, dict, bytes]:
    opener = _no_redirect_opener()
    hops = 0
    while True:
        req = urllib.request.Request(url, data, {**UA, **headers}, method=method)
        try:
            with opener.open(req, timeout=timeout) as r:
                return r.status, dict(r.headers), r.read(MAX_BODY + 1)[:MAX_BODY]
        except urllib.error.HTTPError as e:
            e.close() if e.code in (301, 302, 303, 307, 308) else None
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location") and hops < 3 and method in ("GET", "HEAD"):
                nxt = urllib.parse.urljoin(url, e.headers["Location"])
                a_, b_ = urllib.parse.urlparse(nxt), urllib.parse.urlparse(url)
                if (a_.scheme, a_.netloc) != (b_.scheme, b_.netloc):  # another site, or https -> http on the same one
                    return e.code, dict(e.headers), f"redirects to another site: {nxt}".encode()
                url, hops = nxt, hops + 1
                continue
            try:
                return e.code, dict(e.headers or {}), e.read(MAX_BODY + 1)[:MAX_BODY]
            finally:
                e.close()


def summarize(status: int, ctype: str, raw: bytes, limit: int = 1500) -> str:
    """A short, model-sized account of a response."""
    head = f"HTTP {status}"
    if not raw:
        return head + " (empty)"
    text = raw.decode("utf-8", "replace")
    if "json" in ctype.lower() or text.lstrip()[:1] in "{[":
        try:
            return head + " " + _shrink(json.loads(text), limit)
        except ValueError:
            pass
    if "\x00" in text[:200] or re.match(r"^(image|audio|video|application/(octet|pdf|zip))", ctype.lower()):
        return f"{head} binary data, {len(raw)} bytes ({ctype or 'unknown type'})"
    if "html" in ctype.lower() or text.lstrip().lower().startswith("<!doctype html") or text.lstrip().startswith("<html"):
        text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return f"{head} {text[:limit]}" + ("…" if len(text) > limit else "")


def _shrink(obj, limit: int) -> str:
    """JSON cut to size: long lists show their count and first items, long strings are clipped."""
    def trim(v, depth=0):
        if isinstance(v, str):
            return v if len(v) <= 160 else v[:160] + "…"
        if isinstance(v, list):
            if depth > 3:
                return f"[{len(v)} items]"
            head = [trim(x, depth + 1) for x in v[:3]]
            return head + ([f"…+{len(v) - 3} more"] if len(v) > 3 else [])
        if isinstance(v, dict):
            if depth > 3:
                return "{" + ", ".join(list(v)[:6]) + "}"
            items = list(v.items())
            out = {k: trim(x, depth + 1) for k, x in items[:25]}
            if len(items) > 25:
                out["…"] = f"+{len(items) - 25} more keys"
            return out
        return v
    note = f"(list of {len(obj)}) " if isinstance(obj, list) else ""
    s = note + json.dumps(trim(obj), ensure_ascii=False, default=str)
    return s[:limit] + ("…" if len(s) > limit else "")


def call(api: str, op: str, args: dict | None = None, timeout: int = TIMEOUT) -> str:
    """Make the call and return a short summary. The caller has already asked the user when describe_call()["write"]."""
    name = str(api).lower().strip()
    a = get_api(name)
    o = find_op(a, op)
    path, query, header, body = _split_args(o, args or {})
    sec = _secrets().get(name, {})
    headers = {**(a.get("headers") or {}), **{k: str(v) for k, v in header.items()}}
    _auth_apply(name, a, sec, headers, query)
    data = None
    if body is not None and o["method"] not in ("GET", "HEAD"):
        if (o.get("body") or {}).get("type") == "form" and isinstance(body, dict):
            data = urllib.parse.urlencode({k: v if isinstance(v, str) else json.dumps(v) for k, v in body.items()}).encode()
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            headers.setdefault("Content-Type", "application/json")
        else:
            data = str(body).encode()
    url = a["base_url"] + _fill_path(o["path"], path)
    qs = urllib.parse.urlencode([(k, ("true" if v is True else "false" if v is False else v)) for k, v in query.items()
                                 for v in (v if isinstance(v, list) else [v])], doseq=False)
    if qs:
        url += ("&" if "?" in url else "?") + qs
    try:
        status, rh, raw = _http(o["method"], url, headers, data, timeout)
    except Exception as e:  # noqa: BLE001
        raise ApiError(f"Could not reach {a.get('title', name)} ({_scrub(str(e), sec)[:100]})") from None
    ctype = next((v for k, v in rh.items() if k.lower() == "content-type"), "")
    return _scrub(summarize(status, ctype, raw), {**sec, **{"t": _tokens.get(name, ("",))[0]}})


def test_api(name: str, timeout: int = 12) -> dict:
    """Check the connection with reads only: a token request for OAuth, otherwise one parameter-free GET."""
    try:
        a = get_api(name)
        sec = _secrets().get(name, {})
        auth = a.get("auth") or {}
        if auth.get("type") == "oauth_cc":
            _tokens.pop(name, None)
            _oauth_token(name, auth, sec, timeout)
            return {"ok": True, "message": "Signed in: the server gave a token"}
        gets = [o for o in a["ops"] if o["method"] == "GET" and not any(p["required"] for p in o["params"])
                and not (o.get("body") or {}).get("required")]
        gets.sort(key=lambda o: (0 if re.search(r"(?i)health|ping|status|me\b|whoami|user|account", o["path"]) else 1, len(o["path"])))
        headers, query = dict(a.get("headers") or {}), {}
        _auth_apply(name, a, sec, headers, query)
        url = a["base_url"] + (gets[0]["path"] if gets and "{" not in gets[0]["path"] else "")
        if query:
            url += "?" + urllib.parse.urlencode(query)
        status, _, _ = _http("GET", url, headers, None, timeout)
        what = f"GET {gets[0]['path']}" if gets else "the base address"
        if status in (401, 403):
            return {"ok": False, "message": f"The server refused the credentials ({status} on {what})"}
        if status >= 500:
            return {"ok": False, "message": f"The server is having trouble ({status} on {what})"}
        return {"ok": True, "message": f"Reached it: {status} on {what}"}
    except ApiError as e:
        return {"ok": False, "message": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"Could not reach it ({_scrub(str(e), _secrets().get(name, {}))[:100]})"}
