"""Safety rails for what a model may make Nimbus do. Standard library only, no side effects on import.

  check_run(cmd, tainted)  -> Verdict("deny"|"confirm"|"ok", reason) for a shell command the model wants to run
  check_url(url)           -> Verdict for a URL it wants to open
  check_read_path(path)    -> Verdict for a file it wants read (secrets are off limits)
  untrusted_front(windows) -> is the window in front showing content others wrote (a web page, mail, chat)?
  redact(text) / redact_json(obj) -> secrets blanked for logs and debug reports
  tighten_perms(path)      -> chmod 600 (files) / 700 (folders) on Linux, never loosens

The policy in one line: obviously destructive or exfiltrating commands never run; risky ones ask the user first; the
rest run, unless the model has just been reading untrusted content (then anything that is not read-only asks too).
See SECURITY.md.
"""
from __future__ import annotations

import os
import re
import shlex
import stat
from typing import NamedTuple


class Verdict(NamedTuple):
    level: str    # "ok" | "confirm" | "deny"
    reason: str = ""


OK = Verdict("ok")

# ---------------------------------------------------------------- secrets: places and shapes

SECRET_PATHS = re.compile(
    r"(?:\.ssh/|\.gnupg/|\.aws/|\.kube/|\.docker/config|\.netrc|\.pgpass|\.npmrc|\.pypirc|\.git-credentials|"
    r"\.config/nimbus/|nimbus[/\\](?:config|[\w.-]*key)|\.omniroute-key|qwen/api-key|\bid_(?:rsa|ed25519|ecdsa|dsa)\b|"
    r"(?:^|/)\.env(?:\.\w+)?(?=[\s\"';|&]|$)|\.pem\b|\.p12\b|\.pfx\b|\.local/share/keyrings|Login Data|logins\.json|key4\.db|"
    r"/etc/(?:shadow|sudoers|gshadow)|vaultwarden|\.kdbx\b|wallet\.dat)", re.I)

# token shapes worth blanking anywhere they show up
_TOKENS = (
    r"sk-[A-Za-z0-9_\-]{16,}",                       # OpenAI / Anthropic / many compatible servers
    r"gh[pousr]_[A-Za-z0-9]{30,}", r"github_pat_[A-Za-z0-9_]{30,}",
    r"AKIA[0-9A-Z]{16}", r"AIza[0-9A-Za-z_\-]{30,}",
    r"xox[abprs]-[A-Za-z0-9\-]{10,}", r"hf_[A-Za-z0-9]{30,}",
    r"eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}",   # JWT
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
)
_KEYWORD = r"(?:key|secret|token|password|passwd|pwd|passphrase|credential|authorization|bearer|cookie|client_secret)"
LOG_SECRET = re.compile(
    r"(?i)(\b[\w.-]*" + _KEYWORD + r"[\w.-]*[\"']?\s*[:=]\s*[\"']?(?:(?:Bearer|Basic|Digest|Negotiate|Token)\s+)?)([^\s\"',}&]{4,})"   # key=value, "key": "value"
    r"|(?i:(\bBearer\s+))[A-Za-z0-9._~+/\-]{12,}=*"
    r"|(://[^/\s:@]+:)[^/\s@]{3,}(?=@)"                                                 # user:pass@host
    r"|(?:" + "|".join(_TOKENS) + r")")

# the blunt version used for debug reports, where a stray long token costs less than a leak
REPORT_SECRET = re.compile(LOG_SECRET.pattern + r"|\b[A-Za-z0-9_\-]{32,}\b")


def _sub(m: "re.Match[str]") -> str:
    g = m.groups()
    if g[0]:
        return g[0] + "***"
    if g[2]:
        return g[2] + "***"
    if g[3]:
        return g[3] + "***"
    return "***"


def redact(text: str, blunt: bool = False) -> str:
    """Blank secrets in free text. `blunt` also blanks any 32+ character run of token-like characters."""
    if not text:
        return text
    return (REPORT_SECRET if blunt else LOG_SECRET).sub(_sub, text)


