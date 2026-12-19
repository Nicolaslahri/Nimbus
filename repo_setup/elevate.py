"""Admin steps. Nimbus never sees or types a password, never runs sudo.

Linux: `pkexec <package manager> <args>`, whose polkit dialog is the OS asking the user. The command is passed
straight to pkexec: there is no script file, because a file in a user-writable folder could be swapped for another
between "approved" and "run as root". With no polkit agent, the user is shown the command and runs it in their own
terminal, then says done. Windows: a UAC prompt via Start-Process -Verb RunAs on the program itself, again with no
script. Either way the result is checked afterwards, never assumed.

Only package managers run with admin rights, only by their bare name found in the system folders (never a path the
repo could have planted), only with a short list of known options, and only for plain package names."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time

from . import safety
from .model import Step, Tier

WIN = sys.platform.startswith("win")

# never elevated, whoever asks
_FORBIDDEN = (r"sudoers|polkit|\bvisudo\b|\bufw\s+disable|\bsetenforce\b|\bapparmor|NOPASSWD|iptables\s+-F|"
              r"systemctl\s+(disable|mask)\s+(firewalld|ufw|apparmor)|\bpasswd\b|\busermod\b.*-G|\bchmod\s+-R\b|"
              r"\brm\s+-rf?\s+/")
_MANAGERS = {"pacman", "apt", "apt-get", "dnf", "yum", "zypper", "apk", "winget", "choco", "brew", "flatpak", "systemctl"}
_PKG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+._:-]{0,100}$")           # a package name, never a path, URL or option
_PKG_FILE = re.compile(r"\.(?:deb|rpm|apk|msi|exe|msix|zst|xz|tgz|tar|zip)$|\.pkg\.", re.I)
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+._-]{0,100}$")
_OVERRIDE = re.compile(r"^[A-Za-z0-9 ._=:+-]{0,300}$")                # installer switches: no quotes, no ; & | $ ` or paths
# manager -> (sub-commands, plain flags, flags that take one value and how that value must look)
_RULES = {
    "pacman": ({"-S"}, {"--needed", "--noconfirm"}, {}),
    "apt": ({"install", "update"}, {"-y", "--yes", "-qq", "--no-install-recommends"}, {}),
    "apt-get": ({"install", "update"}, {"-y", "--yes", "-qq", "--no-install-recommends"}, {}),
    "dnf": ({"install"}, {"-y", "--assumeyes"}, {}),
    "yum": ({"install"}, {"-y", "--assumeyes"}, {}),
    "zypper": ({"install", "in"}, {"--non-interactive", "-n"}, {}),
    "apk": ({"add"}, {"--no-cache"}, {}),
    "choco": ({"install"}, {"-y", "--yes"}, {}),
    "brew": ({"install"}, set(), {}),
    "flatpak": ({"install"}, {"-y", "--noninteractive", "--system"}, {}),
    "winget": ({"install"}, {"-e", "--exact", "--accept-package-agreements", "--accept-source-agreements", "--silent"},
               {"--id": _ID, "--source": re.compile(r"^winget$"), "--override": _OVERRIDE}),
}
TRUSTED_DIRS = (("/usr/bin", "/usr/sbin", "/bin", "/sbin", "/usr/local/bin", "/usr/local/sbin", "/opt/homebrew/bin") if not WIN else ())


def _manager_name(argv) -> str:
    return os.path.basename(str(argv[0])).lower().removesuffix(".exe") if argv else ""


def refuse_reason(step: Step) -> str:
    """Why an elevated step may never run, or ''. Only package managers and the docker service are allowed."""
    text = step.command_text()
    if step.shell:
        return "an elevated step must be a plain command, not a shell line"
    if not step.argv or safety.argv_ok(step.argv):
        return "an elevated step must be a plain command"
    name = _manager_name(step.argv)
    if name not in _MANAGERS or step.argv[0].lower().removesuffix(".exe") != name:
        return "only package-manager commands run with admin rights, by name"
    if re.search(_FORBIDDEN, text, re.I):
        return "changes system security"
    args = step.argv[1:]
    if name == "systemctl":
        if not (len(step.argv) == 3 and step.argv[1] in ("start", "enable", "restart")
                and step.argv[2].split(".")[0] in ("docker", "podman", "containerd")):
            return "only the container service may be started"
        return ""
    subs, flags, valued = _RULES[name]
    sub, i = None, 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") or (name == "pacman" and a == "-S"):
            if a in subs and sub is None:
                sub = a
            elif a in flags:
                pass
            elif a in valued:
                i += 1
                if i >= len(args) or not valued[a].match(args[i]):
                    return f"{a} has a value that is not allowed"
            else:
                return f"the option {a.split('=')[0]} is not allowed with admin rights"
        elif sub is None and a in subs:
            sub = a
        else:
            if sub is None:
                return "unknown package-manager command"
            if name == "winget":
                return "unexpected winget argument"
            if not _PKG.match(a) or _PKG_FILE.search(a) or "/" in a or "\\" in a or "://" in a:
                return f"{a[:40]} is not a plain package name"
        i += 1
    if sub is None:
        return "unknown package-manager command"
    if sub in ("update",) and any(not x.startswith("-") and x != "update" for x in args):
        return "update takes no packages"
    if name == "winget" and "--id" not in args:
        return "winget installs need a package id"
    if name != "winget" and sub not in ("update",) and not any(not x.startswith("-") and x not in subs for x in args):
        return "no package named"
    return ""


def _packages(argv: list[str]) -> list[str]:
    """The package names an install step names ('' list = not an install, or cannot tell)."""
    name = _manager_name(argv)
    if name == "winget":
        return [argv[argv.index("--id") + 1]] if "--id" in argv and argv.index("--id") + 1 < len(argv) else []
    subs = _RULES.get(name, (set(),))[0]
    args = argv[1:]
    if name == "pacman":
        return [a for a in args if not a.startswith("-")]
    if not any(a in subs for a in args) or "update" in args:
        return []
    return [a for a in args if not a.startswith("-") and a not in subs]


def package_installed(argv: list[str], run=subprocess.run) -> bool | None:
    """Read-only: are all the packages of a pacman/apt/winget install step already here? None = cannot tell."""
    pkgs = _packages(argv) if argv else []
    if not pkgs:
        return None
    name = _manager_name(argv)
    results = []
    for pkg in pkgs:
        cmd = {"pacman": ["pacman", "-Q", pkg], "apt-get": ["dpkg", "-s", pkg], "apt": ["dpkg", "-s", pkg],
               "dnf": ["rpm", "-q", pkg], "winget": ["winget", "list", "--id", pkg, "-e"]}.get(name)
        if not cmd or not shutil.which(cmd[0]):
            return None
        try:
            ok = run(cmd, capture_output=True, timeout=30, stdin=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return None
        if not ok:
            return False  # one missing is enough
        results.append(ok)
    return True


class Elevator:
    """`Services.elevate`: `(ctx, step) -> bool`. True only when the step ran (or the user says they ran it)
    and its own check, if any, still has to pass in the pipeline afterwards."""

    def __init__(self, app_dir_of=None, which=shutil.which, run=subprocess.run, platform_win: bool | None = None,
                 installed=package_installed, wait_s: int = 600, trusted_dirs=None):
        self.app_dir_of = app_dir_of  # kept for callers that pass it; nothing is written to disk any more
        self.which, self.run, self.win = which, run, WIN if platform_win is None else platform_win
        self.installed, self.wait_s = installed, wait_s
        self.trusted = tuple(os.path.normcase(os.path.realpath(d)) for d in (TRUSTED_DIRS if trusted_dirs is None else trusted_dirs))

    def _resolve(self, name: str) -> str | None:
        """The program's absolute path, only when it lives in a system folder (a repo cannot plant a `pacman` there)."""
        found = self.which(name)
        if not found:
            return None
        if self.win:
            return found
        real = os.path.normcase(os.path.realpath(found))
        return real if any(os.path.dirname(real) == d or os.path.dirname(found) == d for d in self.trusted) else None

    def __call__(self, ctx, step: Step) -> bool:
        if why := refuse_reason(step):
            ctx.step(substep=f"Refused: {why}")
            return False
        verdict, why = safety.check(step.command_text(), tainted=True)
        if verdict == safety.DENY:
            ctx.step(substep=f"Refused: {why}")
            return False
        if self.installed(step.argv) is True:  # already there: nothing to ask
            return True
        exe = self._resolve(_manager_name(step.argv))
        if self.win:
            return self._windows(ctx, step, exe or step.argv[0])
        if exe and self.which("pkexec") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            ok = self._pkexec(ctx, step, exe)
            if ok is not None:
                return ok
        return self._handoff(ctx, step)

    # ---- the OS asks for the password, not Nimbus
    def _pkexec(self, ctx, step: Step, exe: str) -> bool | None:
        """True/False once the user answered the OS dialog; None when there is no agent to show it."""
        ctx.step(substep="Waiting for your approval in the system dialog")
        try:
            proc = subprocess.Popen([self.which("pkexec") or "pkexec", exe, *step.argv[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace",
                                    env=safety.scrubbed_env(os.path.expanduser("~")), encoding="utf-8")
        except OSError:
            return None
        deadline = time.monotonic() + self.wait_s
        while proc.poll() is None:
            if ctx.cancel.is_set() or time.monotonic() > deadline:
                proc.terminate()
                return False
            time.sleep(0.2)
        out = (proc.stdout.read() if proc.stdout else "")[-600:]
        if proc.stdout:
            proc.stdout.close()
        for line in out.splitlines()[-8:]:
            ctx.step(log=ctx.redactor(line))
        if proc.returncode == 126:  # dialog dismissed or not authorised: the user said no
            return False
        if proc.returncode == 127 or "No authentication agent" in out or "Error getting authority" in out:
            return None
        return proc.returncode == 0

    def _windows(self, ctx, step: Step, exe: str) -> bool:
        """UAC on the program itself, with the checked arguments: no script file for anyone to swap."""
        ctx.step(substep="Waiting for your approval in the Windows prompt")
        args = ",".join(safety.ps_quote('"' + a + '"' if " " in a else a) for a in step.argv[1:])
        ps = (f"$p = Start-Process -FilePath {safety.ps_quote(exe)} -Verb RunAs -Wait -PassThru"
              + (f" -ArgumentList {args}" if args else "") + "; exit $p.ExitCode")
        try:
            r = self.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         timeout=self.wait_s, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return False
        return r.returncode == 0

    def _handoff(self, ctx, step: Step) -> bool:
        """No dialog available: show the command, the user runs it, says done."""
        cmd = safety.quote(step.argv) if not self.win else " ".join(safety.ps_quote(a) for a in step.argv)
        ans = ctx.interact.ask("elevate", {"step": step.title, "command": step.command_text(),
                                           "run": ("sudo " + cmd) if not self.win else "& " + cmd, "mode": "terminal"},
                               timeout=self.wait_s, cancel=ctx.cancel)
        if not ans:
            return False
        done = self.installed(step.argv)
        return done is not False  # unknown counts as done; the step's own check settles it


def grouped_script(steps: list[Step]) -> str:
    """All elevation steps of a plan as one readable script, for the plan card."""
    lines = ["#!/bin/sh", "set -e"]
    for s in steps:
        lines += [f"# {s.title}", safety.quote(s.argv)]
    return "\n".join(lines) + "\n"
