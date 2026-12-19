"""Find a GitHub repo from words, a URL or owner/name, rank candidates, and clone one shallowly.

Plugs into `Services.resolve` and `Services.clone`:
    resolve(text, settings) -> list[RepoRef]   one entry = pick made (URL, or a clear winner); several = ask the user
    clone(ref, dest)        -> sha

Only api.github.com, github.com, raw.githubusercontent.com and codeload.github.com are contacted.
All HTTP goes through an injectable `http_get`, so tests never touch the network."""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import safety
from .model import RepoRef

API = "https://api.github.com"
ALLOWED_HOSTS = {"api.github.com", "github.com", "raw.githubusercontent.com", "codeload.github.com"}
USER_AGENT = "Nimbus-repo-setup"
TIMEOUT = 15
MAX_CANDIDATES = 5
DOMINANCE = 3.0  # top1 stars >= 3x top2 and a strong name match: auto-pick


class FinderError(Exception):
    """Something the user should hear in plain words."""


class RateLimited(FinderError):
    def __init__(self, reset_epoch: int | None = None):
        self.reset_epoch = reset_epoch
        when = ""
        if reset_epoch:
            when = " until " + time.strftime("%H:%M", time.localtime(reset_epoch))
        super().__init__(f"GitHub is rate limiting me{when}. Add a GitHub token in settings to search more.")


class NotFound(FinderError):
    pass


# ------------------------------------------------------------------ http
_GITHUB_ONLY = None
_OPENER_CACHE = None


def _github_only_cls():
    """The redirect handler class, built on first use: subclassing urllib.request at import time would load it (and
    http.client, ssl) at daemon start, which lazyboot exists to avoid."""
    global _GITHUB_ONLY
    if _GITHUB_ONLY is None:
        class _GitHubOnly(urllib.request.HTTPRedirectHandler):
            """A redirect to any other host is refused, so the token in the headers can never be sent there."""
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                u = urllib.parse.urlparse(newurl)
                if u.scheme != "https" or (u.hostname or "") not in ALLOWED_HOSTS:
                    raise urllib.error.URLError(f"redirect to {u.hostname or 'unknown host'} refused")
                return super().redirect_request(req, fp, code, msg, headers, newurl)
        _GITHUB_ONLY = _GitHubOnly
    return _GITHUB_ONLY


def _opener():
    global _OPENER_CACHE
    if _OPENER_CACHE is None:
        _OPENER_CACHE = urllib.request.build_opener(_github_only_cls())
    return _OPENER_CACHE


def __getattr__(name):  # finder._GitHubOnly stays reachable (tests), built on demand
    if name == "_GitHubOnly":
        return _github_only_cls()
    raise AttributeError(name)


def http_get(url: str, headers: dict, timeout: int = TIMEOUT) -> tuple[int, dict, bytes]:
    """Returns (status, headers, body). Raises FinderError on network failure or a disallowed host."""
    host = urllib.parse.urlparse(url).hostname or ""
    if host not in ALLOWED_HOSTS:
        raise FinderError(f"Refusing to contact {host or 'unknown host'}.")
    req = urllib.request.Request(url, headers=headers)
    try:
        with _opener().open(req, timeout=timeout) as r:  # noqa: S310 - host checked above, and again on every redirect
            return r.status, dict(r.headers), r.read(2_000_000)
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read(100_000) if e.fp else b""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FinderError(f"Could not reach GitHub ({str(getattr(e, 'reason', e))[:80]}).") from e


def _headers(token: str = "") -> dict:
    h = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT, "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def api_json(path: str, token: str = "", get: Callable | None = None):
    """GET <API><path> and parse JSON. 404 -> NotFound, 403/429 rate limit -> RateLimited."""
    status, hdrs, body = (get or http_get)(API + path, _headers(token))
    low = {str(k).lower(): v for k, v in (hdrs or {}).items()}
    if status in (403, 429):
        text = body.decode("utf-8", "replace").lower() if isinstance(body, bytes) else str(body).lower()
        if low.get("x-ratelimit-remaining") == "0" or "rate limit" in text or status == 429:
            reset = low.get("x-ratelimit-reset")
            raise RateLimited(int(reset) if reset and str(reset).isdigit() else None)
        raise FinderError("GitHub refused the request (403).")
    if status == 404:
        raise NotFound(path)
    if status >= 400:
        raise FinderError(f"GitHub answered {status}.")
    try:
        return json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except ValueError as e:
        raise FinderError("GitHub sent something I could not read.") from e


