"""Command safety and log redaction.

When guard.py (agents/imp-security) is present every command goes through guard.check_run; the checks here
are the floor that holds without it."""
from __future__ import annotations

import json
import os
import re
import shlex
import urllib.parse

ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"

_DL = r"(?:curl|wget|fetch|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)"
_INTERP = (r"(?:(?:ba|z|da|k|fi|c|tc)?sh|python[\d.]*|perl|ruby|node|php|lua|pwsh|powershell(?:\.exe)?|iex|Invoke-Expression|cmd(?:\.exe)?)")
_DENY = [
    (r"\bsudo\b|\bdoas\b|\bpkexec\b|\brun0\b|\bgsudo\b|\brunas\b|(?<![\w./-])su(?![\w.-])|-Verb\s+RunAs",
     "Nimbus never runs sudo or elevates by itself; elevation goes through the OS prompt"),
    (rf"\b{_DL}\b[^\n]*?\|\s*(?:sudo\s+(?:-\S+\s+)*)?{_INTERP}\b", "pipes a download straight into a shell or interpreter"),
    (rf"{_INTERP}\s+(?:-\S+\s+)*[\"']?(?:\$\(|<\()\s*{_DL}\b|\b(?:eval|source)\s+[\"']?\$\(\s*{_DL}\b|\.\s+<\(\s*{_DL}\b",
     "runs a script it downloads on the fly"),
    (r"\b(?:iex|Invoke-Expression)\b[^\n]*(?:DownloadString|DownloadFile|WebClient|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)",
     "runs a downloaded PowerShell script"),
    (rf"\b{_DL}\b[^\n]*(?:&&|;|\|\|)\s*(?:chmod\s+\S+\s+\S+\s*(?:&&|;)\s*)?(?:\./|(?:ba|z|da)?sh\s|source\s|\.\s+/?\w)",
     "downloads a script and runs it straight away"),
    (r"-EncodedCommand\b|\s-enc(?:odedcommand)?\s+[A-Za-z0-9+/=]{12,}", "runs an encoded command"),
    (r"\brm\s+(?:-[a-z-]*\s+)*-[a-z]*r[a-z]*\s+(?:-[a-z-]*\s+)*(/|~|\$HOME|\$\{HOME\})(\s|$|/\*|/?\.?\*)",
     "deletes the system or home folder"),
    (r"\b(?:Remove-Item|rd|rmdir|del|erase)\b[^\n]*(?:-Recurse|/s)[^\n]*(?:\b[A-Za-z]:\\?(?:\s|$|\*)|\$env:(?:USERPROFILE|SystemRoot|windir)|%(?:USERPROFILE|SystemRoot|windir)%|~)",
     "deletes the system or home folder"),
    (r"\bformat\s+[A-Za-z]:|\bvssadmin\b|\bbcdedit\b|\bcipher\s+/w", "destroys system data"),
    (r"chmod\s+-R\s+0?777|chmod\s+(?:-R\s+)?[ugoa]*\+s\b|chown\s+-R\s+root", "world-writable or setuid permissions"),
    (r"--no-sandbox|--trusted-host|--insecure\b|--no-check-certificate|--no-verify-ssl|--ignore-certificate-errors|"
     r"ssl[_-]?verify\W{0,3}(?:false|0|off|no)|strict-ssl\W{0,3}false|NODE_TLS_REJECT_UNAUTHORIZED\W{0,3}0|GIT_SSL_NO_VERIFY|"
     r"PYTHONHTTPSVERIFY\W{0,3}0|SkipCertificateCheck|ServerCertificateValidationCallback|\bcurl\b[^\n]*\s-[a-zA-Z]*k\b",
     "turns off a security check"),
    (r"\bufw\s+disable|setenforce\s+0|visudo|/etc/sudoers|/etc/polkit|\bapparmor_parser\s+-R|\bsystemctl\s+(?:stop|disable|mask)\s+(?:firewalld|ufw|apparmor|auditd)",
     "changes system security"),
    (r"Set-ExecutionPolicy|-ExecutionPolicy\s+(?:Bypass|Unrestricted)|\b(?:Add|Set)-MpPreference\b|Disable-WindowsOptionalFeature|"
     r"netsh\s+advfirewall|(?:New|Set|Disable)-NetFirewall\w*|Set-MpPreference|DisableRealtimeMonitoring|"
     r"\breg(?:\.exe)?\s+(?:add|delete|import)\s+\"?HK(?:LM|EY_LOCAL_MACHINE)|\\CurrentVersion\\Run(?:Once)?\b|\btakeown\b",
     "changes Windows security or system settings"),
    (r"--privileged|--cap-add[ =]\s*(?:ALL|SYS_ADMIN|SYS_PTRACE|SYS_MODULE|NET_ADMIN|DAC_OVERRIDE|SYS_RAWIO)|"
     r"--security-opt[ =]\s*(?:seccomp|apparmor|label|systempaths)\W?(?:=|:)?\s*(?:unconfined|disable)|"
     r"/var/run/docker\.sock|/run/docker\.sock|docker_engine|containerd\.sock|podman\.sock|"
     r"--net(?:work)?[= ]\s*host|--(?:pid|ipc|uts|userns|cgroupns)[= ]\s*host|--device[= ]",
     "container escape risk"),
    (r"(?:-v|--volume)[= ]\s*[\"']?(?:/|~|\$HOME|[A-Za-z]:[\\/]?)[\"']?(?::|\s|$)|type=bind[^\s]*,(?:src|source)=[\"']?(?:/|~|[A-Za-z]:[\\/]?)[\"']?(?:,|\s|$)",
     "mounts the whole disk or home folder into a container"),
    (r"\bmkfs\b|\bdd\s+if=|>\s*/dev/sd|>\s*/dev/nvme", "writes to a disk"),
    (r"\b(?:crontab|schtasks|Register-ScheduledTask|New-ScheduledTask|New-Service|launchctl|systemd-run)\b|\bsc(?:\.exe)?\s+create\b|"
     r"\bsystemctl\s+(?:--user\s+)?(?:enable|link)\b|\.config/autostart|/etc/cron|/etc/systemd|Startup\\|\\Start Menu\\Programs\\Startup",
     "standing background configuration"),
    (r"\.(?:bashrc|zshrc|profile|bash_profile|zprofile|zshenv|xprofile|xinitrc|pam_environment)\b|config\.fish|\$PROFILE\b|Microsoft\.PowerShell_profile|"
     r"\.ssh/(?:authorized_keys|config|id_)|\.gnupg|/etc/(?:passwd|shadow|hosts|ld\.so\.preload|profile)",
     "edits a shell startup file, credentials or system configuration"),
]
_CONFIRM = [
    (r"\b(pacman|apt(-get)?|dnf|yum|zypper|apk|winget|choco|scoop|brew|flatpak)\b", "system package manager"),
    (r"\bpip3?\s+install\b.*--user|--break-system-packages|\bnpm\s+(i|install)\s+(-g|--global)|\bcargo\s+install\b|\bgo\s+install\b|\bgem\s+install\b",
     "installs outside the project folder"),
    (r"\bdocker\s+run\b.*(-v|--volume)\s+/(?!tmp)", "mounts a host folder"),
]


