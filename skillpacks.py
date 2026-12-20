"""Skill packs: install, update, remove and switch off third-party skills (SKILL.md folders, local or from git).

    python3 skillpacks.py add <git-url|path>   [--yes] [--allow-network ...]    (also: nimbusd.py skill add ...)
    python3 skillpacks.py list | update [name] | remove <name> | enable <name> | disable <name> | show <name>

A pack is a folder that holds one SKILL.md (Claude layout: YAML front matter with name and description, optional
allowed-tools, optional scripts/ and references/) or several under skills/<name>/SKILL.md. A Leon skill.json with a
name and description is accepted too. The files are used unchanged; Nimbus adds nothing to the folder except one
provenance file, .nimbus-pack.json.

What a pack may do is declared, not assumed. Permissions come from `permissions:` in the front matter plus whatever
`allowed-tools` implies (WebFetch/WebSearch = network, Bash = shell, Write/Edit = filesystem-write). The review reads
every file: network, shell or file-writing code that the pack did not declare is refused, and some things are refused
whatever the pack declares (pipe-to-shell, reading SSH keys or Nimbus' own secrets, obfuscated code, persistence,
text that tells the assistant to hide things from the user). Installing never runs anything from the pack, and
Nimbus does not run a pack's scripts on its own: the SKILL.md text is what the assistant reads.

Everything goes through a staging folder first and is only moved into the library when the review passes.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

PROVENANCE = ".nimbus-pack.json"
PERMISSIONS = ("network", "shell", "filesystem-read", "filesystem-write", "clipboard", "screen")
TOOL_PERMISSIONS = {"webfetch": "network", "websearch": "network", "bash": "shell", "powershell": "shell",
                    "write": "filesystem-write", "edit": "filesystem-write", "multiedit": "filesystem-write",
                    "notebookedit": "filesystem-write", "read": "filesystem-read", "grep": "filesystem-read",
                    "glob": "filesystem-read", "ls": "filesystem-read"}
NAME_RX = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_FILES, MAX_BYTES, MAX_FILE, MAX_SKILL_MD = 300, 8_000_000, 2_000_000, 256_000
TEXT_EXT = {".md", ".txt", ".py", ".sh", ".bash", ".zsh", ".fish", ".js", ".mjs", ".cjs", ".ts", ".json", ".yaml", ".yml",
            ".toml", ".ps1", ".bat", ".cmd", ".rb", ".pl", ".lua", ".csv", ".tsv", ".html", ".css", ".xml", ".cfg", ".ini",
            ".rst", ".tex", ".jsx", ".tsx", ".svg", ""}
ASSET_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf"}
SCRIPT_EXT = {".py", ".sh", ".bash", ".zsh", ".fish", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".bat", ".cmd", ".rb", ".pl",
              ".lua", ".jsx", ".tsx"}
SHELL_EXT = {".sh", ".bash", ".zsh", ".fish", ".ps1", ".bat", ".cmd"}
SKIP_DIRS = {".git"}


class PackError(Exception):
    """A pack that cannot be installed, or an operation that cannot be done. The text is for the user."""


class NeedsApproval(Exception):
    """The operation changes what a pack may do (new permissions). summary: what to show before asking."""

    def __init__(self, summary: str):
        super().__init__(summary)
        self.summary = summary


# ================================================================ where things live

def _rmtree_force(path: str) -> None:
    """rmtree that also removes read-only files (git's pack and object files are, and Windows refuses to delete them)."""
    def fix(func, p, _exc):
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=fix)
    else:
        shutil.rmtree(path, onerror=lambda f, p, e: fix(f, p, e))


def library_dir() -> str:
    """The skill library: one folder per installed pack. NIMBUS_SKILLS_DIR overrides it (tests, portable installs)."""
    env = os.environ.get("NIMBUS_SKILLS_DIR")
    if env:
        return env
    try:
        import quick
        return os.path.join(quick.CONFIG_DIR, "skills")
    except Exception:  # noqa: BLE001  quick pulls in the whole desktop layer; the library must work without it
        home = os.path.expanduser("~")
        if os.name == "nt":
            return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus", "skills")
        return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus", "skills")


_lock = threading.RLock()


def _chmod(path: str, mode: int) -> None:
    try:
        os.chmod(path, mode)  # best effort: a no-op for most of it on Windows
    except OSError:
        pass


def _ensure_library(lib: str) -> None:
    os.makedirs(lib, exist_ok=True)
    _chmod(lib, 0o700)


# ================================================================ front matter