# ------------------------------------------------------------------ parsing the request
_FILLER = {
    "go", "to", "github", "and", "find", "search", "for", "the", "a", "an", "repo", "repository", "please",
    "can", "you", "could", "nimbus", "set", "up", "setup", "install", "clone", "download", "grab", "get", "build", "deploy",
    "on", "my", "pc", "computer", "laptop", "machine", "it", "me", "this", "that", "from", "in", "with", "completely",
    "fully", "then", "run", "of", "i", "want", "need", "like", "some", "called", "named", "by",
    "source", "opensource", "locally", "local", "here", "now", "everything", "all", "and", "just",
}
_URL_RX = re.compile(r"(?:https?://)?(?:www\.)?github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?=$|[/#?\s,;)])", re.I)
_SSH_RX = re.compile(r"git@github\.com:([\w.-]+)/([\w.-]+?)(?:\.git)?(?=$|\s)", re.I)
_SLUG_RX = re.compile(r"^([\w.-]+)/([\w.-]+)$")


def parse_direct(text: str) -> tuple[str, str] | None:
    """(owner, name) if the text names one repo directly: a URL, an ssh remote, or a lone owner/name token."""
    t = text.strip()
    for rx in (_URL_RX, _SSH_RX):
        m = rx.search(t)
        if m:
            return m[1], m[2]
    words = [w for w in re.split(r"\s+", t) if w.lower().strip(".,!?") not in _FILLER]
    if len(words) == 1:
        m = _SLUG_RX.match(words[0].strip(".,!?"))
        if m:
            return m[1], m[2]
    return None


def clean_query(text: str) -> list[str]:
    """Keyword tokens left after dropping the request wording."""
    toks = re.findall(r"[A-Za-z0-9][A-Za-z0-9._+-]*", text)
    out = [t for t in toks if t.lower() not in _FILLER]
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def query_variants(text: str) -> list[str]:
    """Up to 3 GitHub search queries: all words; the words as a repo name; the words as a topic."""
    toks = clean_query(text)
    if not toks:
        return []
    base = " ".join(toks)
    out = [base]
    if len(toks) > 1:
        out.append(f"{'-'.join(toks)} in:name")
        out.append(f"topic:{'-'.join(t.lower() for t in toks)}")
    else:
        out.append(f"{toks[0]} in:name")
    seen, uniq = set(), []
    for q in out:
        if q.lower() not in seen:
            seen.add(q.lower())
            uniq.append(q)
    return uniq[:3]


# ------------------------------------------------------------------ building RepoRefs
def ref_from_api(j: dict) -> RepoRef:
    owner = j.get("owner") or {}
    lic = (j.get("license") or {}).get("spdx_id")
    if lic in ("NOASSERTION", ""):
        lic = None if lic == "" else "NOASSERTION"
    return RepoRef(
        owner=owner.get("login") or str(j.get("full_name", "/")).split("/")[0],
        name=j.get("name", ""),
        url=j.get("html_url") or f"https://github.com/{j.get('full_name', '')}",
        default_branch=j.get("default_branch") or "main",
        stars=int(j.get("stargazers_count") or 0),
        forks=int(j.get("forks_count") or 0),
        license=lic,
        pushed_at=j.get("pushed_at") or "",
        created_at=j.get("created_at") or "",
        archived=bool(j.get("archived")),
        fork=bool(j.get("fork")),
        owner_type=owner.get("type") or "",
        description=j.get("description") or "",
        topics=list(j.get("topics") or []),
        size_kb=int(j.get("size") or 0),
    )


def _age_days(iso: str, now: float | None = None) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, ((now or time.time()) - dt.timestamp()) / 86400)


# ------------------------------------------------------------------ ranking
def name_match(ref: RepoRef, toks: list[str]) -> float:
    """1.0 exact name, 0.7 name contains all words, 0.4 some words in name, 0 otherwise."""
    if not toks:
        return 0.0
    n = _norm(ref.name)
    joined = _norm("".join(toks))
    if n == joined or (len(toks) == 1 and n == _norm(toks[0])):
        return 1.0
    parts = [_norm(t) for t in toks if _norm(t)]
    if parts and all(p in n for p in parts):
        return 0.7
    if parts and any(p in n for p in parts):
        return 0.4
    return 0.0