def _plain(text: str) -> str:
    """The text with quoting tricks removed (su''do, s\\udo, "su"do), so a rule cannot be dodged by splitting a word."""
    return re.sub(r"[\'\"`\\]", "", text)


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
    plain = _plain(text)
    for rx, why in _DENY:
        if re.search(rx, text, re.I) or (plain != text and re.search(rx, plain, re.I)):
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
    """True when `path` is `root` or below it, after resolving symlinks. Case-insensitive where the OS is (Windows)."""
    root, path = os.path.normcase(os.path.realpath(root)), os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:  # different drives
        return False


_PS_QUOTES = "'\u2018\u2019\u201a\u201b"


def ps_quote(text: str) -> str:
    """One PowerShell single-quoted string. PowerShell also ends a string at the curly quotes, so those are doubled too."""
    return "'" + "".join(c * 2 if c in _PS_QUOTES else c for c in str(text)) + "'"


SAFE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:@/+-]*$")


def safe_name(value) -> bool:
    """A script, module or file name that can sit in a command line on any OS: no spaces, quotes or shell/cmd characters."""
    v = str(value or "")
    return bool(SAFE_NAME.match(v)) and ".." not in v.split("/") and len(v) <= 200


_SECRET_PATTERNS = [
    r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pat_[A-Za-z0-9_]{20,}", r"sk-[A-Za-z0-9_-]{20,}", r"AKIA[0-9A-Z]{16}",
    r"xox[abp]-[A-Za-z0-9-]{10,}", r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}",
    r"(?i:authorization:\s*(?:bearer|basic|token)|bearer)\s+[A-Za-z0-9._~+/=-]{16,}",
    r"(?i:\b[\w.-]*(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|credential)[\w.-]*[\"']?\s*[=:]\s*[\"']?[^\s\"',;]{4,})",
    r"(?i:--(?:password|passwd|secret|token|api-?key|auth)[= ]\s*[^\s-][^\s]{3,})",
    r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
]
_SECRET_RX = re.compile("|".join(f"(?:{p})" for p in _SECRET_PATTERNS))


class Redactor:
    """Masks pattern matches and every literal secret value registered for this run (and its URL, JSON and
    shell-quoted spellings, which is how a value usually shows up in a log)."""
    def __init__(self):
        self.values: set[str] = set()

    def add(self, value: str) -> None:
        value = str(value or "")
        if len(value) < 4:
            return
        self.values.add(value)
        for alt in (urllib.parse.quote(value, safe=""), urllib.parse.quote_plus(value), json.dumps(value)[1:-1],
                    shlex.quote(value).strip("'")):
            if len(alt) >= 4:
                self.values.add(alt)

    def __call__(self, text: str) -> str:
        for v in sorted(self.values, key=len, reverse=True):
            text = text.replace(v, "***")
        return _SECRET_RX.sub("***", text)


KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TERM", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "COMSPEC", "PATHEXT",
            "XDG_RUNTIME_DIR", "DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")


def scrubbed_env(home: str, extra: dict | None = None) -> dict:
    """PATH and locale only, a project-local HOME, no inherited tokens (GITHUB_TOKEN, AWS_*, SSH_AUTH_SOCK...)."""
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    env["HOME"] = str(home)   # winfix-r5: CreateProcess wants str values, a Path crashed it
    env["USERPROFILE"] = str(home)
    env.update({str(k): str(v) for k, v in (extra or {}).items()})
    return env


def quote(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)
