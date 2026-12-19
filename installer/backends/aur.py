"""AUR packages. Votes and maintenance decide the trust tier; the build runs as the user, never as root.

Flow: git clone the AUR repo into the nimbus data dir, resolve dependencies (repo ones via pacman as
root through polkit), `makepkg` as the user, then `pacman -U` the result through polkit.
"""
from __future__ import annotations

import re
import time
import urllib.parse

from ..elevate_linux import failure_outcome, run_root, tail
from ..types import TIER_B, TIER_C, Candidate, Ctx, Outcome, UndoRecord

RPC = "https://aur.archlinux.org/rpc/v5"
NAME_OK = re.compile(r"^[a-z0-9][a-z0-9@._+-]*$")
MIN_VOTES = 50
MAX_AGE = 365 * 86400
_now = time.time  # tests replace this


def tier_for(votes: int, last_modified: float, out_of_date, maintainer, now: float | None = None) -> tuple[str, str]:
    """Tier B needs >= 50 votes, a maintainer, not flagged out of date, touched within a year."""
    now = _now() if now is None else now
    if not maintainer:
        return TIER_C, "orphaned AUR package with no maintainer"
    if votes < MIN_VOTES:
        return TIER_C, f"AUR package with only {votes} votes"
    if out_of_date:
        return TIER_C, "AUR package flagged out of date"
    if now - float(last_modified or 0) > MAX_AGE:
        return TIER_C, "AUR package not updated in over a year"
    return TIER_B, f"AUR package with {votes} votes, maintained"


def parse_deps(srcinfo: str) -> list[str]:
    """depends, makedepends and checkdepends lines of .SRCINFO, de-duplicated, keeping order."""
    seen, out = set(), []
    for line in (srcinfo or "").splitlines():
        m = re.match(r"^\s*(?:make|check)?depends(?:_\w+)?\s*=\s*(\S.*)$", line)
        if m:
            d = m.group(1).strip()
            if d not in seen:
                seen.add(d)
                out.append(d)
    return out


def _dep_name(dep: str) -> str:
    return re.split(r"[<>=:]", dep, maxsplit=1)[0].strip()