def score(ref: RepoRef, toks: list[str], now: float | None = None) -> float:
    s = name_match(ref, toks) * 100
    s += math.log10(max(ref.stars, 0) + 1) * 12
    age = _age_days(ref.pushed_at, now)
    if age is not None:
        s += 8 if age < 90 else 4 if age < 365 else 0 if age < 3 * 365 else -6
    if ref.archived:
        s -= 25
    if ref.fork:
        s -= 15
    return s


def rank(cands: list[RepoRef], text: str, now: float | None = None) -> list[RepoRef]:
    """Exact name > popularity (log) > recency; archived and forks sink and are dropped unless they match by name."""
    toks = clean_query(text)
    keep = []
    for c in cands:
        if (c.archived or c.fork) and name_match(c, toks) < 1.0:
            continue
        keep.append(c)
    if not keep:
        keep = list(cands)
    return sorted(keep, key=lambda c: score(c, toks, now), reverse=True)


def choose(ranked: list[RepoRef], text: str) -> list[RepoRef]:
    """One candidate if there is a clear winner, else up to MAX_CANDIDATES for the pick card."""
    if len(ranked) <= 1:
        return ranked[:1]
    toks = clean_query(text)
    top, second = ranked[0], ranked[1]
    strong = name_match(top, toks) >= 0.7
    if strong and top.stars >= DOMINANCE * max(second.stars, 1) and not (top.archived or top.fork):
        return [top]
    return ranked[:MAX_CANDIDATES]


# ------------------------------------------------------------------ lookalikes
def edit_distance(a: str, b: str) -> int:
    a, b = a.lower(), b.lower()
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def find_lookalike(ref: RepoRef, others: list[RepoRef]) -> RepoRef | None:
    """A clearly more popular repo whose name is within 2 edits (or has the same description). For 'did you mean'."""
    best = None
    for o in others:
        if (o.owner.lower(), o.name.lower()) == (ref.owner.lower(), ref.name.lower()):
            continue
        close = edit_distance(o.name, ref.name) <= 2 and len(ref.name) >= 4
        same_desc = bool(ref.description) and ref.description.strip().lower() == o.description.strip().lower()
        if (close or same_desc) and o.stars >= max(ref.stars * 5, ref.stars + 50):
            if best is None or o.stars > best.stars:
                best = o
    return best


# ------------------------------------------------------------------ resolve
def fetch_repo(owner: str, name: str, token: str = "", get: Callable | None = None) -> RepoRef:
    return ref_from_api(api_json(f"/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(name)}", token, get))


def search(text: str, token: str = "", get: Callable | None = None, per_page: int = 8) -> list[RepoRef]:
    """Run up to 3 query variants (the first always) and merge. Stops at the first rate limit with a clear message."""
    seen: dict[str, RepoRef] = {}
    variants = query_variants(text)
    for i, q in enumerate(variants):
        try:
            data = api_json(f"/search/repositories?q={urllib.parse.quote(q)}&sort=stars&order=desc&per_page={per_page}", token, get)
        except RateLimited:
            if seen:
                break  # use what we have; the limit is reported only when we have nothing
            raise
        for item in data.get("items", []):
            r = ref_from_api(item)
            seen.setdefault(f"{r.owner}/{r.name}".lower(), r)
        if i == 0 and len(seen) >= per_page:
            break
    return list(seen.values())


def resolve(text: str, settings=None, *, get: Callable | None = None) -> list[RepoRef]:
    """Services.resolve. URL or owner/name -> that repo only. Words -> search, ranked, auto-pick or a pick list.
    Network and rate-limit problems raise FinderError with a message fit to show the user."""
    token = getattr(settings, "github_token", "") or ""
    direct = parse_direct(text)
    if direct:
        try:
            return [fetch_repo(direct[0], direct[1], token, get)]
        except NotFound:
            return []
    if not clean_query(text):
        return []
    found = search(text, token, get)
    if not found:
        return []
    return choose(rank(found, text), text)


def resolve_safe(text: str, settings=None, *, get: Callable | None = None) -> list[RepoRef]:
    """Like resolve, but a FinderError becomes an empty list (the pipeline then says it found nothing).
    The message is kept in `resolve_safe.last_error` for callers that want to show it."""
    resolve_safe.last_error = ""
    try:
        return resolve(text, settings, get=get)
    except FinderError as e:
        resolve_safe.last_error = str(e)
        return []


resolve_safe.last_error = ""


