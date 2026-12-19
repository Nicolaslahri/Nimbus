"""Rust command line tools from crates.io via `cargo install`. Builds as the user, installs to ~/.cargo/bin."""
from __future__ import annotations

import re
import time
import urllib.parse

from ..elevate_linux import tail
from ..types import TIER_A, TIER_B, TIER_C, Candidate, Ctx, Outcome, UndoRecord

NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


def tier_for(name: str, query: str, downloads: int) -> tuple[str, str]:
    exact = name.lower() == query.lower().strip()
    if exact and downloads >= 100_000:
        return TIER_A, f"well-known crate on crates.io ({downloads:,} downloads)"
    if downloads >= 5_000:
        return TIER_B, f"crates.io crate with {downloads:,} downloads"
    return TIER_C, f"crates.io crate with only {downloads:,} downloads"


class CargoBackend:
    kind = "cargo"
    os = ("linux",)

    def available(self, ctx: Ctx) -> bool:
        return ctx.have("cargo")

    def search(self, ctx: Ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = (query or "").strip()
        if not q:
            return []
        url = f"https://crates.io/api/v1/crates?q={urllib.parse.quote(q)}&per_page={max(limit, 5)}&sort=relevance"
        try:
            data = ctx.http_json(url, timeout=15)
        except Exception:
            return []
        out = []
        ql = q.lower()
        for r in (data or {}).get("crates", []) if isinstance(data, dict) else []:
            name = r.get("name", "")
            if not NAME_OK.match(name):
                continue
            dl = int(r.get("downloads") or 0)
            tier, why = tier_for(name, q, dl)
            nl = name.lower()
            s = 100.0 if nl == ql else 50.0 if nl.startswith(ql) else 25.0 if ql in nl else 8.0
            s += min(dl, 50_000_000) / 5_000_000
            out.append(Candidate(kind="cargo", name=name, title=name, source="crates.io", tier=tier, why_tier=why, score=s,
                                 meta={"version": r.get("max_stable_version") or r.get("max_version", ""),
                                       "downloads": dl, "desc": r.get("description", "")}))
        out.sort(key=lambda c: -c.score)
        return out[:limit]

    def _listed(self, ctx: Ctx, name: str) -> bool:
        rc, out = ctx.run(["cargo", "install", "--list"], timeout=30)
        return rc == 0 and any(l.startswith(f"{name} v") for l in out.splitlines())

    def install(self, ctx: Ctx, cand: Candidate) -> Outcome:
        name = cand.name
        if not NAME_OK.match(name):
            return Outcome(False, f"'{name}' is not a valid crate name.")
        if self._listed(ctx, name):
            return Outcome(True, f"{name} is already installed.")
        ctx.progress(f"Compiling {name} (this can take a few minutes)", 0.2)
        rc, out = ctx.run(["cargo", "install", "--locked", name], timeout=3600)
        if rc != 0:
            # a stale lockfile in the crate breaks --locked; the plain build is the usual fix
            rc, out = ctx.run(["cargo", "install", name], timeout=3600)
        if rc != 0:
            msg = "has no program to install" if "no binaries are available" in out or "there is nothing to install" in out \
                else "failed"
            return Outcome(False, f"Installing {name} with cargo {msg}.", detail=tail(out, 20))
        undo = UndoRecord(kind="cargo", name=name, os="linux", remove_argv=[["cargo", "uninstall", name]],
                          installed_at=time.time(), note="installed to ~/.cargo/bin")
        return Outcome(True, f"Installed {name} with cargo.", detail=tail(out), undo=undo.__dict__)

    def verify(self, ctx: Ctx, cand: Candidate) -> tuple[bool, str]:
        if not self._listed(ctx, cand.name):
            return False, f"cargo does not list {cand.name} after install"
        exe = cand.meta.get("exe") or cand.name
        if ctx.have(exe):
            return True, f"{cand.name} installed and '{exe}' is on PATH"
        return True, f"{cand.name} installed in ~/.cargo/bin (add it to PATH to run it by name)"

    def uninstall(self, ctx: Ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=120)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=tail(out))
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = CargoBackend()
