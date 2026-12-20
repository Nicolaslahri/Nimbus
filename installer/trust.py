"""Trust tiers. A and B never ask; C asks once and says why. The installer only builds the Action;
safety.risk.classify decides. `tier_of` can only lower what the backend said, never raise it."""
from __future__ import annotations

import os
import re
import time

from .types import TIER_A, TIER_B, TIER_C, Candidate

_ORDER = {TIER_A: 0, TIER_B: 1, TIER_C: 2}

AUR_MIN_VOTES = 50
AUR_MAX_STALE_DAYS = 365
# Packages whose removal can break the OS itself: never part of a tidy "undo" without a real ask (policy handles it).
OS_CRITICAL = {"linux", "linux-lts", "linux-zen", "glibc", "systemd", "bash", "coreutils", "pacman", "grub", "hyprland",
               "sddm", "gdm", "networkmanager", "base", "filesystem", "openssl", "sudo", "polkit"}


def worse(a: str, b: str) -> str:
    return a if _ORDER.get(a, 2) >= _ORDER.get(b, 2) else b


def tier_of(c: Candidate, now: float | None = None) -> tuple[str, str]:
    """(tier, why). `why` is one short reason, shown on the confirm card when the tier is C."""
    now = now or time.time()
    tier, why = c.tier or TIER_A, c.why_tier or ""
    m = c.meta or {}
    k = c.kind
    if k == "aur":
        votes = int(m.get("votes") or 0)
        stale = (now - float(m.get("last_modified") or now)) / 86400
        if votes < AUR_MIN_VOTES:
            return TIER_C, f"AUR package with only {votes} votes"
        if stale > AUR_MAX_STALE_DAYS:
            return TIER_C, "AUR package not updated in over a year"
        if m.get("out_of_date") and stale > 180:
            return TIER_C, "AUR package flagged out of date"
        return worse(tier, TIER_B), why
    if k == "appimage":
        if not m.get("sha256") or not m.get("vendor"):
            return TIER_C, "unsigned AppImage from a source with no published checksum"
    if k in ("msi",) and not m.get("signed"):
        return TIER_C, "installer without a valid publisher signature"
    if k == "github-repo":
        if not m.get("exact") and int(m.get("stars") or 0) < 100:
            return TIER_C, f"GitHub repository with only {int(m.get('stars') or 0)} stars"
        return worse(tier, TIER_B), why
    if k in ("pip", "pipx"):
        if int(m.get("releases") or 0) < 2:
            return TIER_C, "brand-new PyPI package with a single release"
    if k == "npm" and m.get("popularity") is not None and float(m["popularity"]) < 0.02 and not m.get("exact"):
        return TIER_C, "little-used npm package"
    if k == "vscode-ext" and int(m.get("downloads") or 0) < 1000 and not m.get("verified"):
        return TIER_C, "extension with almost no downloads and no verified publisher"
    if m.get("curl_sh") or m.get("unsigned"):
        return TIER_C, why or "installer script from an unverified source"
    return tier, why


def apply(c: Candidate) -> Candidate:
    c.tier, c.why_tier = tier_of(c)
    return c


def os_critical(name: str) -> bool:
    return re.sub(r"[^a-z0-9-]", "", name.lower()) in OS_CRITICAL


_PKG = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._+-]*")


def elevated_remove_ok(kind: str, name: str, argvs: list[list[str]]) -> bool:
    """installed.json sits in a folder any program of the user can write, and an undo with elevate=True runs its
    remove_argv through pkexec or UAC. So an elevated undo only runs when it still has the exact shape its backend
    writes; anything else (a planted `sh -c ...`) is refused instead of being handed administrator rights."""
    if not argvs or not all(isinstance(a, list) and a and all(isinstance(x, str) for x in a) for a in argvs):
        return False
    for a in argvs:
        if kind in ("pacman", "aur"):
            ok = len(a) >= 3 and a[0] == "pacman" and re.fullmatch(r"-R[sn]*", a[1]) and all(x in ("--noconfirm", "--") or _PKG.fullmatch(x) for x in a[2:])
        elif kind == "choco":
            ok = a == ["choco", "uninstall", name, "-y", "--no-progress"] and bool(_PKG.fullmatch(name))
        elif kind == "flatpak":
            ok = (a[:2] == ["flatpak", "uninstall"] and a[-1] == name and bool(_PKG.fullmatch(name))
                  and set(a[2:-1]) <= {"--user", "--system", "-y", "--noninteractive"})
        elif kind == "msi":
            import ntpath
            exe = ntpath.normcase(ntpath.normpath(a[0]))
            roots = [ntpath.normcase(os.environ.get(v, "")) for v in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData", "SystemRoot")]
            ok = ntpath.basename(exe) in ("msiexec", "msiexec.exe") or any(r and exe.startswith(r.rstrip("\\") + "\\") for r in roots)
        else:
            ok = False
        if not ok:
            return False
    return True