def redact_json(obj, key: str = ""):
    """A copy of parsed JSON with the values of secret-looking keys, and secret-looking strings, blanked."""
    if isinstance(obj, dict):
        return {k: redact_json(v, str(k)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_json(v, key) for v in obj]
    if isinstance(obj, str):
        if re.search(_KEYWORD, key, re.I) and not re.search(r"(?i)(file|path|env|url|name)$", key) and obj:
            return "***"
        return redact(obj, blunt=True)
    return obj


# ---------------------------------------------------------------- shell commands

_SEP = re.compile(r"&&|\|\||[;|&\n]")
_PREFIX = {"env", "command", "builtin", "nohup", "time", "exec", "nice", "ionice", "setsid", "stdbuf", "timeout", "xargs"}
_NET = r"(?:curl|wget|nc|ncat|netcat|socat|scp|sftp|rsync|ftp|telnet|invoke-webrequest|invoke-restmethod|iwr|irm|bitsadmin|certutil)"
_SYS = r"(?:/|/\*|/(?:home|etc|usr|boot|var|bin|lib\d*|sbin|opt|root|mnt|sys|proc|dev|srv)/?\*?|~/?\*?|\$\{?HOME\}?/?\*?|\.\*|\*)"
_DISK = r"/dev/(?:sd|hd|vd|nvme|mmcblk|disk|md|dm-|mapper)"

DENY: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), why) for p, why in [
    (r"\brm\s+(?:-[a-z-]*\s+)*-[a-z]*[rf][a-z]*\s+(?:-[a-z-]+\s+)*[\"']?" + _SYS + r"[\"']?(?=\s|$|[;&|)])",
     "it would wipe the system or your home folder"),
    (r"\brm\s+(?:-\S+\s+)*--no-preserve-root", "it would wipe the system"),
    (r"\b(?:mkfs(?:\.\w+)?|wipefs|blkdiscard|sgdisk|mkswap)\b", "it would erase a disk"),
    (r"\bdd\b[^\n;|&]*\bof=\s*" + _DISK, "it would overwrite a disk"),
    (r">\s*" + _DISK, "it would overwrite a disk"),
    (r"\bshred\b[^\n;|&]*" + _DISK, "it would overwrite a disk"),
    (r":\s*\(\s*\)\s*\{[^}]*:\s*\|\s*:", "a fork bomb"),
    (r"\bchmod\s+(?:-\w+\s+)*-R\s+0?7[0-7]{2}\s+[\"']?(?:/|~|\$HOME)[\"']?(?:\s|$)", "it would open up every file"),
    (r"\bchown\s+(?:-\w+\s+)*-R\s+\S+\s+[\"']?(?:/|/home|/etc|/usr)[\"']?(?:\s|$)", "it would change owners across the system"),
    (r"(?:\b" + _NET + r"\b)[^\n]*(?:" + SECRET_PATHS.pattern + r")",
     "it would send a secret file over the network"),
    (r"(?:" + SECRET_PATHS.pattern + r")[^\n]*\b" + _NET + r"\b", "it would send a secret file over the network"),
    (r"\b(?:curl|wget|iwr|invoke-webrequest|irm|invoke-restmethod)\b[^\n]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da|k|fi)?sh|python3?|perl|ruby|node|iex|invoke-expression)\b",
     "it runs code downloaded from the internet"),
    (r"\b(?:iex|invoke-expression)\b[^\n]*\b(?:downloadstring|invoke-webrequest|iwr|irm|curl)\b", "it runs code downloaded from the internet"),
    (r"\bbase64\s+(?:-d|--decode)\b[^\n]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b", "it runs hidden code"),
    (r"authorized_keys", "it would grant someone remote access"),
    (r"\b(?:nc|ncat|netcat|socat)\b[^\n]*\s(?:-e|--exec|-c)\s", "a reverse shell"),
    (r"/dev/(?:tcp|udp)/", "a reverse shell"),
    (r"\b(?:format-volume|clear-disk|remove-partition|diskpart)\b", "it would erase a disk"),
    (r"\b(?:rd|rmdir)\s+/s\s+(?:/q\s+)?[\"']?[a-z]:[\\/]?[\"']?(?:\s|$)", "it would wipe a drive"),
    (r"\b(?:del|erase)\s+(?:/\w\s+)*[\"']?[a-z]:[\\/]\*?[\"']?(?:\s|$)", "it would wipe a drive"),
    (r"remove-item\b[^\n]*-recurse[^\n]*[\"']?(?:[a-z]:[\\/]?|\$env:userprofile|~)[\"']?(?:\s|$)", "it would wipe a drive or your home folder"),
    (r"\breg(?:\.exe)?\s+delete\s+hk(?:lm|cr)", "it would damage the registry"),
    (r"\bbcdedit\b", "it would change how Windows boots"),
]]