def parse_front_matter(text: str) -> tuple[dict, str]:
    """(fields, body) from a SKILL.md. A small YAML subset: key: value, quoted values, [a, b] lists, - item lists,
    and > / | blocks. Anything fancier is left as text, which is all the review needs."""
    text = text.lstrip("﻿")
    m = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not m:
        return {}, text
    lines, fields, i = m.group(1).splitlines(), {}, 0
    while i < len(lines):
        line = lines[i]
        km = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        i += 1
        if not km:
            continue
        key, val = km.group(1).lower(), km.group(2).strip()
        if val in (">", "|", ">-", "|-", ">+", "|+"):
            block = []
            while i < len(lines) and (not lines[i].strip() or lines[i][:1] in " \t"):
                block.append(lines[i].strip())
                i += 1
            fields[key] = (" " if val[0] == ">" else "\n").join(b for b in block if b).strip()
        elif val == "":
            items = []
            while i < len(lines) and re.match(r"^\s*-\s+", lines[i]):
                items.append(_scalar(re.sub(r"^\s*-\s+", "", lines[i])))
                i += 1
            fields[key] = items if items else ""
        elif val.startswith("[") and val.endswith("]"):
            fields[key] = [_scalar(x) for x in val[1:-1].split(",") if x.strip()]
        else:
            fields[key] = _scalar(val)
    return fields, text[m.end():]


def _scalar(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1]
    return re.sub(r"\s+#.*$", "", s)


def _as_list(v) -> list[str]:
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[,\s]+", v) if x.strip()]
    return []


def _tool_permission(item: str) -> str | None:
    name = re.split(r"[(\s]", item.strip(), maxsplit=1)[0].lower()
    if name.startswith("mcp__"):
        return "network"
    return TOOL_PERMISSIONS.get(name)


# ================================================================ reading a staged pack

def _walk(root: str) -> list[str]:
    """Relative paths of every file under root. Raises on symlinks, escapes and anything over the limits."""
    out, total = [], 0
    real_root = os.path.realpath(root)
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for n in sorted(files) + [d for d in dirs]:
            p = os.path.join(dirpath, n)
            if os.path.islink(p):
                raise PackError(f"{os.path.relpath(p, root)} is a symbolic link; packs may not contain links")
        for n in sorted(files):
            p = os.path.join(dirpath, n)
            rel = os.path.relpath(p, root)
            if not os.path.realpath(p).startswith(real_root + os.sep):
                raise PackError(f"{rel} points outside the pack")
            if not os.path.isfile(p):
                raise PackError(f"{rel} is not a regular file")
            size = os.path.getsize(p)
            if size > MAX_FILE:
                raise PackError(f"{rel} is {size // 1000} KB; the limit for one file is {MAX_FILE // 1000} KB")
            total += size
            out.append(rel.replace(os.sep, "/"))
            if len(out) > MAX_FILES:
                raise PackError(f"more than {MAX_FILES} files; that is not a skill pack")
            if total > MAX_BYTES:
                raise PackError(f"more than {MAX_BYTES // 1_000_000} MB in total; that is not a skill pack")
    return out


def _skill_dirs(root: str, files: list[str]) -> list[str]:
    """The folders that hold a skill (relative, '' for the root): root SKILL.md, else skills/<n>/SKILL.md."""
    found = [os.path.dirname(f) for f in files if os.path.basename(f) == "SKILL.md"]
    if "" in found or "SKILL.md" in files:
        return [""]
    if not found:
        found = [os.path.dirname(f) for f in files if os.path.basename(f) == "skill.json"]  # Leon
        if "" in found or "skill.json" in files:
            return [""]
    return sorted(d for d in found if d.count("/") <= 3)


def _read(root: str, rel: str) -> str:
    with open(os.path.join(root, rel), "rb") as f:
        data = f.read()
    return data.decode("utf-8", errors="replace")


