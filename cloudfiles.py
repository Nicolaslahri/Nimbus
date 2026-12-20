"""Find and open files in Google Drive, OneDrive and Dropbox.

Two ways in, tried in this order and merged:

1. The provider's own sync folder on this PC (Drive for desktop, the OneDrive client, the Dropbox app, rclone mounts).
   No sign-in, works offline. Found by looking in the usual places per OS, and in "cloud_folders" in config.json.
2. The provider's API, when the user saved a token in ``cloud.json`` (chmod 600) in the Nimbus config folder:

       {"dropbox": {"access_token": "..."},
        "google":  {"access_token": "..."}   or   {"client_id": "...", "client_secret": "...", "refresh_token": "..."},
        "onedrive": {"access_token": "..."}  or   {"client_id": "...", "refresh_token": "..."}}

   API hits open in the browser (nothing is downloaded). Searching never changes anything in the cloud.

Nothing here imports quick.py, so quick.py can import it.
"""
from __future__ import annotations

import glob
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
UA = {"User-Agent": "Nimbus desktop assistant"}

PROVIDERS = ("google", "onedrive", "dropbox")
NAMES = {"google": "Google Drive", "onedrive": "OneDrive", "dropbox": "Dropbox"}
ALIASES = {"google drive": "google", "gdrive": "google", "drive": "google", "google": "google",
           "onedrive": "onedrive", "one drive": "onedrive", "dropbox": "dropbox", "drop box": "dropbox"}
SKIP_DIRS = {"node_modules", "__pycache__", "$recycle.bin", ".git", ".tmp.drivedownload", ".dropbox.cache", ".trash"}


class NotSetUp(Exception):
    """No sync folder and no API token for any (asked-for) provider."""


def provider_of(word: str) -> str | None:
    """'one drive' -> 'onedrive'; 'the cloud' / 'cloud' / '' -> None (all providers)."""
    return ALIASES.get(" ".join((word or "").lower().split()))


def config_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")