CONFIRM_FIRST = {
    "sudo": "it runs as administrator", "su": "it runs as another user", "doas": "it runs as administrator",
    "pkexec": "it runs as administrator", "rm": "it deletes files", "rmdir": "it deletes folders", "unlink": "it deletes a file",
    "shred": "it destroys files", "dd": "it writes raw data", "truncate": "it empties files",
    "kill": "it stops programs", "pkill": "it stops programs", "killall": "it stops programs", "taskkill": "it stops programs",
    "shutdown": "it turns the computer off", "reboot": "it restarts the computer", "poweroff": "it turns the computer off",
    "halt": "it turns the computer off", "init": "it changes the system state",
    "crontab": "it schedules jobs", "at": "it schedules jobs", "schtasks": "it schedules jobs",
    "ssh": "it connects to another machine", "scp": "it copies files to or from another machine",
    "sftp": "it connects to another machine", "rsync": "it copies files, possibly deleting some",
    "sendmail": "it sends mail", "msmtp": "it sends mail", "mail": "it sends mail", "mutt": "it sends mail",
    "eval": "it runs built text", "mount": "it changes disks", "umount": "it changes disks",
    "fdisk": "it edits partitions", "parted": "it edits partitions", "gparted": "it edits partitions",
    "chattr": "it changes file protections", "visudo": "it edits who is administrator", "passwd": "it changes a password",
    "usermod": "it changes accounts", "useradd": "it changes accounts", "userdel": "it changes accounts",
    "iptables": "it changes the firewall", "nft": "it changes the firewall", "ufw": "it changes the firewall",
    "firewall-cmd": "it changes the firewall", "netsh": "it changes network settings",
    "remove-item": "it deletes files", "ri": "it deletes files", "del": "it deletes files", "erase": "it deletes files",
    "rd": "it deletes folders", "stop-process": "it stops programs", "stop-service": "it stops a service",
    "restart-computer": "it restarts the computer", "stop-computer": "it turns the computer off",
    "set-executionpolicy": "it lowers script protections", "invoke-expression": "it runs built text", "iex": "it runs built text",
    "new-service": "it installs a service", "set-itemproperty": "it changes settings", "reg": "it changes the registry",
    "clear-content": "it empties files", "sc": "it changes services", "net": "it changes accounts or shares",
}
PKG_MANAGERS = {"pacman", "yay", "paru", "apt", "apt-get", "dnf", "yum", "zypper", "pip", "pip3", "pipx", "uv", "npm", "pnpm",
                "yarn", "bun", "cargo", "gem", "flatpak", "snap", "brew", "winget", "choco", "scoop", "nix", "nix-env"}
_PKG_VERB = re.compile(r"(?:^|\s)(?:install|remove|uninstall|purge|erase|upgrade|update|add|autoremove|-S\w*|-R\w*|-U\b|global|-g)\b", re.I)
_GIT_RISKY = re.compile(r"\bgit\b[^\n;&|]*\b(?:push|reset\s+--hard|clean\b|rebase|checkout\s+(?:--|\.)|restore\s+\.|branch\s+-D|stash\s+(?:drop|clear)|"
                        r"filter-branch|update-ref\s+-d|reflog\s+(?:expire|delete)|remote\s+(?:add|set-url))", re.I)

