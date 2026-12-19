"""Python libraries from PyPI, into a venv Nimbus owns (so the system Python is never touched)."""
from __future__ import annotations

import os

from .. import pyenv, verify
from ..ledger import make_undo
from ..types import Candidate, Outcome, UndoRecord


class PipBackend:
    kind = "pip"
    os = ("linux", "windows")

    def available(self, ctx) -> bool:
        return bool(pyenv.system_python(ctx)) or os.path.exists(pyenv.venv_python(ctx))

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        out = []
        for name in pyenv.candidates_names(query):
            info = pyenv.pypi_info(ctx, name)
            if not info:
                continue
            tier, why = pyenv.tier_for(info)
            i = info["info"]
            out.append(Candidate("pip", i.get("name") or name, title=i.get("name") or name, source="pypi", tier=tier,
                                 why_tier=why, meta={"version": i.get("version", ""), "description": i.get("summary", ""),
                                                     "releases": len(info.get("releases") or {}) or 1,
                                                     "exact": name == query.lower().strip()}))
        return out[:limit]

    def install(self, ctx, cand: Candidate) -> Outcome:
        ok, py = pyenv.ensure_venv(ctx)
        if not ok:
            return Outcome(False, "I need Python to install that, and it is not installed.", detail=py)
        rc, out = ctx.run([py, "-m", "pip", "install", "--disable-pip-version-check", cand.name], timeout=900)
        if rc != 0:
            return Outcome(False, f"Installing {cand.name} failed.", detail=verify.tail(out))
        undo = make_undo("pip", cand.name, ctx.os, [[py, "-m", "pip", "uninstall", "-y", cand.name]],
                         note=f"Python package in {pyenv.venv_dir(ctx)}", title=cand.title or cand.name)
        return Outcome(True, f"Installed the Python package {cand.name}. Use it with {py}.", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        rc, out = ctx.run([pyenv.venv_python(ctx), "-m", "pip", "show", cand.name], timeout=60)
        return rc == 0, out

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=300)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=verify.tail(out))
        return Outcome(True, f"Removed the Python package {undo.name}.")


BACKEND = PipBackend()