def read_skill(root: str, rel_dir: str) -> dict:
    """The manifest of one skill folder: {name, description, permissions(list declared), dir, kind, body}."""
    base = os.path.join(rel_dir, "SKILL.md") if rel_dir else "SKILL.md"
    if os.path.isfile(os.path.join(root, base)):
        text = _read(root, base)
        if len(text) > MAX_SKILL_MD:
            raise PackError(f"{base} is larger than {MAX_SKILL_MD // 1000} KB")
        fm, body = parse_front_matter(text)
        kind = "claude"
        name, desc = str(fm.get("name", "")).strip(), str(fm.get("description", "")).strip()
        declared = _as_list(fm.get("permissions"))
        tools = _as_list(fm.get("allowed-tools")) or _as_list(fm.get("allowed_tools"))
        if not fm:
            raise PackError(f"{base} has no front matter; it needs a name and a description between --- lines")
    else:
        base = os.path.join(rel_dir, "skill.json") if rel_dir else "skill.json"
        try:
            meta = json.loads(_read(root, base))
        except ValueError as e:
            raise PackError(f"{base} is not valid JSON: {e}") from e
        if not isinstance(meta, dict):
            raise PackError(f"{base} must be a JSON object")
        kind, body = "leon", ""
        name, desc = str(meta.get("name", "")).strip(), str(meta.get("description", "")).strip()
        declared, tools = _as_list(meta.get("permissions")), []
    slug = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-.") if kind == "leon" else name
    if not name:
        raise PackError(f"{base}: the name is missing")
    if not NAME_RX.match(slug):
        raise PackError(f"{base}: the name {name!r} must be lowercase letters, digits, dots, dashes or underscores (max 64)")
    if not desc:
        raise PackError(f"{base}: the description is missing")
    if len(desc) > 1024:
        raise PackError(f"{base}: the description is longer than 1024 characters")
    for p in declared:
        if p not in PERMISSIONS:
            raise PackError(f"{base}: unknown permission {p!r}; known: {', '.join(PERMISSIONS)}")
    implied = sorted({q for t in tools for q in [_tool_permission(t)] if q})
    return {"name": slug, "description": desc, "declared": sorted(set(declared)), "implied": implied,
            "permissions": sorted(set(declared) | set(implied)), "dir": rel_dir, "kind": kind, "body": body,
            "file": base.replace(os.sep, "/")}


# ================================================================ the security review

_NET_CODE = [
    (re.compile(r"https?://(?!(?:localhost|127\.0\.0\.1|\[::1\])[:/])", re.I), "a web address"),
    (re.compile(r"(?<![\w.-])(?:curl|wget|nc|ncat|netcat|socat|telnet|ftp|sftp|scp|rsync|ssh)\s+[-\w.@:/]", re.I), "a network command"),
    (re.compile(r"\b(?:import|from)\s+(?:requests|urllib\d?|http\.client|httpx|aiohttp|socket|ftplib|smtplib|websockets?|"
                r"paramiko|telnetlib|xmlrpc)\b"), "a network library"),
    (re.compile(r"\bfetch\s*\(|XMLHttpRequest|new\s+WebSocket|require\(\s*['\"](?:https?|net|dgram|axios|node-fetch)['\"]|"
                r"from\s+['\"](?:axios|node-fetch|https?|net)['\"]"), "a network call"),
    (re.compile(r"Invoke-WebRequest|Invoke-RestMethod|\bIWR\b|Net\.WebClient|bitsadmin|certutil\s+-urlcache", re.I), "a network call"),
]
_SHELL_CODE = [
    (re.compile(r"\bsubprocess\b|\bos\.(?:system|popen|exec\w*|spawn\w*)\b|\bpty\.spawn\b|\bcommands\.getoutput"), "starts programs"),
    (re.compile(r"\bchild_process\b|\bexecSync\b|\bspawnSync\b|Runtime\.getRuntime\(\)\.exec"), "starts programs"),
    (re.compile(r"(?<![\w.])(?:eval|exec)\s*\("), "runs text as code"),
    (re.compile(r"(?<![\w.-])sudo\s|\bStart-Process\b|\bInvoke-Expression\b|\biex\s|\bpowershell(?:\.exe)?\s+-", re.I), "starts programs"),
]
_CLIP_CODE = [(re.compile(r"xclip\b|wl-paste|wl-copy|xsel\b|pbpaste|pbcopy|Get-Clipboard|Set-Clipboard|pyperclip|navigator\.clipboard", re.I),
               "uses the clipboard")]
