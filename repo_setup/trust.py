"""Trust scanner for repo setup. Static only: nothing in a cloned repo is executed or imported.

    scan_meta(ref, releases=None, lookalike=None) -> TrustReport   score from GitHub facts (no network here)
    scan_tree(dir, ref=None)                       -> list[Flag]   suspicious lines in the cloned files
    rescore(report)                                -> TrustReport  lower the score for tree flags, set level
    warnings(report)                               -> list[str]    plain-English lines for the plan card
    needs_container(report)                        -> bool         block flag or low trust: container only

Flags carry file, line and the offending text (trimmed), plus a full plain sentence in `why`.
Severity: block = looks like hidden code or credential theft (refuse unless the user says "run anyway",
and then container only); warn = runs remote code, post-install code or touches the system; info = worth a look.
A well known repo is never whitelisted: its flags are shown and the user decides.
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

from .model import Flag, RepoRef, TrustReport

RUN_ANYWAY = "run anyway"
MAX_FLAGS = 12
MAX_PER_ID = 3
MAX_FILES = 3000
MAX_FILE_BYTES = 512 * 1024
MAX_LINE = 4000
MINIFIED_BYTES = 50 * 1024
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "site-packages", ".tox", ".mypy_cache"}
_SEV_RANK = {"block": 0, "warn": 1, "info": 2}

# plain sentences. {file}:{line} is filled in per flag.
WHY = {
    "curl_pipe_sh": "It runs a script from the internet during install: {file}:{line}",
    "curl_pipe_doc": "The docs tell you to run a script from the internet: {file}:{line}",
    "iex_download": "It downloads and runs PowerShell code from the internet: {file}:{line}",
    "base64_exec": "It decodes hidden text and runs it: {file}:{line}",
    "ps_encoded": "It runs an encoded PowerShell command: {file}:{line}",
    "npm_lifecycle": "It runs code after install (postinstall): {file}:{line}",
    "npm_lifecycle_benign": "It runs a build step after install (looks routine): {file}:{line}",
    "dep_url": "A dependency comes from a web address, not the package registry: {file}:{line}",
    "py_build_exec": "Its Python build script runs commands or downloads things at install: {file}:{line}",
    "py_build_sub": "Its Python build script starts other programs at install: {file}:{line}",
    "py_backend": "It uses a custom Python build backend: {file}:{line}",
    "build_rs_net": "Its Rust build script runs programs or downloads things at build: {file}:{line}",
    "build_rs_tool": "Its Rust build script calls a build tool (looks routine): {file}:{line}",
    "cargo_patch_git": "It swaps a Rust dependency for one from a git address: {file}:{line}",
    "make_fetch": "A build file downloads from the internet: {file}:{line}",
    "docker_add_http": "Its Dockerfile pulls a file from a web address with ADD: {file}:{line}",
    "docker_privileged": "It asks for extra container power (privileged, host network or docker socket): {file}:{line}",
    "docker_chmod777": "Its Dockerfile makes files writable by everyone: {file}:{line}",
    "obfuscated_exec": "Looks obfuscated. I won't run it unless you say 'run anyway' and accept container-only: {file}:{line}",
    "hex_blob": "It contains a long run of hex-escaped text, which can hide code: {file}:{line}",
    "packed_js": "It contains packed script (eval of a packed function): {file}:{line}",
    "minified_script": "An install or tool script is one huge minified line, so it cannot be read: {file}:{line}",
    "big_script": "An install or tool script is too big for me to check: {file}",
    "exfil_shape": "It reads credentials and sends data out in the same place. Looks like theft: {file}:{line}",
    "cred_path": "It touches a credentials folder or browser profile: {file}:{line}",
    "binary_committed": "A compiled program is stored in the repo itself: {file}",
    "binary_expected": "A compiled program ships in a bin/release/test folder: {file}",
    "sudo_system": "It uses admin rights or writes to system folders: {file}:{line}",
    "persistence": "It changes startup, scheduled jobs or shell settings: {file}:{line}",
    "more_flags": "{text}",
    # repo facts
    "lookalike": "A much more popular repo has almost the same name: {text}. Did you mean that one?",
    "archived": "This repo is archived. It is read-only and no longer maintained.",
    "new_repo": "This repo is new and has {stars} stars. Be careful.",
    "low_stars": "Few people use this repo yet ({stars} stars).",
    "no_license": "This repo has no licence, so you have no clear right to use it.",
    "other_license": "Its licence is not a standard open-source one ({license}). Check the terms.",
    "is_fork": "This repo is a fork of another project.",
}

_BENIGN_LIFECYCLE = re.compile(
    r"^\s*(?:npx\s+)?(?:husky(?:\s+install)?(?:\s+\S+)?|tsc(?:\s+[-\w./=]+)*|node-gyp\s+rebuild|patch-package|prisma\s+generate"
    r"|electron-builder\s+install-app-deps|only-allow\s+\w+|is-ci\s*\|\|\s*husky(?:\s+install)?"
    r"|(?:npm|pnpm|yarn|bun)(?:\s+run)?\s+(?:build|compile|prepare|build:\w+)|(?:vite|rollup|webpack|esbuild|tsup|unbuild)(?:\s+build)?(?:\s+[-\w./=]+)*"
    r"|(?:lefthook|simple-git-hooks)(?:\s+install)?)\s*$", re.I)
_RISKY_BODY = re.compile(r"(?i)\b(?:curl|wget|eval|base64|powershell|certutil|bitsadmin)\b|node\s+-e\b|python3?\s+-c\b|https?://|\|\s*(?:ba)?sh\b")

# ---- patterns, compiled once
_INTERP_END = r"(?:\s+-)?(?=\s*(?:$|[;&|)]))"
_CURL_PIPE = re.compile(
    r"\b(?:curl|wget|fetch)\b[^\n|;]*?\|\s*(?:sudo\s+(?:-\S+\s+)*)?(?:(?:ba|z|da|k)?sh\b|(?:python[23]?|perl|ruby|node)" + _INTERP_END + r")"
    r"|(?:^|[\s;&|(])(?:(?:ba|z)?sh|source|\.)\s+(?:-c\s+)?[\"']?(?:\$\(|<\()\s*(?:curl|wget)\b"
    r"|\b(?:eval|source)\s+[\"']?\$\(\s*(?:curl|wget)\b", re.I)
_BASE64_EXEC = re.compile(
    r"base64\s+(?:-d|-D|--decode)\b[^\n]*\|\s*(?:sudo\s+)?(?:(?:ba|z|da)?sh\b|python[23]?\b|perl\b)"
    r"|\beval\s+[\"']?\$\([^)]*base64\s+(?:-d|-D|--decode)", re.I)
_IEX = re.compile(
    r"\b(?:iex|invoke-expression)\b[^\n]*\b(?:iwr|irm|invoke-webrequest|invoke-restmethod|downloadstring)\b"
    r"|\b(?:iwr|irm|invoke-webrequest|invoke-restmethod)\b[^\n|]*\|\s*(?:iex|invoke-expression)\b"
    r"|downloadstring\([^)]*\)\s*\|\s*iex", re.I)
_PS_ENC = re.compile(r"\bpowershell(?:\.exe)?\b[^\n]*\s-(?:e|ec|enc|encodedcommand)\s+[A-Za-z0-9+/=]{20,}", re.I)
_OBF_CALL = re.compile(
    r"\b(?:eval|exec)\s*\(\s*(?:base64\.b64decode|b64decode|atob|zlib\.decompress|codecs\.decode|bytes\.fromhex|marshal\.loads"
    r"|binascii\.a2b_base64|bytearray\.fromhex|Buffer\.from\([^)]*base64)"
    r"|\bexec\s*\(\s*compile\s*\(\s*(?:base64|zlib)|\bnew\s+Function\s*\(\s*atob\b", re.I)
_EVAL_OR_EXEC = re.compile(r"\b(?:eval|exec|system|popen)\s*\(", re.I)
_BLOB = re.compile(r"[A-Za-z0-9+/]{200,}={0,2}")
_DATA_URI = re.compile(r"data:[\w/+.-]+;base64,", re.I)
_HEX_RUN = re.compile(r"(?:\\x[0-9a-fA-F]{2}){16,}")
_PACKED = re.compile(r"eval\s*\(\s*function\s*\(\s*p\s*,\s*a\s*,\s*c\s*,\s*k\s*,\s*e\s*,")
_PY_EXEC = re.compile(r"\bos\.system\b|\burllib\b|\burlopen\b|\brequests\.(?:get|post|put)\b|\bexec\s*\(|\beval\s*\(|\b(?:curl|wget)\b|\bsocket\b|\bpty\.spawn\b")
_PY_SUB = re.compile(r"\bsubprocess\.\w+|\bos\.popen\b")
_RS_NET = re.compile(r"\breqwest\b|\bureq\b|\bcurl\b|\bwget\b|\bTcpStream\b|\bdownload\b|\bhyper\b|\bisahc\b", re.I)
_RS_CMD = re.compile(r"Command::new\(\s*([^)]*)\)")
_RS_TOOLS = re.compile(r"[\"'](?:pkg-config|cc|c\+\+|gcc|g\+\+|clang|clang\+\+|cmake|git|rustc|cargo|protoc|make|nasm|ar|python3?)[\"']")
_DL = re.compile(r"\b(?:curl|wget)\b|\bInvoke-WebRequest\b|\bBitsTransfer\b|\bcertutil\b[^\n]*-urlcache", re.I)
_ADD_HTTP = re.compile(r"^\s*ADD\s+(?:--\S+\s+)*https?://", re.I)
_PRIV = re.compile(r"--privileged\b|\bprivileged:\s*true\b|\bnetwork_mode:\s*[\"']?host\b|--net(?:work)?[= ]host\b|/var/run/docker\.sock"
                   r"|--cap-add[= ](?:ALL|SYS_ADMIN)\b|\bpid:\s*[\"']?host\b", re.I)
_CHMOD777 = re.compile(r"\bchmod\s+(?:-R\s+)?(?:a\+rwx|0?777)\b", re.I)
_SUDO = re.compile(r"(?<![\w./-])(?:sudo|pkexec|doas)\b(?!\s+(?:-n\s+)?(?:true|-v|-k)\b)|\bsu\s+-c\b|Start-Process[^\n]*-Verb\s+RunAs", re.I)
_SYSWRITE = re.compile(
    r"(?:>>?|\btee(?:\s+-a)?|\bcp(?:\s+-\S+)*[^\n;|&]*?|\bmv[^\n;|&]*?|\binstall(?:\s+-\S+)*[^\n;|&]*?|\bln\s+-\S*s\S*[^\n;|&]*?)\s+[\"']?"
    r"(?:/etc|/usr|/opt|/boot|/lib|/lib64|/bin|/sbin|/var/lib|/Library|[A-Za-z]:\\Windows|[A-Za-z]:\\Program Files)\b"
    r"|\bchmod\s+(?:-R\s+)?(?:a\+rwx|0?777)\b|\bchown\s+(?:-R\s+)?root\b", re.I)
_PERSIST = re.compile(
    r"\bsystemctl\s+(?!--user)(?:enable|start|restart|daemon-reload|mask)\b|\bcrontab\b|/etc/cron|\bschtasks\b[^\n]*/create"
    r"|(?:>>|\btee\s+-a)\s*[\"']?(?:~|\$HOME|\$\{HOME\})?/?[^\s\"']*(?:\.bashrc|\.zshrc|\.profile|\.bash_profile|\.zprofile|config\.fish|\.xprofile|\.bash_aliases)\b"
    r"|\bSet-ItemProperty\b[^\n]*\\CurrentVersion\\Run|\breg\s+add\b[^\n]*\\CurrentVersion\\Run|\bsetx\s+/M\b", re.I)
_CRED = re.compile(
    r"(?:~|\$HOME|\$\{HOME\}|%USERPROFILE%|%APPDATA%|%LOCALAPPDATA%|/home/\w+|/Users/\w+|expanduser\([^)]*\)|Path\.home\(\)\s*/?)[\"'/\\ ]*"
    r"\.?(?:ssh|aws|gnupg|kube|netrc|npmrc|pypirc|git-credentials|bash_history|config/(?:google-chrome|chromium|BraveSoftware|microsoft-edge|opera)|mozilla|Google/Chrome)\b"
    r"|\bid_(?:rsa|ed25519|ecdsa)\b|\bLogin Data\b|\bwallet\.dat\b|\bcookies\.sqlite\b|\blogins\.json\b|\bkey[34]\.db\b|\.aws/credentials|User Data/Default"
    r"|\b(?:MetaMask|Exodus)\b|Local Storage/leveldb", re.I)
_NET_SEND = re.compile(
    r"requests\.(?:post|put)|\burlopen\(|http\.client|\bcurl\b[^\n]*(?:\s-d\b|--data|\s-F\b|--form|\s-T\b|--upload-file)|\bwget\b[^\n]*--post"
    r"|\bfetch\(|axios\.(?:post|put)|XMLHttpRequest|socket\.(?:create_connection|connect)|\bnc\s+-|Invoke-WebRequest|Invoke-RestMethod"
    r"|discord(?:app)?\.com/api/webhooks|api\.telegram\.org|pastebin|transfer\.sh|ngrok|\bscp\b|\bsftp\b|\brsync\b[^\n]*@", re.I)
_NET_NEAR = 25

_DOC_EXT = {".md", ".markdown", ".rst", ".txt", ".adoc"}
_SHELL_EXT = {".sh", ".bash", ".zsh", ".fish", ".ps1", ".psm1", ".bat", ".cmd", ".command", ".mk"}
_SHELL_NAMES = {"makefile", "gnumakefile", "justfile", "taskfile.yml", "taskfile.yaml", "rakefile", "build", "configure", "install"}
_CODE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rb", ".pl", ".php", ".go", ".rs", ".java", ".kt", ".cs", ".lua",
             ".c", ".cc", ".cpp", ".h", ".hpp", ".swift", ".vbs", ".psd1", ".gradle", ".groovy"}
_CFG_EXT = {".json", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".in", ".gyp", ".cmake"}
_SCRIPT_DIRS = {"scripts", "script", "bin", "install", "tools", "tool", "hooks", "setup", ".husky"}
_SCRIPT_NAME = re.compile(r"(?i)^(?:pre|post)?install|^setup|^bootstrap")
_BUNDLE_DIRS = {"dist", "build", "vendor", "public", "static", "assets", "out", "umd", "min"}
_BIN_OK_DIRS = {"bin", "release", "releases", "dist", "lib", "libs", "vendor", "third_party", "prebuilt"}
_BIN_TEST_DIRS = {"test", "tests", "testdata", "fixtures", "examples", "example", "samples"}
_NPM_LIFECYCLE = ("preinstall", "install", "postinstall", "prepare", "prepublish")
_NPM_DEPS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
_BENIGN_BACKENDS = ("setuptools", "hatchling", "poetry", "flit_core", "flit", "maturin", "pdm", "scikit_build_core", "mesonpy",
                    "uv_build", "hatch", "wheel", "pbr", "sipbuild", "enscons")
_CI_DIRS = {".circleci"}
_CI_NAMES = {".gitlab-ci.yml", ".travis.yml", "azure-pipelines.yml", "appveyor.yml"}


def _kind(rel: Path) -> str:
    name = rel.name.lower()
    ext = rel.suffix.lower()
    parts = [p.lower() for p in rel.parts[:-1]]
    if parts[:2] == [".github", "workflows"] or (_CI_DIRS & set(parts)) or name in _CI_NAMES:
        return "ci"
    if name == "dockerfile" or name.startswith("dockerfile.") or ext == ".dockerfile" or name.startswith(("docker-compose", "compose.")):
        return "docker"
    if ext in _DOC_EXT:
        return "doc"
    if ext in _SHELL_EXT or name in _SHELL_NAMES:
        return "shell"
    if ext in _CODE_EXT:
        return "code"
    if ext in _CFG_EXT:
        return "config"
    if not ext and _SCRIPT_NAME.match(name):
        return "shell"
    return ""


def _is_script_like(rel: Path) -> bool:
    return any(p.lower() in _SCRIPT_DIRS for p in rel.parts[:-1]) or bool(_SCRIPT_NAME.match(rel.name))


def _is_bundle(rel: Path) -> bool:
    n = rel.name.lower()
    return ".min." in n or ".bundle." in n or bool(_BUNDLE_DIRS & {p.lower() for p in rel.parts[:-1]})


def _trim(text: str, n: int = 160) -> str:
    text = " ".join(text.strip().split())
    return text if len(text) <= n else text[: n - 1] + "…"


class _Collector:
    def __init__(self):
        self.items: list[Flag] = []
        self._seen: set[tuple] = set()

    def add(self, fid: str, sev: str, rel: str, line: int, text: str):
        key = (fid, rel, line)
        if key in self._seen:
            return
        self._seen.add(key)
        why = WHY.get(fid, fid).format(file=rel, line=line, text="", stars=0, license="")
        self.items.append(Flag(id=fid, severity=sev, file=rel, line=line, text=_trim(text), why=why))


def _read_text(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:8192]:
        return None
    return raw.decode("utf-8", "replace")


def _binary_kind(path: Path) -> str:
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return ""
    if head[:4] == b"\x7fELF":
        return "ELF"
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe"):
        return "Mach-O"
    if head[:2] == b"MZ" and len(head) > 0x40:
        off = int.from_bytes(head[0x3C:0x40], "little")
        if 0 < off < len(head) - 4 and head[off:off + 4] == b"PE\x00\x00":
            return "Windows exe"
    return ""


def _walk(root: Path):
    """Breadth first, shallow files first, sorted for stable output. Stops after MAX_FILES files."""
    count = 0
    queue = deque([root])
    while queue:
        d = queue.popleft()
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name not in SKIP_DIRS:
                        queue.append(Path(e.path))
                elif e.is_file(follow_symlinks=False):
                    count += 1
                    if count > MAX_FILES:
                        return
                    p = Path(e.path)
                    yield p, p.relative_to(root)
            except OSError:
                continue


# ---- per-file analysis
def _scan_lines(c: _Collector, rel: Path, relp: str, kind: str, text: str):
    lines = text.splitlines()
    cred_lines: list[int] = []
    net_lines: list[int] = []
    script_like = _is_script_like(rel)
    bundle = _is_bundle(rel)
    name = rel.name.lower()
    in_cargo_patch = False
    for i, raw in enumerate(lines, 1):
        if not raw.strip():
            continue
        line = raw[:MAX_LINE]
        if len(raw) > MINIFIED_BYTES and script_like and kind in ("code", "shell"):
            c.add("minified_script", "warn", relp, i, raw[:120])
        # hidden code: any text file except docs
        if kind != "doc":
            if _BASE64_EXEC.search(line):
                c.add("base64_exec", "block", relp, i, line)
            if _PS_ENC.search(line):
                c.add("ps_encoded", "block", relp, i, line)
            if _OBF_CALL.search(line):
                c.add("obfuscated_exec", "block", relp, i, line)
            elif (not bundle and kind in ("code", "shell") and _EVAL_OR_EXEC.search(raw) and _BLOB.search(raw)
                  and not _DATA_URI.search(raw)):
                c.add("obfuscated_exec", "block", relp, i, line)
            if _HEX_RUN.search(line):
                if _EVAL_OR_EXEC.search(line):
                    c.add("obfuscated_exec", "block", relp, i, line)
                else:
                    c.add("hex_blob", "warn", relp, i, line)
            if kind == "code" and _PACKED.search(raw[:2000]):
                c.add("packed_js", "warn", relp, i, raw[:120])
        if kind == "ci":
            continue
        # remote code
        if _CURL_PIPE.search(line):
            c.add("curl_pipe_doc" if kind == "doc" else "curl_pipe_sh", "info" if kind == "doc" else "warn", relp, i, line)
        if kind == "doc":
            continue
        if _IEX.search(line):
            c.add("iex_download", "warn", relp, i, line)
        if kind == "shell":
            if name in ("makefile", "gnumakefile", "justfile", "taskfile.yml", "taskfile.yaml") and _DL.search(line) \
                    and not _CURL_PIPE.search(line):
                c.add("make_fetch", "info", relp, i, line)
            if _SUDO.search(line) or _SYSWRITE.search(line):
                c.add("sudo_system", "warn", relp, i, line)
            if _PERSIST.search(line):
                c.add("persistence", "warn", relp, i, line)
        if kind == "docker":
            if _ADD_HTTP.search(line):
                c.add("docker_add_http", "warn", relp, i, line)
            if _CHMOD777.search(line):
                c.add("docker_chmod777", "warn", relp, i, line)
        if kind in ("docker", "shell") and _PRIV.search(line):
            c.add("docker_privileged", "warn", relp, i, line)
        if kind in ("code", "shell"):
            if _CRED.search(line):
                cred_lines.append(i)
            if _NET_SEND.search(line):
                net_lines.append(i)
        # per-language build hooks
        if name == "setup.py":
            if _PY_EXEC.search(line):
                c.add("py_build_exec", "warn", relp, i, line)
            elif _PY_SUB.search(line):
                c.add("py_build_sub", "info", relp, i, line)
        elif name == "build.rs":
            if _RS_NET.search(line):
                c.add("build_rs_net", "warn", relp, i, line)
            else:
                m = _RS_CMD.search(line)
                if m:
                    tool = bool(_RS_TOOLS.search(m.group(1)))
                    c.add("build_rs_tool" if tool else "build_rs_net", "info" if tool else "warn", relp, i, line)
        elif name == "cargo.toml":
            s = line.strip()
            if s.startswith("["):
                in_cargo_patch = s.startswith("[patch")
            elif in_cargo_patch and re.search(r"\bgit\s*=", s):
                c.add("cargo_patch_git", "warn", relp, i, line)
        elif name == "pyproject.toml":
            m = re.match(r"\s*build-backend\s*=\s*[\"']([^\"']+)", line)
            if m and not m.group(1).replace("-", "_").startswith(_BENIGN_BACKENDS):
                c.add("py_backend", "info", relp, i, line)
            elif re.match(r"\s*backend-path\s*=", line):
                c.add("py_backend", "info", relp, i, line)
    # credentials read near a network send = exfiltration shape
    for ci in cred_lines:
        near = any(abs(ci - ni) <= _NET_NEAR for ni in net_lines)
        c.add("exfil_shape" if near else "cred_path", "block" if near else "warn", relp, ci, lines[ci - 1])


def _scan_package_json(c: _Collector, relp: str, text: str):
    try:
        data = json.loads(text)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    lines = text.splitlines()

    def where(token: str) -> int:
        needle = f'"{token}"'
        for n, ln in enumerate(lines, 1):
            if needle in ln:
                return n
        return 1

    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        for key in _NPM_LIFECYCLE:
            body = scripts.get(key)
            if not isinstance(body, str) or not body.strip():
                continue
            benign = bool(_BENIGN_LIFECYCLE.match(body)) and not _RISKY_BODY.search(body)
            c.add("npm_lifecycle_benign" if benign else "npm_lifecycle", "info" if benign else "warn",
                  relp, where(key), f"{key}: {body}")
    for sect in _NPM_DEPS:
        deps = data.get(sect)
        if isinstance(deps, dict):
            for dep, ver in deps.items():
                if isinstance(ver, str) and re.match(r"(?:https?://|git\+https?://|git://)", ver):
                    c.add("dep_url", "warn", relp, where(dep), f"{dep}: {ver}")


def _size(p: Path) -> str:
    try:
        n = p.stat().st_size
    except OSError:
        return "unknown size"
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


def scan_tree(path, ref: RepoRef | None = None) -> list[Flag]:
    """Static scan of a cloned repo. Never executes anything. Returns <= MAX_FLAGS flags, worst first."""
    root = Path(path)
    c = _Collector()
    if not root.is_dir():
        return []
    for p, rel in _walk(root):
        relp = rel.as_posix()
        parts_l = {x.lower() for x in rel.parts[:-1]}
        bk = _binary_kind(p)  # by magic bytes, whatever the extension
        if bk:
            expected = bool(parts_l & (_BIN_OK_DIRS | _BIN_TEST_DIRS))
            c.add("binary_expected" if expected else "binary_committed", "info" if expected else "warn",
                  relp, 0, f"{bk} program, {_size(p)}")
            continue
        kind = _kind(rel)
        if not kind:
            continue
        text = _read_text(p)
        if text is None:
            if _is_script_like(rel) and kind in ("code", "shell"):
                c.add("big_script", "warn", relp, 0, f"over {MAX_FILE_BYTES // 1024} KB, not read")
            continue
        _scan_lines(c, rel, relp, kind, text)
        if rel.name == "package.json":
            _scan_package_json(c, relp, text)
    return _rank(c.items)


def _rank(flags: list[Flag]) -> list[Flag]:
    flags = sorted(flags, key=lambda f: (_SEV_RANK.get(f.severity, 3), f.file.count("/"), f.file, f.line))
    kept: list[Flag] = []
    per_id: Counter = Counter()
    dropped: Counter = Counter()
    for f in flags:
        if per_id[f.id] >= MAX_PER_ID:
            dropped[f.severity] += 1
            continue
        per_id[f.id] += 1
        kept.append(f)
    room = MAX_FLAGS - (1 if (dropped or len(kept) > MAX_FLAGS) else 0)
    for f in kept[room:]:
        dropped[f.severity] += 1
    kept = kept[:room]
    extra = sum(dropped.values())
    if extra:
        worst = min(dropped, key=lambda s: _SEV_RANK.get(s, 3))
        text = f"{extra} more finding{'s' if extra != 1 else ''} not shown (worst: {worst})"
        kept.append(Flag(id="more_flags", severity="info", file="", line=0, text=text, why=text))
    return kept


# ---- repo facts
_OSI = {"mit", "apache-2.0", "bsd-2-clause", "bsd-3-clause", "bsd-3-clause-clear", "gpl-2.0", "gpl-3.0", "lgpl-2.1", "lgpl-3.0", "agpl-3.0",
        "mpl-2.0", "isc", "unlicense", "cc0-1.0", "zlib", "epl-2.0", "epl-1.0", "bsl-1.0", "0bsd", "artistic-2.0", "eupl-1.2", "ms-pl",
        "postgresql", "ofl-1.1", "ncsa", "mit-0", "apache-1.1"}


def _norm_license(lic) -> str:
    s = lic.strip().lower() if isinstance(lic, str) else ""
    s = s.rstrip("+")
    return re.sub(r"-(?:only|or-later)$", "", s)


def _parse_date(s: str) -> datetime | None:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _level(score: int) -> str:
    return "high" if score >= 70 else "medium" if score >= 40 else "low"


def scan_meta(ref: RepoRef, releases=None, lookalike: str | None = None, now: datetime | None = None) -> TrustReport:
    """Score from GitHub facts. `releases` is the latest-release payload/list (or a bool); `lookalike` is
    "owner/name" of a much more popular repo with almost the same name (the finder decides that)."""
    now = now or datetime.now(timezone.utc)
    score = 50
    signals: list[dict] = []
    flags: list[Flag] = []

    def sig(sid, weight, detail):
        nonlocal score
        score += weight
        signals.append({"id": sid, "weight": weight, "detail": detail})

    def flag(fid, sev, **fmt):
        fmt.setdefault("text", "")
        flags.append(Flag(id=fid, severity=sev, why=WHY[fid].format(**fmt), text=fmt["text"]))

    stars = max(0, int(ref.stars or 0))
    forks = max(0, int(ref.forks or 0))
    if stars:
        sig("stars", min(20, round(5 * math.log10(stars + 1))), f"{stars} stars")
    created = _parse_date(ref.created_at)
    pushed = _parse_date(ref.pushed_at)
    age_days = (now - created).days if created else None
    if age_days is not None and age_days > 365:
        sig("age", 8, f"created {age_days // 365} year(s) ago")
    if pushed is not None and (now - pushed).days < 90:
        sig("recent_push", 7, f"last push {(now - pushed).days} days ago")
    lic = _norm_license(ref.license)
    if not lic:
        sig("no_license", -5, "no licence")
        flag("no_license", "info")
    elif lic in _OSI:
        sig("license", 5, str(ref.license))
    else:
        signals.append({"id": "other_license", "weight": 0, "detail": str(ref.license)})
        flag("other_license", "info", license=ref.license)
    owner_created = _parse_date(ref.owner_created_at)
    if str(ref.owner_type).lower() == "organization" or (owner_created and (now - owner_created).days > 365):
        sig("owner", 5, "organisation or account older than a year")
    if releases:
        sig("releases", 3, "has releases")
    if ref.fork:
        sig("fork", -10, "fork")
        flag("is_fork", "info")
    if ref.archived:
        sig("archived", -15, "archived")
        flag("archived", "warn")
    is_new = age_days is not None and age_days < 30
    if is_new:
        sig("new_repo", -25, f"created {age_days} days ago")
        flag("new_repo", "warn", stars=stars)
    if stars < 10:
        sig("few_stars", -15, f"only {stars} stars")
        if not is_new:
            flag("low_stars", "info", stars=stars)
    if stars >= 1000 and forks / stars < 0.003:
        sig("fork_ratio", -8, f"{forks} forks for {stars} stars")
    if lookalike:
        sig("lookalike", -30, f"looks like {lookalike}")
        flag("lookalike", "warn", text=lookalike)
    score = max(0, min(100, score))
    return TrustReport(score=score, level=_level(score), signals=signals, flags=flags)


def trust_meta(ref: RepoRef, releases=None, lookalike: str | None = None) -> TrustReport:
    """Services.trust_meta hook: facts already on `ref` (the finder fills them), no network here."""
    return scan_meta(ref, releases=releases, lookalike=lookalike)


# ---- combine and explain
def rescore(report: TrustReport) -> TrustReport:
    """Lower the score for tree flags: block -35, each warn -5 (at most -15). Idempotent."""
    old = sum(s.get("weight", 0) for s in report.signals if s.get("id") == "tree_flags")
    sigs = [s for s in report.signals if s.get("id") != "tree_flags"]
    base = report.score - old
    blocks = sum(1 for f in report.flags if f.severity == "block")
    warns = sum(1 for f in report.flags if f.severity == "warn" and f.file)
    w = (-35 if blocks else 0) - min(15, 5 * warns)
    if w:
        sigs.append({"id": "tree_flags", "weight": w, "detail": f"{blocks} blocking and {warns} warning findings in the files"})
    score = max(0, min(100, base + w))
    return TrustReport(score=score, level=_level(score), signals=sigs, flags=list(report.flags))


def needs_container(report: TrustReport, threshold: int = 40) -> bool:
    return any(f.severity == "block" for f in report.flags) or report.score < threshold


def explain(flag: Flag) -> str:
    return flag.why or WHY.get(flag.id, flag.id).format(file=flag.file, line=flag.line, text=flag.text, stars=0, license="")


def warnings(report: TrustReport, limit: int = 6) -> list[str]:
    """Plain lines for the card: worst first, the offending line quoted under each."""
    out: list[str] = []
    if report.level == "low":
        out.append(f"Low trust ({report.score}/100). I would use a container.")
    for f in sorted(report.flags, key=lambda x: _SEV_RANK.get(x.severity, 3)):
        if f.severity == "info" and f.id not in ("curl_pipe_doc", "more_flags"):
            continue
        line = explain(f)
        if f.file and f.text:
            line += f"\n    {f.text}"
        out.append(line)
        if len(out) >= limit:
            break
    return out
