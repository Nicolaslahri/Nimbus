"""Official Arch repositories through pacman. Root step goes through pkexec (see elevate_linux)."""
from __future__ import annotations

import re
import time

from ..elevate_linux import failure_outcome, run_root, tail
from ..types import TIER_A, TIER_B, Backend, Candidate, Ctx, Outcome, UndoRecord

OFFICIAL_REPOS = {
    "core", "extra", "multilib", "core-testing", "extra-testing", "multilib-testing",
    "testing", "community", "kde-unstable", "gnome-unstable",
}
NAME_OK = re.compile(r"^[a-z0-9][a-z0-9@._+-]*$")
# Removing these would break the machine; the policy layer also asks, this is the last line of defence.
CRITICAL = {
    "linux", "linux-lts", "linux-zen", "linux-hardened", "linux-cachyos", "glibc", "systemd", "pacman", "bash",
    "filesystem", "base", "coreutils", "grub", "systemd-boot", "limine", "refind", "hyprland", "sddm", "gdm",
    "cachyos-keyring", "archlinux-keyring", "mkinitcpio", "util-linux", "openssl", "gcc-libs",
}
_HEAD = re.compile(r"^(?P<repo>[^\s/]+)/(?P<name>\S+)\s+(?P<ver>\S+)(?P<rest>.*)$")


def parse_ss(text: str) -> list[dict]:
    """Parse `pacman -Ss` output into dicts: repo, name, version, desc, installed."""
    rows: list[dict] = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        if line[0] not in " \t":
            m = _HEAD.match(line)
            if not m:
                continue
            rows.append({"repo": m["repo"], "name": m["name"], "version": m["ver"], "desc": "",
                         "installed": "[installed" in m["rest"]})
        elif rows:
            rows[-1]["desc"] = (rows[-1]["desc"] + " " + line.strip()).strip()
    return rows


def _score(name: str, desc: str, q: str) -> float:
    ql = q.lower().strip()
    nl = name.lower()
    toks = [t for t in re.split(r"\s+", ql) if t]
    s = 10.0
    if nl == ql or nl == ql.replace(" ", "-"):
        s = 100.0
    elif nl.startswith(ql) or nl.startswith(ql.replace(" ", "-")):
        s = 60.0
    elif ql and ql in nl:
        s = 40.0
    elif toks and all(t in nl for t in toks):
        s = 35.0
    elif toks and all(t in (nl + " " + desc.lower()) for t in toks):
        s = 20.0
    # plain package beats -git/-bin/-docs/-debug style variants
    if re.search(r"-(git|svn|hg|bin|nightly|docs?|debug|devel|dev|doc|lib|libs)$", nl):
        s -= 15
    return s


class PacmanBackend:
    kind = "pacman"
    os = ("linux",)

    def available(self, ctx: Ctx) -> bool:
        return ctx.have("pacman")

    def search(self, ctx: Ctx, query: str, limit: int = 5) -> list[Candidate]:
        q = (query or "").strip()
        if not q:
            return []
        rc, out = ctx.run(["pacman", "-Ss", "--color", "never", "--", *q.split()], timeout=60)
        if rc != 0:
            return []
        cands: list[Candidate] = []
        for r in parse_ss(out):
            if not NAME_OK.match(r["name"]):
                continue
            official = r["repo"] in OFFICIAL_REPOS
            c = Candidate(
                kind="pacman", name=r["name"], title=r["name"], source=r["repo"],
                tier=TIER_A if official else TIER_B,
                why_tier="official Arch repository" if official else f"third-party repository '{r['repo']}' you already enabled",
                score=_score(r["name"], r["desc"], q) + (5 if official else 0),
                meta={"version": r["version"], "desc": r["desc"], "installed": r["installed"], "repo": r["repo"]},
            )
            cands.append(c)
        cands.sort(key=lambda c: -c.score)
        return cands[:limit]

    def _installed(self, ctx: Ctx, name: str) -> bool:
        rc, _ = ctx.run(["pacman", "-Qq", "--", name], timeout=15)
        return rc == 0

    def install(self, ctx: Ctx, cand: Candidate) -> Outcome:
        name = cand.name
        if not NAME_OK.match(name):
            return Outcome(False, f"'{name}' is not a valid package name.")
        title = cand.title or name
        if self._installed(ctx, name):
            return Outcome(True, f"{title} is already installed.")
        ctx.progress(f"Installing {title} from {cand.source or 'pacman'}", 0.1)
        res = run_root(ctx, ["pacman", "-S", "--needed", "--noconfirm", "--", name], timeout=1800)
        if not res.ok:
            return failure_outcome(f"Installing {title}", res)
        undo = UndoRecord(kind="pacman", name=name, os="linux", remove_argv=[["pacman", "-Rs", "--noconfirm", "--", name]],
                          elevate=True, installed_at=time.time(), note=f"installed {title} from {cand.source}")
        return Outcome(True, f"Installed {title} from {cand.source or 'pacman'}.", detail=tail(res.out),
                       undo=undo.__dict__)

    def verify(self, ctx: Ctx, cand: Candidate) -> tuple[bool, str]:
        if not self._installed(ctx, cand.name):
            return False, f"pacman does not list {cand.name} after install"
        exe = cand.meta.get("exe") or cand.name
        if ctx.have(exe):
            return True, f"{cand.name} installed and '{exe}' is on PATH"
        return True, f"{cand.name} installed"

    def uninstall(self, ctx: Ctx, undo: UndoRecord) -> Outcome:
        if undo.name in CRITICAL:
            return Outcome(False, f"{undo.name} is needed to boot or log in, so it was not removed.")
        for argv in undo.remove_argv:
            if len(argv) < 3 or argv[0] != "pacman" or not re.fullmatch(r"-R[sn]*", argv[1]):
                return Outcome(False, "That removal record is not a plain package removal, so I did not run it as administrator.")
            res = run_root(ctx, argv, timeout=900)
            if not res.ok:
                return failure_outcome(f"Removing {undo.name}", res)
        return Outcome(True, f"Removed {undo.name}.")


BACKEND = PacmanBackend()