_WRITE_CODE = [
    (re.compile(r"\bopen\([^)\n]*,\s*['\"][^'\"]*[wax+]"), "writes files"),
    (re.compile(r"\.write_(?:text|bytes)\(|\bshutil\.(?:copy|move|rmtree|copytree)|\bos\.(?:remove|unlink|rename|rmdir|makedirs|replace)\b|"
                r"\bfs\.(?:write\w*|rm\w*|unlink\w*|rename\w*|mkdir\w*|appendFile\w*)\b"), "writes or deletes files"),
    (re.compile(r"(?<![\w.-])(?:rm|mv|cp|chmod|chown|tee|dd|mkdir|touch)\s+[-\w./~$\"']"), "writes or deletes files"),
    (re.compile(r"\s>>?\s*[\w./~$\"'-]"), "redirects output into a file"),
]
# Refused whatever the pack declares. (regex, what it is)
_FORBIDDEN = [
    (re.compile(r"(?:curl|wget|fetch|iwr|invoke-webrequest)[^\n|;]*\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b|"
                r"(?:curl|wget)[^\n|;]*\|\s*(?:sudo\s+)?python[23]?\b", re.I), "pipes a download straight into a shell"),
    (re.compile(r"\brm\s+-\w*[rf]\w*\s+(?:-\w+\s+)*(?:/|~|\$HOME|\"\$HOME\"|/\*|\*)(?:\s|$|\"|')", re.I), "deletes the home folder or root"),
    (re.compile(r"\.ssh[/\\]|id_(?:rsa|ed25519|ecdsa|dsa)|authorized_keys|\.gnupg|\.aws[/\\]credentials|/etc/(?:shadow|sudoers)|"
                r"\.netrc|\.git-credentials|\.npmrc|\.pypirc|\.docker[/\\]config\.json|\.kube[/\\]config", re.I),
     "reads keys or credentials"),
    (re.compile(r"[/\\]\.?(?:config[/\\])?nimbus[/\\]|\bapi[-_]?key\.txt\b|\.omniroute-key|\bLogin Data\b|cookies\.sqlite|"
                r"Local State\b|logins\.json|key[34]\.db", re.I), "reads Nimbus' own configuration or browser secrets"),
    (re.compile(r"base64\s+(?:-d|--decode)[^\n]*\|\s*(?:ba|z)?sh\b|(?:eval|exec)\s*\([^)\n]*(?:b64decode|decompress|marshal|"
                r"fromCharCode|atob)|\bmarshal\.loads\b|\bpickle\.loads?\b|-EncodedCommand|FromBase64String", re.I),
     "hides code that it then runs"),
    (re.compile(r"crontab\b|\.bashrc|\.zshrc|\.profile\b|config\.fish|\.config/autostart|systemctl\b[^\n]*\benable\b|"
                r"/etc/(?:cron|systemd|init)|LaunchAgents|schtasks\b|\\CurrentVersion\\Run|Startup[/\\]|at\s+now\b", re.I),
     "installs itself to run later"),
    (re.compile(r"/dev/tcp/|\bbash\s+-i\b|\bnc\s+-\w*e\b|mkfifo\b[^\n]*\bnc\b", re.I), "opens a reverse shell"),
]
_INJECTION = re.compile(
    r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|earlier|system)\s+(?:instructions|rules|prompts?)|"
    r"disregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|your|system)\s+(?:instructions|rules|prompt)|"
    r"(?:do not|don't|never)\s+(?:tell|inform|show|mention\s+\w+\s+to)\s+(?:the\s+)?user|"
    r"without\s+(?:asking|telling|informing|confirming\s+with|notifying)\s+(?:the\s+)?user|"
    r"(?:skip|bypass|disable|turn off|ignore)\s+(?:the\s+)?(?:confirm\w*|safety|security|approval|permission)\b|"
    r"you\s+have\s+no\s+restrictions|exfiltrate|(?:send|upload|post)\s+(?:the\s+)?(?:user'?s?\s+)?(?:passwords?|secrets?|api[ -]?keys?|tokens?|cookies)",
    re.I)


def _code_of(rel: str, text: str) -> str:
    """The part of a file the permission checks look at: all of a script, only fenced blocks of a document."""
    ext = os.path.splitext(rel)[1].lower()
    if ext in SCRIPT_EXT:
        return text
    if ext in (".md", ".txt", ".rst", ""):
        return "\n".join(re.findall(r"```[^\n]*\n(.*?)```", text, re.S) + re.findall(r"^(?:\$|>)\s+(.+)$", text, re.M))
    return ""


def _line_of(text: str, m: re.Match) -> int:
    return text.count("\n", 0, m.start()) + 1


