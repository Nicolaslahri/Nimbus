"""Chocolatey: community repository (moderated, so tier B). Installs need admin through UAC."""
from __future__ import annotations

import dataclasses
import time

from installer import elevate_win as w
from installer.types import TIER_B, Candidate, Outcome, UndoRecord

_REBOOT = (1641, 3010)


class Choco:
    kind = "choco"
    os = ("windows",)

    def available(self, ctx) -> bool:
        return ctx.have("choco")

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        rc, out = ctx.run(["choco", "search", query, "--limit-output", "--page-size", str(limit * 2)],
                          timeout=90)
        cands = []
        for line in w.clean_output(out).split("\n"):
            if "|" not in line:
                continue
            name, _, version = line.strip().partition("|")
            version = version.split("|")[0]
            if not name or " " in name:
                continue
            cands.append(Candidate(
                kind=self.kind, name=name, title=name, source="chocolatey community",
                tier=TIER_B, why_tier="moderated Chocolatey community package",
                score=w.match_score(query, name) - 0.05,  # winget wins ties
                meta={"version": version}))
        cands.sort(key=lambda c: -c.score)
        return cands[:limit]

    def install(self, ctx, cand: Candidate) -> Outcome:
        title = cand.title or cand.name
        ctx.progress(f"Installing {title} with Chocolatey (Windows will ask to allow it)", 0.1)
        rc, out = ctx.run(["choco", "install", cand.name, "-y", "--no-progress"], elevate=True, timeout=1800)
        if rc != 0 and rc not in _REBOOT:
            return Outcome(False, f"Could not install {title}", detail=w.tail(out))
        undo = dataclasses.asdict(UndoRecord(
            kind=self.kind, name=cand.name, os="windows",
            remove_argv=[["choco", "uninstall", cand.name, "-y", "--no-progress"]], elevate=True,
            installed_at=time.time(), note=title))
        return Outcome(True, f"Installed {title} via Chocolatey" + (" (restart needed)" if rc in _REBOOT else ""),
                       undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        rc, out = ctx.run(["choco", "list", "--local-only", "--exact", cand.name, "--limit-output"], timeout=60)
        for line in w.clean_output(out).split("\n"):
            if line.strip().lower().startswith(cand.name.lower() + "|"):
                return True, "listed by Chocolatey"
        return False, "Chocolatey does not list it"

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        title = undo.note or undo.name
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, elevate=undo.elevate, timeout=900)
            if rc != 0 and rc not in _REBOOT:
                return Outcome(False, f"Could not remove {title}", detail=w.tail(out))
        return Outcome(True, f"Removed {title}")


BACKEND = Choco()
