"""Frozen contract for the universal installer. Do not edit without telling the other builders.

Everything here is plain data so backends, resolver, daemon wiring and tests can be written in
parallel. No I/O happens in this file.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Protocol

# Trust tiers. A and B never ask. C asks exactly once and must say why.
TIER_A = "A"  # official repo, Flathub verified, winget/msstore, PyPI/npm exact well-known name, vendor-signed
TIER_B = "B"  # AUR with enough votes, a GitHub repo, a reputable third-party index entry
TIER_C = "C"  # unknown source, curl|sh, AUR with few votes, unsigned installer, root step from untrusted source

KINDS = (
    "pacman", "aur", "flatpak", "appimage", "pip", "pipx", "npm", "cargo",
    "winget", "scoop", "choco", "msi", "store",
    "chrome-ext", "vscode-ext", "font", "adobe-ext", "github-repo",
)


@dataclass
class Candidate:
    kind: str                 # one of KINDS
    name: str                 # id the backend installs (pkg name, flatpak app id, extension id, repo owner/name)
    title: str = ""           # human name for the bar ("OBS Studio")
    source: str = ""          # where it comes from ("extra", "flathub", "aur", "pypi", "github.com/x/y")
    tier: str = TIER_A
    why_tier: str = ""        # one short reason, shown on the single confirm card for tier C
    score: float = 0.0        # resolver ranking, higher is better
    meta: dict = field(default_factory=dict)  # backend-specific (version, votes, url, sha256, size)


@dataclass
class Outcome:
    ok: bool
    summary: str              # one plain sentence for the bar ("Installed OBS Studio")
    detail: str = ""          # log tail on failure
    undo: dict | None = None  # ledger entry; see UndoRecord
    needs_terminal: str = ""  # exact command when no polkit agent exists; empty normally


@dataclass
class UndoRecord:
    kind: str
    name: str
    os: str                   # "linux" | "windows"
    remove_argv: list[list[str]]  # commands that undo it, in order
    elevate: bool = False
    installed_at: float = 0.0
    note: str = ""


class Ctx(Protocol):
    """Injected by the resolver's runner. Backends never call subprocess directly."""
    os: str                                       # "linux" | "windows"
    def run(self, argv: list[str], *, elevate: bool = False, timeout: float = 600,
            env: dict | None = None, cwd: str | None = None) -> tuple[int, str]: ...
    def have(self, exe: str) -> bool: ...
    def progress(self, text: str, frac: float | None = None) -> None: ...  # -> "install_progress" event
    def http_json(self, url: str, *, timeout: float = 15) -> object: ...
    def download(self, url: str, dest: str, *, sha256: str = "") -> str: ...
    def data_dir(self) -> str: ...                # nimbus-owned dir for venvs, appimages, fonts staging
    def bridge(self) -> object | None: ...        # Chrome bridge (agents/extension) or None


class Backend(Protocol):
    kind: str
    os: tuple[str, ...]                           # ("linux",), ("windows",), or both
    def available(self, ctx: Ctx) -> bool: ...    # tool present / usable now
    def search(self, ctx: Ctx, query: str, limit: int = 5) -> list[Candidate]: ...  # never installs
    def install(self, ctx: Ctx, cand: Candidate) -> Outcome: ...
    def verify(self, ctx: Ctx, cand: Candidate) -> tuple[bool, str]: ...
    def uninstall(self, ctx: Ctx, undo: UndoRecord) -> Outcome: ...


# Tests build a FakeCtx; the helper lives in installer/testing.py (resolver owns it).
ProgressFn = Callable[[str, float | None], None]