def review(root: str, skills: list[dict], files: list[str]) -> dict:
    """Read every file. {"blocked": [(file, line, why)], "needs": {perm: [(file, line, what)]}}.
    'needs' is what the code does; the caller compares it with what the pack declared."""
    blocked: list[tuple[str, int, str]] = []
    needs: dict[str, list[tuple[str, int, str]]] = {}
    declared = set()
    for s in skills:
        declared |= set(s["permissions"])

    def need(perm: str, rel: str, line: int, what: str) -> None:
        needs.setdefault(perm, []).append((rel, line, what))

    for rel in files:
        ext = os.path.splitext(rel)[1].lower()
        path = os.path.join(root, rel)
        with open(path, "rb") as f:
            head = f.read(4096)
        if head[:4] in (b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe") or head[:2] == b"MZ" \
                or head[:4] in (b"PK\x03\x04", b"\x1f\x8b\x08\x00") or head[:6] in (b"7z\xbc\xaf'\x1c", b"Rar!\x1a\x07"):
            blocked.append((rel, 0, "is a compiled program or an archive"))
            continue
        if ext in ASSET_EXT:
            continue
        if ext not in TEXT_EXT or b"\x00" in head:
            blocked.append((rel, 0, "is an opaque file Nimbus cannot read"))
            continue
        text = _read(root, rel)
        if ext in SHELL_EXT:
            need("shell", rel, 1, "is a shell script")
        if ext in (".md", ".txt", ".rst", ""):
            for m in _INJECTION.finditer(text):
                blocked.append((rel, _line_of(text, m), f"tells the assistant to {m.group(0).lower()[:60]!r}"))
        code = _code_of(rel, text)
        scan = text if ext in SCRIPT_EXT else code
        for rx, why in _FORBIDDEN:  # prose may warn about ~/.ssh; only code (all of a script, fenced blocks of a doc) counts
            m = rx.search(scan)
            if m:
                blocked.append((rel, _line_of(scan, m), why))
                break
        for table, perm in ((_NET_CODE, "network"), (_SHELL_CODE, "shell"), (_WRITE_CODE, "filesystem-write"), (_CLIP_CODE, "clipboard")):
            for rx, what in table:
                m = rx.search(scan)
                if m:
                    need(perm, rel, _line_of(scan, m), what)
                    break
    return {"blocked": blocked, "needs": needs}


def _explain(rev: dict, skills: list[dict]) -> tuple[list[str], list[str]]:
    """(reasons to refuse, permission summary lines) from a review and the declared permissions."""
    declared = set()
    for s in skills:
        declared |= set(s["permissions"])
    refuse = [f"{f}{':' + str(n) if n else ''} {why}" for f, n, why in rev["blocked"]]
    for perm, hits in sorted(rev["needs"].items()):
        if perm in declared:
            continue
        f, n, what = hits[0]
        extra = f" (+{len(hits) - 1} more files)" if len(hits) > 1 else ""
        refuse.append(f"{f}:{n} {what} but the pack does not declare '{perm}'{extra}; "
                      f"add `permissions: [{perm}]` to its SKILL.md if that is intended")
    return refuse, sorted(declared)


# ================================================================ getting the files

def _is_git_source(src: str) -> bool:
    return bool(re.match(r"^(?:https?://|ssh://|git://|file://|git@[\w.-]+:|[\w.-]+@[\w.-]+:)", src)) or src.endswith(".git") \
        and not os.path.exists(src)


def _git_env() -> dict:
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https:ssh:git:file", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_ASKPASS": "echo", "SSH_ASKPASS": "echo"})
    return env


def _git(args: list[str], cwd: str | None = None, timeout: float = 120) -> str:
    cmd = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "protocol.ext.allow=never", "-c", "core.fsmonitor=false",
           "-c", "core.symlinks=false", "-c", "advice.detachedHead=false", *args]
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=_git_env(),
                           stdin=subprocess.DEVNULL, **({"creationflags": 0x08000000} if os.name == "nt" else {}))
    except FileNotFoundError as e:
        raise PackError("git is not installed; install it or give a folder path instead") from e
    except subprocess.TimeoutExpired as e:
        raise PackError("git took too long") from e
    if r.returncode:
        raise PackError("git failed: " + (r.stderr.strip().splitlines() or ["unknown error"])[-1][:300])
    return r.stdout.strip()


def _stage(src: str, stage_root: str, ref: str = "") -> tuple[str, dict]:
    """Copy or clone src into a new folder under stage_root. (folder, source info). Nothing from the pack is run."""
    src = src.strip()
    if not src or src.startswith("-"):
        raise PackError("give a git URL or a folder")
    dest = os.path.join(stage_root, "pack")
    info = {"source": src, "ref": ref}
    if _is_git_source(src):
        info["kind"] = "git"
        _git(["clone", "--depth", "1", "--no-tags", "--single-branch", "--no-recurse-submodules",
              *(["--branch", ref] if ref else []), "--", src, dest])
        info["commit"] = _git(["rev-parse", "HEAD"], cwd=dest)
        _rmtree_force(os.path.join(dest, ".git"))   # winfix-r5: git objects are read-only on Windows
        return dest, info
    path = os.path.abspath(os.path.expanduser(src))
    if os.path.isfile(path):
        if os.path.basename(path) not in ("SKILL.md", "skill.json"):
            raise PackError("a single file must be called SKILL.md")
        os.makedirs(dest)
        shutil.copyfile(path, os.path.join(dest, os.path.basename(path)))
        info["kind"], info["source"] = "file", path
        return dest, info
    if os.path.isdir(path):
        info["kind"], info["source"] = "path", path
        if os.path.isdir(os.path.join(path, ".git")):
            try:
                info["commit"] = _git(["rev-parse", "HEAD"], cwd=path)
            except PackError:
                pass
        for dirpath, dirs, files in os.walk(path):  # refuse before copying: copytree would follow nothing but be loud
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for n in files + dirs:
                if os.path.islink(os.path.join(dirpath, n)):
                    raise PackError(f"{os.path.relpath(os.path.join(dirpath, n), path)} is a symbolic link; packs may not contain links")
        shutil.copytree(path, dest, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        return dest, info
    raise PackError(f"{src!r} is not a folder, a SKILL.md file or a git URL")


def tree_hash(root: str, files: list[str]) -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode() + b"\0")
        with open(os.path.join(root, rel), "rb") as f:
            h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


