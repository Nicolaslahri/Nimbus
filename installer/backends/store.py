"""Microsoft Store apps through winget's msstore source. Same flow as winget, other catalogue."""
from __future__ import annotations

from installer.backends.winget import Winget
from installer.types import TIER_A, Candidate


class Store(Winget):
    kind = "store"
    source = "msstore"

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        cands = super().search(ctx, query, limit)
        for c in cands:
            c.kind = self.kind
            c.source = "msstore"
            c.tier = TIER_A
            c.why_tier = "Microsoft Store listing"
        return cands

    def _install_argv(self, ident: str) -> list[str]:
        # Store packages are keyed by 12-character product ids and need their own agreements.
        return super()._install_argv(ident)

    def install(self, ctx, cand: Candidate):
        out = super().install(ctx, cand)
        if out.undo:
            out.undo["kind"] = self.kind
        if out.ok:
            out.summary = out.summary.replace("via winget", "from the Microsoft Store")
        return out


BACKEND = Store()
