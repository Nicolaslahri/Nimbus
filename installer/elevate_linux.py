"""Root steps on Linux, without ever touching a password.

Backends ask for root by passing `elevate=True` to `ctx.run`; the runner wraps that in `pkexec`, so polkit
shows the user's own password dialog. Nimbus never reads, stores or types the password.

When no polkit agent is running (a bare Hyprland session, an SSH shell) pkexec would hang or fail, so
`run_root` refuses up front and returns the exact command for the user's own terminal instead; the
backend turns that into `Outcome.needs_terminal`.
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from .types import Ctx, Outcome

# Authentication agents seen on Linux desktops. pgrep -f is matched against the full command line.
AGENT_PATTERN = (
    r"polkit-gnome-authentication-agent|polkit-kde-authentication-agent|polkit-mate-authentication-agent|"
    r"lxqt-policykit-agent|hyprpolkitagent|xfce-polkit|polkit-dumb-agent|lxpolkit|"
    r"ukui-polkit|cosmic-osd|gnome-shell|plasmashell|noctalia|quickshell.*polkit"
)

# pkexec exit codes: 126 = user dismissed the dialog or is not authorised, 127 = could not start the helper.
PKEXEC_DISMISSED = 126
PKEXEC_FAILED = 127

_LOCK_HINTS = ("unable to lock database", "db.lck", "could not lock database")


@dataclass
class RootResult:
    rc: int
    out: str = ""
    needs_terminal: str = ""   # non-empty: nothing ran, show this command for the user to paste
    cancelled: bool = False    # user closed the polkit dialog

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.needs_terminal


def polkit_agent_running(ctx: Ctx) -> bool:
    """True when some polkit authentication agent (or a desktop that embeds one) is up."""
    try:
        rc, _ = ctx.run(["pgrep", "-f", AGENT_PATTERN], timeout=5)
    except Exception:
        return False
    return rc == 0


def can_elevate(ctx: Ctx) -> bool:
    return ctx.have("pkexec") and polkit_agent_running(ctx)


def terminal_command(argv: list[str]) -> str:
    """The command the user can paste in their own terminal. sudo asks for the password there."""
    return "sudo " + shlex.join(argv)


def terminal_command_chain(argvs: list[list[str]]) -> str:
    return " && ".join(terminal_command(a) for a in argvs)


def run_root(ctx: Ctx, argv: list[str], *, timeout: float = 900, env: dict | None = None,
             cwd: str | None = None) -> RootResult:
    """Run one command as root through polkit, or say how the user can do it themselves."""
    if argv and argv[0] in ("sudo", "pkexec", "doas"):
        raise ValueError("pass the bare command; elevation is added by the runner")
    if not can_elevate(ctx):
        return RootResult(-1, "", needs_terminal=terminal_command(argv))
    rc, out = ctx.run(argv, elevate=True, timeout=timeout, env=env, cwd=cwd)
    return RootResult(rc, out, cancelled=rc == PKEXEC_DISMISSED)


def lock_held(out: str) -> bool:
    low = (out or "").lower()
    return any(h in low for h in _LOCK_HINTS)


def tail(text: str, lines: int = 12) -> str:
    return "\n".join((text or "").strip().splitlines()[-lines:])


def failure_outcome(what: str, res: RootResult) -> Outcome:
    """Plain-English Outcome for a root step that did not succeed."""
    if res.needs_terminal:
        return Outcome(False, f"{what} needs your password and no password dialog is available. Run it in a terminal.",
                       needs_terminal=res.needs_terminal)
    if res.cancelled:
        return Outcome(False, f"{what} was cancelled at the password prompt.", detail=tail(res.out))
    if lock_held(res.out):
        return Outcome(False, f"{what} failed: another package manager is running. Try again in a minute.",
                       detail=tail(res.out))
    return Outcome(False, f"{what} failed.", detail=tail(res.out))