class AurBackend:
    kind = "aur"
    os = ("linux",)

    def available(self, ctx: Ctx) -> bool:
        return ctx.have("pacman") and ctx.have("git") and ctx.have("makepkg")

    def search(self, ctx: Ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = (query or "").strip()
        if not q:
            return []
        url = f"{RPC}/search/{urllib.parse.quote(q)}?by=name-desc"
        try:
            data = ctx.http_json(url, timeout=15)
        except Exception:
            return []
        results = (data or {}).get("results") if isinstance(data, dict) else None
        cands: list[Candidate] = []
        ql = q.lower()
        for r in results or []:
            name = r.get("Name", "")
            if not NAME_OK.match(name):
                continue
            votes = int(r.get("NumVotes") or 0)
            tier, why = tier_for(votes, r.get("LastModified") or 0, r.get("OutOfDate"), r.get("Maintainer"))
            nl = name.lower()
            s = 100.0 if nl == ql else 60.0 if nl.startswith(ql) else 30.0 if ql in nl else 10.0
            s += min(votes, 2000) / 100.0 + float(r.get("Popularity") or 0)
            if re.search(r"-(git|svn|hg|nightly)$", nl):
                s -= 15
            cands.append(Candidate(
                kind="aur", name=name, title=name, source="aur", tier=tier, why_tier=why, score=s,
                meta={"version": r.get("Version", ""), "votes": votes, "popularity": r.get("Popularity", 0),
                      "maintainer": r.get("Maintainer"), "last_modified": r.get("LastModified"),
                      "desc": r.get("Description", "")},
            ))
        cands.sort(key=lambda c: -c.score)
        return cands[:limit]

    def _installed(self, ctx: Ctx, name: str) -> bool:
        rc, _ = ctx.run(["pacman", "-Qq", "--", name], timeout=15)
        return rc == 0

    def install(self, ctx: Ctx, cand: Candidate) -> Outcome:
        name = cand.name
        if not NAME_OK.match(name):
            return Outcome(False, f"'{name}' is not a valid AUR package name.")
        title = cand.title or name
        if self._installed(ctx, name):
            return Outcome(True, f"{title} is already installed.")
        base = ctx.data_dir().rstrip("/") + "/aur"
        work = f"{base}/{name}"
        ctx.run(["mkdir", "-p", base], timeout=10)
        ctx.progress(f"Fetching {title} from the AUR", 0.1)
        rc, out = ctx.run(["test", "-d", work + "/.git"], timeout=10)
        if rc == 0:
            rc, out = ctx.run(["git", "-C", work, "pull", "--ff-only"], timeout=120)
        else:
            ctx.run(["rm", "-rf", work], timeout=30)  # stale half clone inside our own dir
            rc, out = ctx.run(["git", "clone", "--depth", "1", f"https://aur.archlinux.org/{name}.git", work], timeout=180)
        if rc != 0:
            return Outcome(False, f"Could not fetch {title} from the AUR.", detail=tail(out))

        rc, srcinfo = ctx.run(["makepkg", "--printsrcinfo"], cwd=work, timeout=60)
        if rc != 0:
            return Outcome(False, f"The {title} package recipe is broken.", detail=tail(srcinfo))
        deps = parse_deps(srcinfo)
        if deps:
            rc, missing_out = ctx.run(["pacman", "-T", *deps], timeout=60)
            missing = [m.strip() for m in missing_out.splitlines() if m.strip()] if rc != 0 else []
            if missing:
                ctx.progress(f"Installing build requirements for {title}", 0.3)
                res = run_root(ctx, ["pacman", "-S", "--needed", "--noconfirm", "--asdeps", "--", *missing], timeout=1800)
                if not res.ok:
                    # AUR-only dependencies are the usual cause; say so instead of dumping pacman's text.
                    if not res.needs_terminal and not res.cancelled and "target not found" in res.out:
                        return Outcome(False, f"{title} needs other AUR packages ({', '.join(_dep_name(m) for m in missing[:4])}) that are not in the official repos.", detail=tail(res.out))
                    return failure_outcome(f"Installing requirements for {title}", res)

        ctx.progress(f"Building {title} (this can take a while)", 0.5)
        rc, out = ctx.run(["makepkg", "--noconfirm", "--needed", "-f", "--cleanbuild"], cwd=work, timeout=3600)
        if rc != 0:
            return Outcome(False, f"Building {title} failed.", detail=tail(out, 20))
        rc, listing = ctx.run(["makepkg", "--packagelist"], cwd=work, timeout=60)
        pkgs = [p.strip() for p in listing.splitlines()
                if re.search(r"\.pkg\.tar\.\w+$", p.strip()) and "-debug-" not in p]
        if rc != 0 or not pkgs:
            return Outcome(False, f"Building {title} produced no package.", detail=tail(listing))
        ctx.progress(f"Installing {title}", 0.85)
        res = run_root(ctx, ["pacman", "-U", "--noconfirm", "--needed", "--", *pkgs], timeout=900)
        if not res.ok:
            return failure_outcome(f"Installing {title}", res)
        undo = UndoRecord(kind="aur", name=name, os="linux", remove_argv=[["pacman", "-Rs", "--noconfirm", "--", name]],
                          elevate=True, installed_at=time.time(), note=f"built {title} from the AUR")
        return Outcome(True, f"Installed {title} from the AUR.", detail=tail(res.out), undo=undo.__dict__)

    def verify(self, ctx: Ctx, cand: Candidate) -> tuple[bool, str]:
        if not self._installed(ctx, cand.name):
            return False, f"pacman does not list {cand.name} after the AUR build"
        exe = cand.meta.get("exe") or cand.name
        return True, f"{cand.name} installed" + (f" and '{exe}' is on PATH" if ctx.have(exe) else "")

    def uninstall(self, ctx: Ctx, undo: UndoRecord) -> Outcome:
        for argv in undo.remove_argv:
            if len(argv) < 3 or argv[0] != "pacman" or not re.fullmatch(r"-R[sn]*", argv[1]):
                return Outcome(False, "That removal record is not a plain package removal, so I did not run it as administrator.")
            res = run_root(ctx, argv, timeout=900)
            if not res.ok:
                return failure_outcome(f"Removing {undo.name}", res)
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = AurBackend()
