"""Flathub apps through flatpak. Installs per user, so no root and no password."""
from __future__ import annotations

import re
import time
import urllib.parse

from ..elevate_linux import tail
from ..types import TIER_A, TIER_B, Candidate, Ctx, Outcome, UndoRecord

APP_ID = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_-]+)+$")
FLATHUB_REPO = "https://dl.flathub.org/repo/flathub.flatpakrepo"
SEARCH_COLS = "application,name,description,version"
VERIFY_KEY = "flathub::verification::verified"


def parse_search(text: str) -> list[dict]:
    """Tab separated rows from `flatpak search --columns=application,name,description,version`."""
    rows = []
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and APP_ID.match(parts[0].strip()):
            rows.append({"app": parts[0].strip(), "name": parts[1].strip(),
                         "desc": parts[2].strip() if len(parts) > 2 else "",
                         "version": parts[3].strip() if len(parts) > 3 else ""})
    return rows


def is_verified(appstream) -> bool:
    if not isinstance(appstream, dict):
        return False
    meta = appstream.get("metadata") or {}
    v = meta.get(VERIFY_KEY) if isinstance(meta, dict) else None
    return str(v).lower() == "true"


class FlatpakBackend:
    kind = "flatpak"
    os = ("linux",)

    def available(self, ctx: Ctx) -> bool:
        return ctx.have("flatpak")

    def _flathub_configured(self, ctx: Ctx) -> bool:
        rc, out = ctx.run(["flatpak", "remotes", "--columns=name"], timeout=20)
        return rc == 0 and any(l.strip() == "flathub" for l in out.splitlines())

    def _rows(self, ctx: Ctx, q: str) -> list[dict]:
        if self._flathub_configured(ctx):
            rc, out = ctx.run(["flatpak", "search", f"--columns={SEARCH_COLS}", "--", q], timeout=60)
            if rc == 0:
                return parse_search(out)
            return []
        # Flathub not added yet: ask its web API so a fresh machine still finds apps.
        try:
            data = ctx.http_json(f"https://flathub.org/api/v1/apps/search/{urllib.parse.quote(q)}", timeout=15)
        except Exception:
            return []
        rows = []
        for r in data if isinstance(data, list) else []:
            app = r.get("flatpakAppId") or ""
            if APP_ID.match(app):
                rows.append({"app": app, "name": r.get("name", ""), "desc": r.get("summary", ""), "version": ""})
        return rows

    def search(self, ctx: Ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = (query or "").strip()
        if not q:
            return []
        rows = self._rows(ctx, q)
        ql = q.lower()
        cands = []
        for i, r in enumerate(rows):
            nl, al = r["name"].lower(), r["app"].lower()
            s = 100.0 if nl == ql else 55.0 if nl.startswith(ql) else 30.0 if (ql in nl or ql in al) else 10.0
            s -= i * 0.5  # keep flatpak's own relevance order as a tie-break
            cands.append(Candidate(kind="flatpak", name=r["app"], title=r["name"] or r["app"], source="flathub",
                                   tier=TIER_B, why_tier="Flathub app, not verified by its developer", score=s,
                                   meta={"version": r["version"], "desc": r["desc"]}))
        cands.sort(key=lambda c: -c.score)
        top = cands[:limit]
        for c in top[:3]:  # verified badge only for the few that can win
            try:
                if is_verified(ctx.http_json(f"https://flathub.org/api/v2/appstream/{c.name}", timeout=10)):
                    c.tier, c.why_tier = TIER_A, "Flathub app verified by its developer"
                    c.score += 8
                    c.meta["verified"] = True
            except Exception:
                pass
        top.sort(key=lambda c: -c.score)
        return top

    def _info(self, ctx: Ctx, app: str) -> bool:
        rc, _ = ctx.run(["flatpak", "info", "--user", "--", app], timeout=20)
        return rc == 0

    def install(self, ctx: Ctx, cand: Candidate) -> Outcome:
        app = cand.name
        title = cand.title or app
        if not APP_ID.match(app):
            return Outcome(False, f"'{app}' is not a valid Flatpak app id.")
        if self._info(ctx, app):
            return Outcome(True, f"{title} is already installed.")
        ctx.progress(f"Installing {title} from Flathub", 0.1)
        rc, out = ctx.run(["flatpak", "remote-add", "--user", "--if-not-exists", "flathub", FLATHUB_REPO], timeout=60)
        if rc != 0:
            return Outcome(False, "Could not add the Flathub source.", detail=tail(out))
        rc, out = ctx.run(["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", app], timeout=3600)
        if rc != 0:
            return Outcome(False, f"Installing {title} from Flathub failed.", detail=tail(out))
        undo = UndoRecord(kind="flatpak", name=app, os="linux",
                          remove_argv=[["flatpak", "uninstall", "--user", "-y", "--noninteractive", app]],
                          elevate=False, installed_at=time.time(), note=f"installed {title} from Flathub (user)")
        return Outcome(True, f"Installed {title} from Flathub.", detail=tail(out), undo=undo.__dict__)

    def verify(self, ctx: Ctx, cand: Candidate) -> tuple[bool, str]:
        if self._info(ctx, cand.name):
            return True, f"{cand.name} is installed (flatpak info)"
        return False, f"flatpak does not list {cand.name} after install"

    def uninstall(self, ctx: Ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            rc, out = ctx.run(argv, elevate=undo.elevate, timeout=600)
            if rc != 0:
                return Outcome(False, f"Removing {undo.name} failed.", detail=tail(out))
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = FlatpakBackend()
