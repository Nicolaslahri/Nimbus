"""Fan out backend.search() over the backends that fit this OS and this request, in parallel."""
from __future__ import annotations

import concurrent.futures as cf
import sys

from . import trust
from .types import Candidate

APP_KINDS = {"pacman", "aur", "flatpak", "appimage", "cargo", "pipx",
             "winget", "scoop", "choco", "msi", "store"}
HINT_KINDS = {
    "": APP_KINDS,
    "app": APP_KINDS,
    "chrome-ext": {"chrome-ext"},
    "vscode-ext": {"vscode-ext"},
    "font": {"font"},
    "python": {"pip", "pipx"},
    "node": {"npm"},
    "repo": {"github-repo"},
    "adobe-ext": {"adobe-ext"},
}


def eligible(backends: list, ctx, hint: str = "") -> list:
    want = HINT_KINDS.get(hint, APP_KINDS)
    out = []
    for b in backends:
        if b.kind not in want or ctx.os not in b.os:
            continue
        try:
            if b.available(ctx):
                out.append(b)
        except Exception:  # noqa: BLE001
            print(f"installer: {b.kind}.available failed", file=sys.stderr)
    return out


def search_all(ctx, backends: list, queries: list[str], limit: int = 5, timeout: float = 30) -> list[Candidate]:
    """Run every (backend, query) search at once. A slow or broken backend costs only itself."""
    jobs = [(b, q) for b in backends for q in queries[:4] if q]
    found: list[Candidate] = []
    if not jobs:
        return found
    ex = cf.ThreadPoolExecutor(max_workers=min(8, len(jobs)))
    futs = {ex.submit(b.search, ctx, q, limit): (b, q) for b, q in jobs}
    try:
        for f in cf.as_completed(futs, timeout=timeout):
            try:
                found.extend(f.result() or [])
            except Exception as e:  # noqa: BLE001
                print(f"installer: {futs[f][0].kind} search failed: {e}", file=sys.stderr)
    except cf.TimeoutError:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    seen, out = set(), []
    for c in found:
        key = (c.kind, c.name)
        if key in seen:
            continue
        seen.add(key)
        out.append(trust.apply(c))
    return out
