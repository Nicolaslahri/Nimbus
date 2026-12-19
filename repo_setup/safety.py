"""Command safety and log redaction.

When guard.py (agents/imp-security) is present every command goes through guard.check_run; the checks here
are the floor that holds without it."""
from __future__ import annotations

import os
import re
import shlex

ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"

_DENY = [
    (r"\bsudo\b|\bdoas\b|\bsu\s+-?c?\b", "Nimbus never runs sudo; elevation goes through the OS prompt"),
    (r"(curl|wget)\b[^|;]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", "pipes a download straight into a shell"),
    (r"\brm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(/|~|\$HOME)(\s|$|/\*)", "deletes the system or home folder"),
    (r"chmod\s+-R\s+0?777", "world-writable permissions"),
    (r"--no-sandbox|--trusted-host|--insecure|--no-check-certificate|sslVerify\s*false|NODE_TLS_REJECT_UNAUTHORIZED=0",
     "turns off a security check"),
    (r"\bufw\s+disable|setenforce\s+0|visudo|/etc/sudoers|/etc/polkit", "changes system security"),
    (r"--privileged|--cap-add\s+(ALL|SYS_ADMIN)|/var/run/docker\.sock|--network[= ]host|--pid[= ]host", "container escape risk"),
    (r"\bmkfs\b|\bdd\s+if=|>\s*/dev/sd", "writes to a disk"),
    (r"\b(crontab|systemctl\s+(--user\s+)?enable)\b", "standing background configuration"),
    (r"\.(bashrc|zshrc|profile|bash_profile)\b|config\.fish", "edits a shell startup file"),
]
_CONFIRM = [
    (r"\b(pacman|apt(-get)?|dnf|yum|zypper|winget|choco|scoop|brew)\b", "system package manager"),
    (r"\bpip\s+install\b.*--user|--break-system-packages|\bnpm\s+(i|install)\s+(-g|--global)|\bcargo\s+install\b|\bgo\s+install\b",
     "installs outside the project folder"),
    (r"\bdocker\s+run\b.*(-v|--volume)\s+/(?!tmp)", "mounts a host folder"),
]


def check(text: str, tainted: bool = True) -> tuple[str, str]:
    """-> (ALLOW|CONFIRM|DENY, reason). Uses guard.check_run when it exists."""
    try:
        import guard  # type: ignore
        verdict = guard.check_run(text, tainted=tainted)
        v = str(getattr(verdict, "value", verdict)).lower()
        if v in (DENY, CONFIRM):
            return v, "guard"
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 - a broken guard must not become a free pass
        return DENY, "guard failed"
    for rx, why in _DENY:
        if re.search(rx, text, re.I):
            return DENY, why
    for rx, why in _CONFIRM:
        if re.search(rx, text, re.I):
            return CONFIRM, why
    return ALLOW, ""


def argv_ok(argv: list[str]) -> str:
    """Reason an argv is unusable, or ''."""
    if not argv or not all(isinstance(a, str) and a and "\x00" not in a for a in argv):
        return "empty or malformed argv"
    return ""


def inside(root, path) -> bool:
    root, path = os.path.realpath(root), os.path.realpath(path)
    return path == root or path.startswith(root + os.sep)


_SECRET_PATTERNS = [
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}", r"sk-[A-Za-z0-9_-]{20,}", r"AKIA[0-9A-Z]{16}",
    r"xox[abp]-[A-Za-z0-9-]{10,}", r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}",
    r"(?i:authorization:\s*bearer|bearer)\s+[A-Za-z0-9._~+/=-]{16,}",
    r"(?i:\b(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*\S{6,})",
]
_SECRET_RX = re.compile("|".join(f"(?:{p})" for p in _SECRET_PATTERNS))


class Redactor:
    """Masks pattern matches and every literal secret value registered for this run."""
    def __init__(self):
        self.values: set[str] = set()

    def add(self, value: str) -> None:
        if value and len(value) >= 4:
            self.values.add(value)

    def __call__(self, text: str) -> str:
        for v in sorted(self.values, key=len, reverse=True):
            text = text.replace(v, "***")
        return _SECRET_RX.sub("***", text)


KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "COMSPEC", "PATHEXT",
            "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")


def scrubbed_env(home: str, extra: dict | None = None) -> dict:
    """PATH and locale only, a project-local HOME, no inherited tokens (GITHUB_TOKEN, AWS_*, SSH_AUTH_SOCK...)."""
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    env["HOME"] = home
    env["USERPROFILE"] = home
    env.update({str(k): str(v) for k, v in (extra or {}).items()})
    return env


def quote(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)