def write_private(path: str, text: str) -> None:
    """Save a secrets file readable by this user only (on Windows the profile folder already is)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_json(name: str) -> dict:
    try:
        with open(os.path.join(config_dir(), name), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


# ================================================================ sync folders

def _env_dirs(*names: str) -> list[str]:
    return [os.environ[n] for n in names if os.environ.get(n)]


def _dropbox_info_roots() -> list[str]:
    """Dropbox writes where its folders are into info.json (also for a moved or business folder)."""
    cands = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Dropbox", "info.json"),
             os.path.join(os.environ.get("APPDATA", ""), "Dropbox", "info.json"),
             os.path.join(HOME, ".dropbox", "info.json")]
    out: list[str] = []
    for p in cands:
        try:
            with open(p, encoding="utf-8") as f:
                for acct in json.load(f).values():
                    if isinstance(acct, dict) and acct.get("path"):
                        out.append(acct["path"])
        except (OSError, ValueError, AttributeError):
            continue
    return out


def _drive_letters_my_drive() -> list[str]:
    """Drive for desktop on Windows mounts a virtual drive: G:\\My Drive."""
    out = []
    if WIN:
        for c in "GHIJKLMNOPQRSTUVWXYZ":
            p = f"{c}:\\My Drive"
            if os.path.isdir(p):
                out.append(p)
    return out


def sync_roots(provider: str | None = None) -> dict[str, list[str]]:
    """{provider: [existing sync folders]} for this PC. Pass a provider to look at just that one."""
    cands: dict[str, list[str]] = {p: [] for p in PROVIDERS}
    cands["google"] += [os.path.join(HOME, n) for n in ("Google Drive", "GoogleDrive", "google-drive", "gdrive", "My Drive")]
    cands["google"] += glob.glob(os.path.join(HOME, "Library", "CloudStorage", "GoogleDrive-*"))
    cands["google"] += glob.glob(f"/run/user/{os.getuid()}/gvfs/google-drive:*") if hasattr(os, "getuid") else []
    cands["google"] += _drive_letters_my_drive()
    cands["onedrive"] += _env_dirs("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
    cands["onedrive"] += glob.glob(os.path.join(HOME, "OneDrive*"))
    cands["onedrive"] += glob.glob(os.path.join(HOME, "Library", "CloudStorage", "OneDrive*"))
    cands["dropbox"] += _dropbox_info_roots()
    cands["dropbox"] += glob.glob(os.path.join(HOME, "Dropbox*"))
    cands["dropbox"] += glob.glob(os.path.join(HOME, "Library", "CloudStorage", "Dropbox*"))
    extra = read_json("config.json").get("cloud_folders")  # {"google": "/mnt/gdrive", ...}: rclone mounts, odd places
    if isinstance(extra, dict):
        for k, v in extra.items():
            p = provider_of(k)
            for d in ([v] if isinstance(v, str) else v if isinstance(v, list) else []):
                if p and isinstance(d, str):
                    cands[p].append(os.path.expanduser(d))
    out: dict[str, list[str]] = {}
    for p, dirs in cands.items():
        if provider and p != provider:
            continue
        seen: list[str] = []
        for d in dirs:
            d = os.path.normpath(d)
            if os.path.isdir(d) and d not in seen:
                seen.append(d)
        if seen:
            out[p] = seen
    return out


def _tokens(query: str) -> list[str]:
    return [t for t in query.lower().replace("_", " ").replace("-", " ").replace(".", " ").split() if t]


def search_local(query: str, provider: str | None = None, limit: int = 8, seconds: float = 5.0) -> list[dict]:
    """Files in the sync folders whose name has every word of the query. Time limited, newest first."""
    want = _tokens(query)
    if not want:
        return []
    end = time.time() + seconds
    hits: list[dict] = []
    for prov, roots in sync_roots(provider).items():
        for root in roots:
            stack = [root]
            while stack and time.time() < end and len(hits) < limit * 6:
                d = stack.pop()
                try:
                    with os.scandir(d) as it:
                        for e in it:
                            if e.name.startswith(".") or e.name.lower() in SKIP_DIRS:
                                continue
                            if e.is_dir(follow_symlinks=False):
                                stack.append(e.path)
                                continue
                            name = " ".join(_tokens(e.name))
                            if all(w in name for w in want):
                                try:
                                    mt = e.stat().st_mtime
                                except OSError:
                                    mt = 0.0
                                hits.append({"name": e.name, "path": e.path, "provider": prov, "modified": mt})
                except OSError:
                    continue
    return rank(hits, query)[:limit]


def rank(hits: list[dict], query: str) -> list[dict]:
    q = " ".join(_tokens(query))
    def key(h: dict):
        n = " ".join(_tokens(os.path.splitext(h["name"])[0]))
        return (n != q, not n.startswith(q), -float(h.get("modified") or 0), len(h["name"]))
    return sorted(hits, key=key)


# ================================================================ APIs (token in cloud.json)

def _http(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 10):
    """One JSON request. Separate so tests can replace it."""
    req = urllib.request.Request(url, data=data, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        return json.loads(r.read().decode("utf-8") or "{}")


def _form(d: dict) -> bytes:
    return urllib.parse.urlencode(d).encode()


_tok: dict = {}


def _token(provider: str, creds: dict) -> str:
    """An access token: the saved one, or a fresh one from the refresh token (cached for its lifetime)."""
    cached = _tok.get(provider)
    if cached and cached[1] > time.time() + 30:
        return cached[0]
    if creds.get("refresh_token") and creds.get("client_id"):
        urls = {"google": "https://oauth2.googleapis.com/token",
                "onedrive": "https://login.microsoftonline.com/consumers/oauth2/v2.0/token",
                "dropbox": "https://api.dropboxapi.com/oauth2/token"}
        body = {"grant_type": "refresh_token", "refresh_token": creds["refresh_token"], "client_id": creds["client_id"]}
        if creds.get("client_secret"):
            body["client_secret"] = creds["client_secret"]
        r = _http(urls[provider], _form(body))
        _tok[provider] = (r["access_token"], time.time() + int(r.get("expires_in", 3000)))
        return r["access_token"]
    if creds.get("access_token"):
        return creds["access_token"]
    raise NotSetUp(provider)


def configured_apis() -> list[str]:
    c = read_json("cloud.json")
    return [p for p in PROVIDERS if isinstance(c.get(p), dict) and (c[p].get("access_token") or c[p].get("refresh_token"))]


def search_api(provider: str, query: str, limit: int = 8) -> list[dict]:
    creds = read_json("cloud.json").get(provider) or {}
    tok = _token(provider, creds)
    auth = {"Authorization": f"Bearer {tok}"}
    out: list[dict] = []
    if provider == "dropbox":
        r = _http("https://api.dropboxapi.com/2/files/search_v2",
                  json.dumps({"query": query, "options": {"max_results": limit, "file_status": "active"}}).encode(),
                  {**auth, "Content-Type": "application/json"})
        for m in r.get("matches", []):
            md = (m.get("metadata") or {}).get("metadata") or {}
            if md.get(".tag") == "file":
                out.append({"name": md.get("name", ""), "provider": provider, "api_id": md.get("path_lower", ""),
                            "modified": _iso(md.get("server_modified"))})
    elif provider == "google":
        safe = query.replace("\\", "\\\\").replace("'", "\\'")
        q = urllib.parse.urlencode({"q": f"name contains '{safe}' and trashed = false", "pageSize": limit,
                                    "orderBy": "modifiedTime desc", "fields": "files(id,name,webViewLink,modifiedTime)"})
        for f in _http("https://www.googleapis.com/drive/v3/files?" + q, headers=auth).get("files", []):
            out.append({"name": f["name"], "provider": provider, "url": f.get("webViewLink", ""),
                        "modified": _iso(f.get("modifiedTime"))})
    elif provider == "onedrive":
        q = urllib.parse.quote(query.replace("'", "''"))
        r = _http(f"https://graph.microsoft.com/v1.0/me/drive/root/search(q='{q}')?$top={limit}"
                  "&$select=name,webUrl,lastModifiedDateTime,file", headers=auth)
        for f in r.get("value", []):
            if "file" in f:
                out.append({"name": f["name"], "provider": provider, "url": f.get("webUrl", ""),
                            "modified": _iso(f.get("lastModifiedDateTime"))})
    for h in out:
        if provider == "dropbox" and h.get("api_id"):  # a link that opens the file for the signed-in browser
            h["url"] = "https://www.dropbox.com/home" + urllib.parse.quote(os.path.dirname(h["api_id"])) \
                       + "?preview=" + urllib.parse.quote(h["name"])
    return out


def _iso(s: str | None) -> float:
    if not s:
        return 0.0
    try:
        import datetime as dt
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ================================================================ the one entry point

def find(query: str, provider: str | None = None, limit: int = 8) -> list[dict]:
    """Hits from sync folders first, then the APIs for what the folders did not cover. Raises NotSetUp when
    nothing at all is connected for the asked-for provider(s)."""
    local = search_local(query, provider, limit)
    folders = sync_roots(provider)
    apis = [p for p in configured_apis() if (not provider or p == provider)]
    if not folders and not apis:
        raise NotSetUp(provider or "any")
    hits = list(local)
    seen = {h["name"].lower() for h in hits}
    errors = 0
    for p in apis:
        if p in folders and len(hits) >= limit:
            continue
        try:
            for h in search_api(p, query, limit):
                if h["name"].lower() not in seen:
                    seen.add(h["name"].lower())
                    hits.append(h)
        except (urllib.error.URLError, OSError, ValueError, KeyError, NotSetUp):
            errors += 1
    if not hits and errors and errors == len(apis) and not folders:
        raise RuntimeError("couldn't reach " + (NAMES.get(provider or "", "") or "the cloud") + ", check the token in cloud.json")
    return rank(hits, query)[:limit]


def target_of(hit: dict) -> str:
    """What to open: the local path, else the web link."""
    return hit.get("path") or hit.get("url") or ""


def pretty_path(hit: dict) -> str:
    p = hit.get("path") or ""
    if p:
        return p.replace(HOME, "~", 1) if p.startswith(HOME) else p
    return NAMES.get(hit["provider"], hit["provider"]) + " (online)"


SETUP_TEXT = ("Install the Google Drive, OneDrive or Dropbox app so its folder syncs to this PC and I find files "
              "there. For files that are online only, save a token in cloud.json in the Nimbus config folder.")