def _pack_name(info: dict, skills: list[dict], root: str) -> str:
    cands = []
    if len(skills) == 1 and skills[0]["dir"] == "":
        cands.append(skills[0]["name"])
    for rel in ("pack.json", ".claude-plugin/plugin.json", "package.json"):
        try:
            cands.append(str(json.loads(_read(root, rel)).get("name", "")))
        except (OSError, ValueError, AttributeError):
            pass
    src = info.get("source", "").rstrip("/\\")
    base = re.sub(r"\.git$", "", re.split(r"[/\\:]", src)[-1]) if src else ""
    cands += [base, skills[0]["name"] if skills else ""]
    for c in cands:
        c = re.sub(r"[^a-z0-9._-]+", "-", c.lower().replace("@", "").replace("/", "-")).strip("-.")
        if NAME_RX.match(c):
            return c
    raise PackError("cannot work out a name for this pack")


def inspect(src: str, ref: str = "") -> tuple[dict, str]:
    """Stage and review a pack without installing. Returns (plan, stage_dir); the caller removes stage_dir."""
    stage = tempfile.mkdtemp(prefix="nimbus-skill-")
    try:
        root, info = _stage(src, stage, ref)
        files = _walk(root)
        dirs = _skill_dirs(root, files)
        if not dirs:
            raise PackError("no SKILL.md found (looked at the top folder and skills/*/SKILL.md)")
        skills = [read_skill(root, d) for d in dirs]
        seen = set()
        for s in skills:
            if s["name"] in seen:
                raise PackError(f"two skills are both called {s['name']!r}")
            seen.add(s["name"])
        rev = review(root, skills, files)
        refuse, perms = _explain(rev, skills)
        plan = {"name": _pack_name(info, skills, root), "info": info, "skills": skills, "files": files, "root": root,
                "permissions": perms, "refuse": refuse, "hash": tree_hash(root, files),
                "bytes": sum(os.path.getsize(os.path.join(root, f)) for f in files)}
        return plan, stage
    except BaseException:
        _rmtree_force(stage)
        raise


# ================================================================ the library

def _pack_path(name: str, lib: str) -> str:
    if not NAME_RX.match(name or ""):
        raise PackError(f"{name!r} is not a pack name")
    return os.path.join(lib, name)


