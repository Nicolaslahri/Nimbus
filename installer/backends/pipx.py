"""Python command-line apps from PyPI through pipx (each in its own isolated environment)."""
from __future__ import annotations

from .. import pyenv, verify
from ..ledger import make_undo
from ..types import Candidate, Outcome, UndoRecord


class PipxBackend:
    kind = "pipx"
    os = ("linux", "windows")

    def available(self, ctx) -> bool:
        return ctx.have("pipx")

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        out = []
        for name in pyenv.candidates_names(query):
            info = pyenv.pypi_info(ctx, name)
            if not info or not pyenv.console_app(info):
                continue  # only things that are programs, not libraries
            tier, why = pyenv.tier_for(info)
            i = info["info"]
            out.append(Candidate("pipx", i.get("name") or name, title=i.get("name") or name, source="pypi",
                                 tier=tier, why_tier=why,
                                 meta={"version": i.get("version", ""), "description": i.get("summary", ""),
                                       "releases": len(info.get("releases") or {}) or 1}))
        return out[:limit]

    def install(self, ctx, cand: Candidate) -> Outcome:
        rc, out = ctx.run(["pipx", "install", cand.name], timeout=900)
        if rc != 0:
            return Outcome(False, f"Installing {cand.name} failed.", detail=verify.tail(out))
        undo = make_undo("pipx", cand.name, ctx.os, [["pipx", "uninstall", cand.name]], title=cand.title or cand.name)
        return Outcome(True, f"Installed {cand.title or cand.name} with pipx.", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        rc, out = ctx.run(["pipx", "list", "--short"], timeout=60)
        names = [ln.split()[0].lower() for ln in out.splitlines() if ln.strip()]
        return rc == 0 and cand.name.lower() in names, out

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        rc, out = ctx.run(["pipx", "uninstall", undo.name], timeout=300)
        return Outcome(rc == 0, f"Removed {undo.name}." if rc == 0 else f"Removing {undo.name} failed.",
                       detail="" if rc == 0 else verify.tail(out))


BACKEND = PipxBackend()
