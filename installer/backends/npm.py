"""Node packages and command-line tools from npm, into a prefix Nimbus owns (no sudo, nothing global)."""
from __future__ import annotations

import os
import urllib.parse

from .. import verify
from ..ledger import make_undo
from ..types import TIER_A, TIER_B, TIER_C, Candidate, Outcome, UndoRecord


def prefix(ctx) -> str:
    return os.path.join(ctx.data_dir(), "npm")


class NpmBackend:
    kind = "npm"
    os = ("linux", "windows")

    def available(self, ctx) -> bool:
        return ctx.have("npm")

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        url = "https://registry.npmjs.org/-/v1/search?size=%d&text=%s" % (limit, urllib.parse.quote(query))
        try:
            data = ctx.http_json(url)
        except Exception:  # noqa: BLE001
            return []
        q = query.lower().strip().replace(" ", "-")
        out = []
        for o in (data or {}).get("objects", [])[:limit]:
            p = o.get("package") or {}
            name = p.get("name")
            if not name:
                continue
            pop = float(((o.get("score") or {}).get("detail") or {}).get("popularity") or 0)
            exact = name.lower() == q
            tier = TIER_A if exact and pop >= 0.2 else TIER_B if pop >= 0.05 else TIER_C
            why = "" if tier != TIER_C else "little-used npm package"
            out.append(Candidate("npm", name, title=name, source="npm", tier=tier, why_tier=why,
                                 meta={"version": p.get("version", ""), "description": p.get("description", ""),
                                       "popularity": pop, "exact": exact}))
        return out

    def install(self, ctx, cand: Candidate) -> Outcome:
        pre = prefix(ctx)
        os.makedirs(pre, exist_ok=True)
        rc, out = ctx.run(["npm", "install", "-g", "--prefix", pre, cand.name], timeout=900)
        if rc != 0:
            return Outcome(False, f"Installing {cand.name} failed.", detail=verify.tail(out))
        bindir = pre if ctx.os == "windows" else os.path.join(pre, "bin")
        undo = make_undo("npm", cand.name, ctx.os, [["npm", "uninstall", "-g", "--prefix", pre, cand.name]],
                         note=f"programs land in {bindir}", title=cand.title or cand.name)
        return Outcome(True, f"Installed {cand.name} with npm. Programs go in {bindir}.", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        rc, out = ctx.run(["npm", "ls", "-g", "--prefix", prefix(ctx), "--depth", "0", cand.name], timeout=60)
        return rc == 0 and cand.name in out, out

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=300)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=verify.tail(out))
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = NpmBackend()