# ------------------------------------------------------------------ pick card
def _human_age(iso: str, now: float | None = None) -> str:
    d = _age_days(iso, now)
    if d is None:
        return "unknown"
    if d < 1:
        return "today"
    if d < 60:
        return f"{int(d)} days ago"
    if d < 730:
        return f"{int(d // 30)} months ago"
    return f"{int(d // 365)} years ago"


def pick_card(cands: list[RepoRef], now: float | None = None) -> dict:
    """What the disambiguation card shows: one row per candidate. Indexes match the order of `cands`."""
    rows = []
    for i, c in enumerate(cands[:MAX_CANDIDATES]):
        rows.append({
            "index": i,
            "full_name": f"{c.owner}/{c.name}",
            "url": c.url,
            "description": (c.description or "")[:160],
            "stars": c.stars,
            "last_push": _human_age(c.pushed_at, now),
            "license": c.license or "none",
            "archived": c.archived,
            "fork": c.fork,
        })
    return {"candidates": rows}


# ------------------------------------------------------------------ metadata for the trust scan
def fetch_meta(ref: RepoRef, token: str = "", get: Callable | None = None) -> dict:
    """Owner info, latest release assets and the top-level file list. Each part is best effort."""
    meta: dict = {"owner": {}, "release": None, "contents": []}
    o, n = urllib.parse.quote(ref.owner), urllib.parse.quote(ref.name)
    try:
        u = api_json(f"/users/{o}", token, get)
        meta["owner"] = {"type": u.get("type", ""), "created_at": u.get("created_at", "")}
        ref.owner_type = ref.owner_type or u.get("type", "")
        ref.owner_created_at = u.get("created_at", "")
    except FinderError:
        pass
    try:
        r = api_json(f"/repos/{o}/{n}/releases/latest", token, get)
        meta["release"] = {"tag": r.get("tag_name", ""), "assets": [a.get("name", "") for a in r.get("assets", [])]}
    except FinderError:
        pass
    try:
        c = api_json(f"/repos/{o}/{n}/contents/", token, get)
        meta["contents"] = [x.get("name", "") for x in c] if isinstance(c, list) else []
    except FinderError:
        pass
    return meta


# ------------------------------------------------------------------ clone
_OK_URL = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+?(?:\.git)?/?$")


def clone(ref: RepoRef, dest: Path, *, depth: int = 1, allow_local: bool = False, timeout: int = 900) -> str:
    """Services.clone. Shallow `git clone` with hooks off, no submodules, no prompts, no inherited tokens.
    Returns the HEAD sha. A failed clone leaves nothing behind at `dest`."""
    dest = Path(dest)
    url = ref.url or f"https://github.com/{ref.owner}/{ref.name}"
    if not (_OK_URL.match(url) or (allow_local and (url.startswith("file://") or Path(url).exists()))):
        raise FinderError("I only download from github.com over https.")
    if dest.exists() and any(dest.iterdir()):
        raise FinderError(f"{dest} already exists and is not empty.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.version=2", "-c", "core.fsmonitor=false"]
    if allow_local:
        cmd += ["-c", "protocol.file.allow=user"]
    cmd += ["clone", "--no-recurse-submodules", "--quiet"]
    if depth and depth > 0:
        cmd += ["--depth", str(depth)]
    cmd += ["--", url, str(dest)]
    env = safety.scrubbed_env(str(dest.parent), {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "echo", "GIT_CONFIG_NOSYSTEM": "1"})
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env, encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        shutil.rmtree(dest, ignore_errors=True)
        raise FinderError("Download took too long.") from None
    except FileNotFoundError:
        raise FinderError("git is not installed.") from None
    if p.returncode:
        shutil.rmtree(dest, ignore_errors=True)
        raise FinderError((p.stderr.strip().splitlines() or ["git clone failed"])[-1][:200])
    sha = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True,
                         env=env, encoding="utf-8", errors="replace").stdout.strip()
    return sha


def unshallow(dest: Path, timeout: int = 900) -> bool:
    """Fetch full history on request (e.g. a repo that needs tags or `git describe` to build)."""
    env = safety.scrubbed_env(str(Path(dest).parent), {"GIT_TERMINAL_PROMPT": "0"})
    p = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(dest), "fetch", "--unshallow", "--tags", "--quiet"],
                       capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env, encoding="utf-8", errors="replace")
    return p.returncode == 0