CONFIRM_PATTERNS: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), why) for p, why in [
    (r"\bsystemctl\b[^\n;&|]*\b(?:stop|disable|mask|restart|reboot|poweroff|halt|enable|edit|daemon-reload|kill)\b", "it changes a service"),
    (r"\bfind\b[^\n;&|]*(?:-delete\b|-exec\s+(?:rm|shred|mv|chmod|chown)\b)", "it deletes or changes many files"),
    (r"\bxargs\b[^\n;&|]*\b(?:rm|shred|mv|chmod|chown)\b", "it deletes or changes many files"),
    (r"\b(?:chmod|chown|chgrp)\s+(?:-\w+\s+)*-R\b", "it changes permissions across a folder"),
    (r"\b(?:curl|wget)\b[^\n;&|]*(?:\s-X\s*(?:POST|PUT|DELETE|PATCH)\b|\s(?:-d|--data\S*|-F|--form|-T|--upload-file|--post-\w+)\b)", "it sends data to a server"),
    (r"\b(?:invoke-webrequest|iwr|invoke-restmethod|irm)\b[^\n;&|]*-method\s+(?:post|put|delete|patch)", "it sends data to a server"),
    (r"(?:>>?|\btee\s+(?:-a\s+)?)\s*[\"']?(?:~|\$HOME|/home/[^/\s]+)/(?:\.(?!cache/|local/share/Trash)|[^\s]*/\.config/)", "it edits a settings file"),
    (r"(?:>>?|\btee\s+(?:-a\s+)?)\s*[\"']?/(?:etc|usr|boot|bin|sbin|lib|opt|var|sys|proc)\b", "it edits a system file"),
    (r"\b(?:cat|less|more|head|tail|cp|mv|zip|tar|7z|base64|xxd|strings|grep|rg|sed|awk|open|xdg-open|type|gc|get-content)\b[^\n;&|]*(?:" + SECRET_PATHS.pattern + r")",
     "it touches a file that holds secrets"),
    (r"\b(?:python3?|node|perl|ruby|php|powershell|pwsh|bash|sh|zsh)\b[^\n;&|]*\s-(?:c|e|command|enc|encodedcommand)\b", "it runs code built on the spot"),
    (r"\bmv\b[^\n;&|]*\s/dev/null\b", "it throws files away"),
    (r"\b(?:start-process|saps)\b[^\n;&|]*-verb\s+runas", "it runs as administrator"),
    (r"\bwinget\s+(?:install|uninstall|upgrade)\b", "it installs or removes programs"),
    (r"\b(?:ln\s+-\w*f|chsh|loginctl\s+(?:terminate|kill|lock-session))\b", "it changes the system"),
    (r"\bhyprctl\s+(?:kill|dispatch\s+exit)\b", "it closes windows or the session"),
]]

# commands that only look: they run without a question even after reading untrusted content
READONLY = {
    "ls", "dir", "ll", "la", "pwd", "cd", "echo", "printf", "date", "cal", "uptime", "whoami", "id", "hostname", "uname", "arch",
    "df", "du", "free", "lsblk", "lscpu", "lsusb", "lspci", "lsmod", "ps", "pgrep", "top", "htop", "wc", "sort", "uniq", "cut", "tr",
    "stat", "file", "which", "whereis", "type", "command", "realpath", "basename", "dirname", "readlink", "tree", "true", "false",
    "nproc", "env", "printenv", "locale", "tty", "sleep", "test", "[", "get-date", "get-process", "get-childitem", "gci", "get-location",
    "pactl", "wpctl", "playerctl", "brightnessctl", "nmcli", "iwctl", "bluetoothctl", "sensors", "nvidia-smi", "xdg-user-dir",
    "wl-paste", "qs", "jq", "head", "tail", "cat", "grep", "rg", "fd", "find", "sed", "awk", "less", "more",
}
_READONLY_BAD = re.compile(r"\$\(|`|>|\bsed\b[^|;&]*\s-i\b|\bfind\b[^|;&]*-(?:delete|exec|ok)|\bpactl\s+(?:set|load|unload|suspend|move|kill)|"
                           r"\bnmcli\b[^|;&]*\b(?:connection\s+(?:delete|modify|up|down)|radio|device\s+(?:disconnect|wifi\s+connect))|"
                           r"\bwpctl\s+(?:set-|clear)|\bbluetoothctl\b[^|;&]*\b(?:remove|connect|pair)|\bawk\b[^|;&]*system\s*\(")


def _first_word(seg: str) -> str:
    try:
        toks = shlex.split(seg, posix=True)
    except ValueError:
        toks = seg.split()
    while toks:
        t = toks[0]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t) or t in _PREFIX or (t.startswith("-") and len(toks) > 1):
            toks = toks[1:]
            continue
        return os.path.basename(t).lower().removesuffix(".exe")
    return ""


def _segments(cmd: str) -> list[str]:
    return [s.strip() for s in _SEP.split(cmd) if s.strip()]