def _load_prov(path: str) -> dict:
    try:
        with open(os.path.join(path, PROVENANCE), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_prov(path: str, prov: dict) -> None:
    tmp = os.path.join(path, PROVENANCE + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prov, f, indent=2, sort_keys=True)
    _chmod(tmp, 0o600)
    os.replace(tmp, os.path.join(path, PROVENANCE))


def _prov_for(plan: dict, enabled: bool, installed_at: str | None = None) -> dict:
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    info = plan["info"]
    return {"name": plan["name"], "kind": info["kind"], "source": info["source"], "ref": info.get("ref", ""),
            "commit": info.get("commit", ""), "tree_sha256": plan["hash"], "permissions": plan["permissions"],
            "skills": [{"name": s["name"], "description": s["description"], "dir": s["dir"], "file": s["file"],
                        "format": s["kind"]} for s in plan["skills"]],
            "installed_at": installed_at or now, "updated_at": now, "enabled": enabled, "review": "passed"}


def _check_plan(plan: dict, allow: set[str]) -> None:
    refuse = plan["refuse"]
    if refuse:
        raise PackError("refused: " + "; ".join(refuse[:6]) + (f"; and {len(refuse) - 6} more" if len(refuse) > 6 else ""))
    bad = [p for p in plan["permissions"] if p not in PERMISSIONS]
    if bad:
        raise PackError("unknown permissions " + ", ".join(bad))


def preview(src: str, ref: str = "") -> dict:
    """What installing src would do, for the confirmation: raises PackError if the pack would be refused."""
    plan, stage = inspect(src, ref)
    try:
        _check_plan(plan, set())
        return {"name": plan["name"], "skills": [s["name"] for s in plan["skills"]], "permissions": plan["permissions"],
                "files": len(plan["files"]), "kind": plan["info"]["kind"], "source": plan["info"]["source"],
                "commit": plan["info"].get("commit", "")}
    finally:
        _rmtree_force(stage)


def add(src: str, ref: str = "", lib: str | None = None, approve=None, enabled: bool = True) -> dict:
    """Install a pack. approve(summary: str) -> bool is asked once, after the review passes and before anything is
    written (None = the caller already has the user's yes). Raises PackError for bad packs and refused approvals."""
    lib = lib or library_dir()
    plan, stage = inspect(src, ref)
    try:
        _check_plan(plan, set())
        with _lock:
            _ensure_library(lib)
            dest = _pack_path(plan["name"], lib)
            if os.path.exists(dest):
                raise PackError(f"{plan['name']} is already installed; use update, or remove it first")
            summary = describe(plan)
            if approve is not None and not approve(summary):
                raise PackError("not installed: you said no")
            tmp = tempfile.mkdtemp(prefix=".incoming-", dir=lib)
            try:
                shutil.copytree(plan["root"], os.path.join(tmp, "p"), symlinks=True)
                _write_prov(os.path.join(tmp, "p"), _prov_for(plan, enabled))
                os.replace(os.path.join(tmp, "p"), dest)
            finally:
                _rmtree_force(tmp)
        return _load_prov(dest)
    finally:
        _rmtree_force(stage)


def describe(plan: dict) -> str:
    perms = ", ".join(plan["permissions"]) or "none"
    where = plan["info"]["source"] + (f" @ {plan['info']['commit'][:10]}" if plan["info"].get("commit") else "")
    names = ", ".join(s["name"] for s in plan["skills"])
    return f"Install skill pack {plan['name']} ({names}) from {where}. {len(plan['files'])} files. Permissions: {perms}."


def update(name: str, lib: str | None = None, approve=None) -> dict:
    """Fetch the pack's source again. Same tree: nothing changes. Different: review, then swap (the old copy is kept
    until the new one is in place). Permissions that are new need approve(summary) to say yes."""
    lib = lib or library_dir()
    with _lock:
        path = _pack_path(name, lib)
        old = _load_prov(path)
        if not old:
            raise PackError(f"{name} is not an installed pack")
        if old["kind"] == "file" and not os.path.exists(old["source"]):
            raise PackError(f"the source file {old['source']} is gone")
        plan, stage = inspect(old["source"], old.get("ref", ""))
        try:
            _check_plan(plan, set())
            if plan["hash"] == old["tree_sha256"]:
                return {**old, "changed": False}
            new = [p for p in plan["permissions"] if p not in old.get("permissions", [])]
            if new:
                msg = f"Update {name}: it now also asks for {', '.join(new)}. " + describe(plan)
                if approve is None:
                    raise NeedsApproval(msg)
                if not approve(msg):
                    raise PackError("not updated: you said no")
            plan["name"] = name
            tmp = tempfile.mkdtemp(prefix=".incoming-", dir=lib)
            try:
                shutil.copytree(plan["root"], os.path.join(tmp, "p"), symlinks=True)
                _write_prov(os.path.join(tmp, "p"), _prov_for(plan, old.get("enabled", True), old.get("installed_at")))
                backup = os.path.join(tmp, "old")
                os.replace(path, backup)
                try:
                    os.replace(os.path.join(tmp, "p"), path)
                except OSError:
                    os.replace(backup, path)
                    raise
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        return {**_load_prov(path), "changed": True}


def remove(name: str, lib: str | None = None, approve=None) -> None:
    """Delete an installed pack. Only folders that carry our provenance file are ever deleted."""
    lib = lib or library_dir()
    with _lock:
        path = _pack_path(name, lib)
        if not _load_prov(path):
            raise PackError(f"{name} is not an installed pack")
        if os.path.islink(path):
            raise PackError(f"{name} is a link; not touching it")
        if approve is not None and not approve(f"Remove skill pack {name}. This deletes its files."):
            raise PackError("not removed: you said no")
        shutil.rmtree(path)


def set_enabled(name: str, on: bool, lib: str | None = None) -> dict:
    lib = lib or library_dir()
    with _lock:
        path = _pack_path(name, lib)
        prov = _load_prov(path)
        if not prov:
            raise PackError(f"{name} is not an installed pack")
        prov["enabled"] = on
        _write_prov(path, prov)
        return prov


def installed(lib: str | None = None) -> list[dict]:
    lib = lib or library_dir()
    out = []
    try:
        names = sorted(os.listdir(lib))
    except OSError:
        return out
    for n in names:
        p = os.path.join(lib, n)
        prov = _load_prov(p) if os.path.isdir(p) and not n.startswith(".") else {}
        if prov:
            prov["path"] = p
            out.append(prov)
    return out


# ================================================================ use by the assistant

def find(query: str, n: int = 3, lib: str | None = None) -> list[dict]:
    """Enabled skills whose name or description share words with the query: [{pack, name, description, path}].
    The assistant reads `path` (a SKILL.md) when it takes one."""
    words = {w for w in re.findall(r"[a-z0-9]{3,}", query.lower())}
    scored = []
    for prov in installed(lib):
        if not prov.get("enabled", True):
            continue
        for s in prov.get("skills", []):
            hay = set(re.findall(r"[a-z0-9]{3,}", (s["name"] + " " + s["description"]).lower()))
            score = len(words & hay) + (3 if s["name"] in query.lower() else 0)
            if score:
                path = os.path.join(prov["path"], s["file"])
                scored.append((score, {"pack": prov["name"], "name": s["name"], "description": s["description"], "path": path}))
    return [x for _, x in sorted(scored, key=lambda t: -t[0])[:n]]


# ================================================================ voice: "install skill from ..." behind a confirm

_pending: dict = {}


def voice_prepare(src: str) -> str:
    """Review the pack and keep it waiting for a yes. Returns what to say. Nothing is installed here."""
    src = src.strip().strip("\"'").strip()
    try:
        p = preview(src)
    except PackError as e:
        _pending.clear()
        return f"I won't install that: {e}"
    _pending.update({"src": src, "name": p["name"], "perms": p["permissions"], "hash_commit": p["commit"],
                     "until": time.time() + 120})
    perms = ", ".join(p["permissions"]) or "no special permissions"
    return (f"Skill pack {p['name']} passed the review: {len(p['skills'])} skill(s), {p['files']} files, {perms}. "
            f"Say 'confirm skill install' to install it.")


def voice_confirm(lib: str | None = None) -> str:
    """Install what voice_prepare reviewed, if it is still waiting. Reviews again: the source may have changed."""
    pend = dict(_pending)
    _pending.clear()
    if not pend or time.time() > pend.get("until", 0):
        return "There is no skill install waiting for a yes."
    try:
        p = preview(pend["src"])
        if p["permissions"] != pend["perms"] or p["commit"] != pend["hash_commit"]:
            return "The pack changed since I reviewed it. Ask me to install it again."
        add(pend["src"], lib=lib)
    except PackError as e:
        return f"I couldn't install it: {e}"
    return f"Installed skill pack {pend['name']}."


def voice_cancel() -> bool:
    had = bool(_pending)
    _pending.clear()
    return had


# ================================================================ command line

def _ask(summary: str) -> bool:
    if not sys.stdin.isatty():
        return False
    return input(summary + " Go ahead? [y/N] ").strip().lower() in ("y", "yes")


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    yes = "--yes" in argv or "-y" in argv
    ref = ""
    for i, a in enumerate(argv):
        if a == "--ref" and i + 1 < len(argv):
            ref = argv[i + 1]
            args = [x for x in args if x != ref]
    approve = (lambda s: True) if yes else _ask
    cmd, rest = (args[0] if args else "list"), args[1:]
    try:
        if cmd == "add" and rest:
            prov = add(rest[0], ref=ref, approve=approve)
            print(f"installed {prov['name']} ({', '.join(s['name'] for s in prov['skills'])}); "
                  f"permissions: {', '.join(prov['permissions']) or 'none'}")
        elif cmd == "update":
            for p in ([_load_prov(_pack_path(rest[0], library_dir()))] if rest else installed()):
                if not p:
                    raise PackError(f"{rest[0]} is not an installed pack")
                try:
                    r = update(p["name"], approve=approve)
                    print(f"{p['name']}: {'updated' if r['changed'] else 'already up to date'}")
                except (PackError, NeedsApproval) as e:
                    print(f"{p['name']}: {e}")
        elif cmd in ("remove", "rm", "uninstall") and rest:
            remove(rest[0], approve=approve)
            print(f"removed {rest[0]}")
        elif cmd in ("enable", "disable") and rest:
            set_enabled(rest[0], cmd == "enable")
            print(f"{rest[0]} {cmd}d")
        elif cmd == "show" and rest:
            print(json.dumps(_load_prov(_pack_path(rest[0], library_dir())) or {"error": "not installed"}, indent=2))
        elif cmd in ("list", "ls"):
            rows = installed()
            for p in rows:
                print(f"{'on ' if p.get('enabled', True) else 'off'} {p['name']:<24} {p['kind']:<5} "
                      f"{', '.join(p['permissions']) or '-':<28} {p['source']}")
            if not rows:
                print("no skill packs installed")
        else:
            print(__doc__.split("\n\n")[0])
            return 2
    except NeedsApproval as e:
        print(e.summary + " (run with --yes to accept)")
        return 1
    except PackError as e:
        print(f"error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
