"""winget: the primary Windows source. Search, install, verify and uninstall by package id."""
from __future__ import annotations

import dataclasses
import time

from installer import elevate_win as w
from installer.types import TIER_A, Candidate, Outcome, UndoRecord

_AGREE = ["--accept-source-agreements", "--disable-interactivity"]


class Winget:
    kind = "winget"
    os = ("windows",)
    source = "winget"

    def available(self, ctx) -> bool:
        return ctx.have("winget")

    def _search_argv(self, query: str, limit: int) -> list[str]:
        return ["winget", "search", query, "--source", self.source, "--count", str(max(limit, 1) * 2)] + _AGREE

    def _install_argv(self, ident: str) -> list[str]:
        return (["winget", "install", "--id", ident, "--exact", "--source", self.source, "--silent",
                 "--accept-package-agreements"] + _AGREE)

    def _list_argv(self, ident: str) -> list[str]:
        return ["winget", "list", "--id", ident, "--exact", "--source", self.source] + _AGREE

    def _uninstall_argv(self, ident: str) -> list[str]:
        return ["winget", "uninstall", "--id", ident, "--exact", "--silent"] + _AGREE

    def search(self, ctx, query: str, limit: int = 5) -> list[Candidate]:
        rc, out = ctx.run(self._search_argv(query, limit), timeout=60)
        if w.u32(rc) == w.WINGET_NO_MATCH:
            return []
        rows = w.parse_table(out)
        cands = []
        for r in rows:
            ident = r.get("id", "")
            if not ident or "..." in ident or "…" in ident:
                continue
            name = r.get("name", "") or ident
            cands.append(Candidate(
                kind=self.kind, name=ident, title=name, source=r.get("source") or self.source,
                tier=TIER_A, why_tier=f"{self.source} catalogue entry",
                score=w.match_score(query, name, ident),
                meta={"version": r.get("version", ""), "match": r.get("match", "")}))
        cands.sort(key=lambda c: -c.score)
        return cands[:limit]

    def install(self, ctx, cand: Candidate) -> Outcome:
        title = cand.title or cand.name
        ctx.progress(f"Installing {title} with winget", 0.1)
        # winget raises UAC itself when the package needs it, so no wrapper here.
        rc, out = ctx.run(self._install_argv(cand.name), timeout=1800)
        if not w.winget_ok(rc):
            return Outcome(False, f"Could not install {title}", detail=w.tail(out))
        already = w.u32(rc) in (w.WINGET_ALREADY_INSTALLED, w.WINGET_NO_UPGRADE)
        undo = None
        if not already:  # never queue the removal of something that was there before us
            undo = dataclasses.asdict(UndoRecord(
                kind=self.kind, name=cand.name, os="windows",
                remove_argv=[self._uninstall_argv(cand.name)], elevate=False,
                installed_at=time.time(), note=title))
        note = " (restart needed to finish)" if w.u32(rc) == w.WINGET_REBOOT_REQUIRED else ""
        verb = "Already installed" if already else "Installed"
        return Outcome(True, f"{verb} {title} via winget{note}", undo=undo)

    def verify(self, ctx, cand: Candidate) -> tuple[bool, str]:
        rc, out = ctx.run(self._list_argv(cand.name), timeout=60)
        text = w.clean_output(out)
        if w.u32(rc) == 0 and cand.name.lower() in text.lower():
            return True, "listed by winget"
        return False, w.tail(out) or "winget does not list it"

    def uninstall(self, ctx, undo: UndoRecord) -> Outcome:
        title = undo.note or undo.name
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, timeout=900)
            if w.u32(rc) != 0:
                return Outcome(False, f"Could not remove {title}", detail=w.tail(out))
        return Outcome(True, f"Removed {title}")


BACKEND = Winget()