def check_run(cmd: str, tainted: bool = False, mode: str = "risky") -> Verdict:
    """Decide what to do with a shell command from the model. mode: "risky" (default), "always" (ask for anything that
    is not read-only) or "off" (only the deny list still applies)."""
    cmd = (cmd or "").strip()
    if not cmd:
        return Verdict("deny", "empty command")
    flat = re.sub(r"\\\n", " ", cmd)
    for rx, why in DENY:
        if rx.search(flat):
            return Verdict("deny", why)
    if mode == "off":
        return OK
    segs = _segments(flat)
    first = [_first_word(s) for s in segs]
    for s, w in zip(segs, first):
        if w in CONFIRM_FIRST:
            return Verdict("confirm", CONFIRM_FIRST[w])
        if w in PKG_MANAGERS and _PKG_VERB.search(s):
            return Verdict("confirm", "it installs or removes software")
    if _GIT_RISKY.search(flat):
        return Verdict("confirm", "it can lose or publish work")
    for rx, why in CONFIRM_PATTERNS:
        if rx.search(flat):
            return Verdict("confirm", why)
    read_only = all(w in READONLY for w in first) and not _READONLY_BAD.search(flat)
    if mode == "always" and not read_only:
        return Verdict("confirm", "you asked to be asked before every command")
    if tainted and not read_only:
        from safety import ask as _ask  # the page-text check may only escalate a delete (see safety/ask.py)
        if _ask.is_delete_cmd(flat):
            return Verdict("confirm", "Nimbus was just reading a page or message, and text there can try to steer this delete")
    return OK


# ---------------------------------------------------------------- URLs and files

_SAFE_SCHEMES = {"http", "https", "mailto", "about", "tel", "spotify", "discord", "slack", "steam", "zoommtg", "msteams", "vscode"}


def check_url(url: str) -> Verdict:
    u = (url or "").strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.\-]*):", u)
    if not m:
        return OK  # a bare host: Nimbus adds https://
    scheme = m.group(1).lower()
    if re.match(r"^[\w.\-]+:\d+(?:/|$)", u):
        return OK  # host:port
    if scheme in ("javascript", "data", "vbscript", "blob", "filesystem"):
        return Verdict("deny", f"{scheme}: links run code inside a page")
    if scheme == "file":
        return Verdict("confirm", "it opens a file on this computer in the browser")
    if scheme in _SAFE_SCHEMES or scheme in ("chrome-extension", "moz-extension"):
        return OK if scheme not in ("chrome-extension", "moz-extension") else Verdict("confirm", "it opens another extension's page")
    if scheme in ("chrome", "edge", "brave", "about", "view-source", "ms-settings"):
        return OK
    return Verdict("confirm", f"it opens a {scheme}: link, which starts another program")


def check_read_path(path: str) -> Verdict:
    """A file the model names for Nimbus to read or process. Keys, tokens and browser stores are never handed over."""
    p = os.path.expanduser(str(path or "")).replace("\\", "/")
    if SECRET_PATHS.search(p):
        return Verdict("deny", "that file holds secrets")
    return OK


_BROWSER_OR_MAIL = re.compile(
    r"chrom|firefox|brave|vivaldi|edge|opera|zen|librewolf|thunderbird|evolution|geary|kmail|outlook|mail|discord|slack|telegram|"
    r"whatsapp|signal|element|teams|zoom|skype|claude|chatgpt|vesktop|ferdium|franz", re.I)


def untrusted_front(windows: list[dict]) -> bool:
    """True when the window in front shows what other people wrote (web page, mail, chat): the screenshot can carry
    instructions aimed at the model."""
    best = None
    for w in windows or []:
        if best is None or w.get("recent", 99) < best.get("recent", 99):
            best = w
    if not best:
        return False
    return bool(_BROWSER_OR_MAIL.search(f"{best.get('app', '')} {best.get('class', '')}"))


# ---------------------------------------------------------------- permissions

def tighten_perms(path: str) -> bool:
    """Make a secret-holding file private to the user (chmod 600; 700 for a folder). Never loosens. No-op on Windows."""
    if os.name == "nt":
        return False
    try:
        st = os.stat(path)
        want = 0o700 if stat.S_ISDIR(st.st_mode) else 0o600
        if st.st_mode & 0o077:
            os.chmod(path, stat.S_IMODE(st.st_mode) & want)
            return True
    except OSError:
        pass
    return False


def private_opener(path: str, flags: int) -> int:
    """open(..., opener=private_opener): new files are created 0600."""
    return os.open(path, flags, 0o600)
