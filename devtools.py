"""Developer helpers: GitHub, a terminal helper, VS Code / Cursor and Docker, as instant commands.

    "any github notifications"          unread notifications as a card
    "pr status" / "did my checks pass"  the pull request of the current project's branch, with checks and reviews
    "open an issue about the login bug" opens GitHub's prefilled new-issue page; the user presses Submit
    "run my dev server"                 detects the command, ASKS FIRST, then starts it in a terminal window
    "explain the last terminal error"   finds the last error (tmux, the dev server log, the clipboard) and explains it
    "open nimbus in cursor"             finds the project folder and opens it in VS Code / Cursor / VSCodium
    "docker status"                     containers on this machine; "restart container x" asks first

Everything that RUNS something raises NeedConfirm first; nimbusd asks the user and calls quick.run again with the
private APPROVED token, which a model-written action cannot forge. Nothing here sends a message or spends money.

OS-specific parts (terminal window, editor binary, process flags) live in small adapter functions at the top, which
read plat() at call time so tests can switch the platform. macOS gets a best-effort version of each.

GitHub needs no setup when the `gh` CLI is logged in. Otherwise a token goes in the file github-token in the Nimbus
config dir (chmod 600; %APPDATA%\\nimbus on Windows) or in GITHUB_TOKEN. The token is never printed or logged.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)

import integrations
import memory

APPROVED = object()  # a.get("approved") is APPROVED: only nimbusd's confirm path can set it (JSON cannot hold it)
NotSetUp = integrations.NotSetUp


class NeedConfirm(Exception):
    """A command would run something on this PC. nimbusd asks the user; on yes it runs `then` again, approved."""

    def __init__(self, summary: str, then: dict) -> None:
        super().__init__(summary)
        self.summary, self.then = summary, then


# ================================================================ platform adapters

def plat() -> str:
    p = sys.platform
    return "win" if p.startswith("win") else "mac" if p == "darwin" else "linux"


def config_dir() -> str:
    home = os.path.expanduser("~")
    if plat() == "win":
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def state_dir() -> str:
    home = os.path.expanduser("~")
    if plat() == "win":
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local"), "nimbus", "state")
    return os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(home, ".local", "state")), "nimbus")


def which(name: str) -> str | None:
    return shutil.which(name)


def _flags() -> dict:
    """No console window flashing up for background helpers on Windows."""
    return {"creationflags": 0x08000000} if plat() == "win" else {}


def run_cmd(argv: list[str], timeout: float = 8, cwd: str | None = None) -> tuple[int, str, str]:
    """Run a command (never through a shell) and return (code, stdout, stderr); never raises."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd,
                           encoding="utf-8", errors="replace", **_flags())
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", f"{argv[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timed out"
    except OSError as e:
        return 126, "", str(e)


def spawn(argv: list[str], cwd: str | None = None) -> None:
    """Start a program that keeps running on its own, detached from Nimbus."""
    if plat() == "win":
        subprocess.Popen(argv, cwd=cwd, creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | NEW_PROCESS_GROUP
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(argv, cwd=cwd, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_url(url: str) -> None:
    p = plat()
    if p == "win":
        os.startfile(url)  # type: ignore[attr-defined]  # noqa: S606
    else:
        spawn(["open" if p == "mac" else "xdg-open", url])


# ---- terminal window

LINUX_TERMINALS = [  # (binary, arguments placed before the command, how the working dir is given)
    ("kitty", ["--directory", "{cwd}"]), ("alacritty", ["--working-directory", "{cwd}", "-e"]),
    ("foot", ["--working-directory={cwd}"]), ("wezterm", ["start", "--cwd", "{cwd}", "--"]),
    ("ghostty", ["--working-directory={cwd}", "-e"]), ("gnome-terminal", ["--working-directory={cwd}", "--"]),
    ("konsole", ["--workdir", "{cwd}", "-e"]), ("xfce4-terminal", ["--working-directory={cwd}", "-x"]),
    ("xterm", ["-e"]), ("x-terminal-emulator", ["-e"]),
]


def _posix_script(cmd: list[str], cwd: str, log: str) -> str:
    """cd, run the command with its output also saved to the log, then keep the shell open so the user sees the end."""
    return (f"cd {shlex.quote(cwd)} && {shlex.join(cmd)} 2>&1 | tee {shlex.quote(log)}; "
            f"echo; echo '[Nimbus: the command ended]'; exec \"${{SHELL:-sh}}\"")


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def terminal_argv(cmd: list[str], cwd: str, log: str) -> list[str] | None:
    """The argv that opens a terminal window running cmd in cwd and logging to log; None when no terminal is found."""
    p = plat()
    if p == "win":
        inner = (f"Set-Location -LiteralPath {_ps_quote(cwd)}; & {' '.join(_ps_quote(c) for c in cmd)} 2>&1 "
                 f"| Tee-Object -FilePath {_ps_quote(log)}")
        shell = which("pwsh") or which("powershell") or "powershell"
        base = [shell, "-NoExit", "-Command", inner]
        return [which("wt") or which("wt.exe"), "-d", cwd] + base if (which("wt") or which("wt.exe")) else base
    script = _posix_script(cmd, cwd, log)
    if p == "mac":
        esc = script.replace("\\", "\\\\").replace('"', '\\"')
        return ["osascript", "-e", f'tell application "Terminal" to do script "{esc}"',
                "-e", 'tell application "Terminal" to activate']
    pref = os.environ.get("TERMINAL", "")
    names = ([os.path.basename(pref)] if pref else []) + [t[0] for t in LINUX_TERMINALS]
    table = dict(LINUX_TERMINALS)
    for name in names:
        if not which(name):
            continue
        pre = [a.format(cwd=cwd) for a in table.get(name, ["-e"])]
        return [which(name) or name] + pre + ["sh", "-c", script]
    return None


def open_terminal(cmd: list[str], cwd: str, log: str) -> bool:
    argv = terminal_argv(cmd, cwd, log)
    if not argv:
        return False
    os.makedirs(os.path.dirname(log), exist_ok=True)
    spawn(argv, cwd=cwd)
    return True


# ---- editors

EDITOR_NAMES = {"code": "code", "vscode": "code", "vs code": "code", "visual studio code": "code",
                "cursor": "cursor", "vscodium": "codium", "codium": "codium"}
EDITOR_LABEL = {"code": "VS Code", "cursor": "Cursor", "codium": "VSCodium"}


def _editor_candidates(ed: str) -> list[str]:
    p, home = plat(), os.path.expanduser("~")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    if p == "win":
        return {"code": [os.path.join(local, "Programs", "Microsoft VS Code", "bin", "code.cmd"),
                         os.path.join(pf, "Microsoft VS Code", "bin", "code.cmd")],
                "cursor": [os.path.join(local, "Programs", "cursor", "resources", "app", "bin", "cursor.cmd")],
                "codium": [os.path.join(local, "Programs", "VSCodium", "bin", "codium.cmd")]}[ed]
    if p == "mac":
        return {"code": ["/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code"],
                "cursor": ["/Applications/Cursor.app/Contents/Resources/app/bin/cursor"],
                "codium": ["/Applications/VSCodium.app/Contents/Resources/app/bin/codium"]}[ed]
    return {"code": ["/usr/bin/code", "/usr/share/code/bin/code", "/snap/bin/code"],
            "cursor": [os.path.join(home, ".local", "bin", "cursor"), "/opt/cursor/cursor"],
            "codium": ["/usr/bin/codium"]}[ed]


def editor_binary(ed: str) -> str | None:
    found = which(ed)
    if found:
        return found
    return next((c for c in _editor_candidates(ed) if os.path.isfile(c)), None)


def editor_argv(ed: str, path: str) -> list[str] | None:
    b = editor_binary(ed)
    if not b:
        return None
    if plat() == "win" and b.lower().endswith((".cmd", ".bat")):
        if re.search(r'[&|<>^%"!]', path):  # cmd.exe would read these as commands (a folder named "x&calc"): refuse
            return None
        return ["cmd", "/c", b, path]
    return [b, path]


def installed_editors() -> list[str]:
    return [e for e in ("cursor", "code", "codium") if editor_binary(e)]


# ================================================================ projects and git

def _cfg() -> dict:
    try:
        with open(os.path.join(config_dir(), "config.json"), encoding="utf-8") as f:
            return (json.load(f).get("dev") or {})
    except (OSError, ValueError, AttributeError):
        return {}


def project_roots() -> list[str]:
    home = os.path.expanduser("~")
    roots = [os.path.expanduser(r) for r in _cfg().get("roots", []) if isinstance(r, str)]
    for d in ("Projects", "projects", "dev", "Dev", "code", "Code", "src", "repos", "workspace", "source/repos",
              "Documents/GitHub", "Documents/Projects", "GitHub"):
        roots.append(os.path.join(home, d))
    if plat() == "linux":
        import glob
        roots += glob.glob("/mnt/*/Projects") + glob.glob("/media/*/*/Projects") + glob.glob("/run/media/*/*/Projects")
    elif plat() == "win":
        roots += [f"{c}:\\{d}" for c in "CDEFG" for d in ("Projects", "dev", "code", "src")]
    seen: list[str] = []
    for r in roots:
        if r not in seen and os.path.isdir(r):
            seen.append(r)
    return seen


MARKERS = (".git", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "manage.py", "pom.xml", "Makefile", "index.html")
SKIP = {"node_modules", ".git", "__pycache__", "venv", ".venv", "dist", "build", "target"}


def _is_project(path: str) -> bool:
    return any(os.path.exists(os.path.join(path, m)) for m in MARKERS)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def list_projects(limit: int = 800) -> list[str]:
    out: list[str] = []
    for root in project_roots():
        try:
            level1 = sorted(os.scandir(root), key=lambda e: e.name.lower())
        except OSError:
            continue
        for e in level1:
            if not e.is_dir() or e.name in SKIP or e.name.startswith("."):
                continue
            if _is_project(e.path):
                out.append(e.path)
                continue
            try:  # a folder of projects: one more level
                for e2 in os.scandir(e.path):
                    if e2.is_dir() and e2.name not in SKIP and not e2.name.startswith(".") and _is_project(e2.path):
                        out.append(e2.path)
            except OSError:
                pass
            if len(out) >= limit:
                return out
    return out


def find_projects(query: str) -> list[str]:
    """Project folders whose name fits what was said ("nick flix" finds NickFlix Website), best match first."""
    q = _norm(query)
    if not q:
        return []
    words = [_norm(w) for w in query.split() if _norm(w)]
    scored = []
    for p in list_projects():
        n = _norm(os.path.basename(p))
        if n == q:
            s = 0
        elif n.startswith(q):
            s = 1
        elif q in n:
            s = 2
        elif all(w in n for w in words):
            s = 3
        else:
            continue
        scored.append((s, len(n), p))
    return [p for _, _, p in sorted(scored)]


def check_project(text: str) -> str:
    """Answer to "which project?": a folder path or a project name. Returns the folder; raises ValueError."""
    t = text.strip().strip("\"'")
    path = os.path.expanduser(t)
    if os.path.isdir(path):
        return os.path.abspath(path)
    hits = find_projects(t)
    if not hits:
        raise ValueError(f"I can't find a project called {t}")
    return hits[0]


def current_project() -> str | None:
    p = memory.slot("dev_project")
    return p if p and os.path.isdir(p) else None


def _git(path: str, *args: str) -> str:
    rc, out, _ = run_cmd(["git", "-C", path, *args], timeout=6)
    return out.strip() if rc == 0 else ""


def git_remote(path: str) -> tuple[str, str] | None:
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", _git(path, "remote", "get-url", "origin"))
    return (m.group(1), m.group(2)) if m else None


def git_branch(path: str) -> str:
    return _git(path, "rev-parse", "--abbrev-ref", "HEAD")


def need_project() -> str:
    p = current_project()
    if not p:
        raise NeedProject()
    return p


class NeedProject(Exception):
    """No current project is known: quick turns this into a question that saves the answer."""


# ================================================================ GitHub

API = "https://api.github.com"


def token_path() -> str:
    return os.path.join(config_dir(), "github-token")


def save_token(token: str) -> str:
    """Store a token for the user (file mode 600, same directory as the Nimbus config). Returns the path."""
    path = token_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token.strip() + "\n")
    os.replace(tmp, path)
    if plat() != "win":
        os.chmod(path, 0o600)
    return path


def github_token() -> str:
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        if os.environ.get(var):
            return os.environ[var].strip()
    try:
        with open(token_path(), encoding="utf-8") as f:
            tok = f.read().strip()
        if tok:
            if plat() != "win" and os.stat(token_path()).st_mode & 0o077:
                os.chmod(token_path(), 0o600)  # tighten a file someone else created
            return tok
    except OSError:
        pass
    if which("gh"):
        rc, out, _ = run_cmd(["gh", "auth", "token"], timeout=5)
        if rc == 0 and out.strip():
            return out.strip()
    raise NotSetUp("github")


def _http_json(url: str, token: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": "Nimbus desktop assistant", "Accept": "application/vnd.github+json",
                                               "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8", "replace") or "null")


def api(path: str) -> object:
    token = github_token()
    try:
        return _http_json(API + path, token)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise RuntimeError("GitHub refused the token. Run gh auth login, or put a fresh token in the github-token file") from None
        if e.code == 404:
            raise RuntimeError("GitHub says that doesn't exist, or the token can't see it") from None
        raise RuntimeError(f"GitHub error {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise RuntimeError("I couldn't reach GitHub") from None


def notifications() -> dict:
    data = api("/notifications?per_page=15")
    rows = [f"{n['repository']['full_name']}: {n['subject']['title']} ({n['reason'].replace('_', ' ')})"
            for n in data if isinstance(n, dict)]
    if not rows:
        return {"say": "No unread GitHub notifications",
                "card": {"type": "info", "icon": "mark_email_read", "title": "GitHub is quiet", "text": "No unread notifications"}}
    more = "+" if len(rows) >= 15 else ""
    return {"say": f"{len(rows)}{more} unread on GitHub. Latest: {rows[0]}",
            "card": {"type": "notes", "title": f"{len(rows)}{more} GitHub notifications", "items": rows, "icon": "notifications"}}


def _check_summary(runs: list[dict]) -> tuple[str, int, int, int]:
    bad = {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
    ok = {"success", "neutral", "skipped"}
    fail = sum(1 for r in runs if r.get("status") == "completed" and r.get("conclusion") in bad)
    done = sum(1 for r in runs if r.get("status") == "completed" and r.get("conclusion") in ok)
    pend = len(runs) - fail - done
    if not runs:
        return "no checks", 0, 0, 0
    parts = [f"{done} passed"] + ([f"{fail} failing"] if fail else []) + ([f"{pend} running"] if pend else [])
    return ", ".join(parts), done, fail, pend


def review_state(reviews: list[dict]) -> str:
    latest: dict[str, str] = {}
    for r in reviews:
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[(r.get("user") or {}).get("login", "?")] = r["state"]
    if "CHANGES_REQUESTED" in latest.values():
        return "changes requested"
    if "APPROVED" in latest.values():
        return "approved"
    return "no reviews yet"


MERGE_WORDS = {"clean": "ready to merge", "dirty": "has merge conflicts", "blocked": "blocked (needs reviews or checks)",
               "behind": "behind the base branch", "unstable": "checks are failing", "draft": "still a draft",
               "has_hooks": "ready to merge", "unknown": "merge state still being worked out"}


def pr_status(number: str = "") -> dict:
    path = need_project()
    rem = git_remote(path)
    if not rem:
        return {"say": "That project isn't a GitHub repo",
                "card": {"type": "info", "icon": "error", "title": os.path.basename(path), "text": "No GitHub remote named origin"}}
    owner, repo = rem
    if number:
        n = number
    else:
        branch = git_branch(path)
        prs = api(f"/repos/{owner}/{repo}/pulls?state=open&head={urllib.parse.quote(owner + ':' + branch)}")
        if not prs:
            return {"say": f"No open pull request for {branch or 'this branch'}",
                    "card": {"type": "info", "icon": "merge", "title": "No pull request", "text": f"{repo} · {branch}"}}
        n = str(prs[0]["number"])
    pr = api(f"/repos/{owner}/{repo}/pulls/{n}")
    sha = pr["head"]["sha"]
    runs = api(f"/repos/{owner}/{repo}/commits/{sha}/check-runs?per_page=100").get("check_runs", [])
    checks, done, fail, pend = _check_summary(runs)
    reviews = review_state(api(f"/repos/{owner}/{repo}/pulls/{n}/reviews?per_page=50"))
    merge = MERGE_WORDS["draft"] if pr.get("draft") else MERGE_WORDS.get(pr.get("mergeable_state", "unknown"), "")
    lead = "Checks failing" if fail else "Checks running" if pend else "Checks passing" if done else "No checks"
    return {"say": f"Pull request {n}: {lead.lower()}, {reviews}, {merge}",
            "card": {"type": "notes", "title": f"PR #{n}: {pr['title']}"[:80], "icon": "merge",
                     "items": [f"Checks: {checks}", f"Reviews: {reviews}", f"Merge: {merge}", pr.get("html_url", "")]}}


def issue_url(owner: str, repo: str, title: str = "") -> str:
    q = {"title": title} if title else {}
    return f"https://github.com/{owner}/{repo}/issues/new" + ("?" + urllib.parse.urlencode(q) if q else "")


# ================================================================ dev server

def detect_dev_command(path: str) -> tuple[list[str], str] | None:
    """(argv, what it is) for the project's usual way to run locally, from the files in it."""
    def has(*names: str) -> bool:
        return any(os.path.exists(os.path.join(path, n)) for n in names)

    pkg = os.path.join(path, "package.json")
    if os.path.isfile(pkg):
        try:
            with open(pkg, encoding="utf-8") as f:
                scripts = (json.load(f).get("scripts") or {})
        except (OSError, ValueError):
            scripts = {}
        for name in ("dev", "start", "serve"):
            if name in scripts:
                mgr = ("pnpm" if has("pnpm-lock.yaml") else "yarn" if has("yarn.lock")
                       else "bun" if has("bun.lockb", "bun.lock") else "npm")
                return ([mgr, "run", name] if mgr != "yarn" else ["yarn", name]), f"{mgr} {name}"
    if has("manage.py"):
        return [("python" if plat() == "win" else "python3"), "manage.py", "runserver"], "Django server"
    if has("Cargo.toml"):
        return ["cargo", "run"], "cargo run"
    if has("go.mod"):
        return ["go", "run", "."], "go run"
    mk = os.path.join(path, "Makefile")
    if os.path.isfile(mk):
        try:
            text = open(mk, encoding="utf-8", errors="replace").read()
        except OSError:
            text = ""
        for t in ("dev", "run", "serve"):
            if re.search(rf"^{t}\s*:", text, re.M):
                return ["make", t], f"make {t}"
    if has("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        return ["docker", "compose", "up"], "docker compose up"
    if has("index.html"):
        return [("python" if plat() == "win" else "python3"), "-m", "http.server", "8000"], "a static server on port 8000"
    return None


def dev_log() -> str:
    return os.path.join(state_dir(), "devserver.log")


def start_dev_server(a: dict) -> dict:
    path = need_project()
    found = detect_dev_command(path)
    name = os.path.basename(path)
    if not found:
        return {"say": f"I can't tell how to run {name}",
                "card": {"type": "info", "icon": "terminal", "title": name, "text": "No package.json, manage.py, Cargo.toml, Makefile or compose file found"}}
    cmd, what = found
    if not which(cmd[0]):
        return {"say": f"{cmd[0]} isn't installed here",
                "card": {"type": "info", "icon": "terminal", "title": f"{cmd[0]} not found", "text": f"Needed to run {name} ({what})"}}
    if a.get("approved") is not APPROVED:
        raise NeedConfirm(f"Run {shlex.join(cmd)} in {path}?", {**a, "approved": APPROVED})
    if not open_terminal(cmd, path, dev_log()):
        return {"say": "I couldn't find a terminal to open",
                "card": {"type": "info", "icon": "terminal", "title": "No terminal found", "text": "Set the TERMINAL environment variable to yours"}}
    return {"say": f"Started {what} for {name}",
            "card": {"type": "info", "icon": "terminal", "title": f"{name} is starting", "text": f"{shlex.join(cmd)} · output is kept so I can explain errors"}}


# ================================================================ explain the last terminal error

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
ERRLINE = re.compile(r"\b(error|exception|traceback|failed|failure|fatal|panic|denied|refused|not found|"
                     r"cannot|can't|unable|EADDRINUSE|ENOENT|EACCES)\b|ERR!", re.I)


def extract_error(text: str, keep: int = 12) -> list[str]:
    """The last error in some terminal output: a Python traceback, or the lines around the last error-looking line."""
    lines = [ANSI.sub("", l).rstrip() for l in text.splitlines()]
    lines = [l for l in lines if l.strip()]
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("Traceback (most recent call last)"):
            return lines[i:i + keep + 8][-keep:]
    hits = [i for i, l in enumerate(lines) if ERRLINE.search(l)]
    if not hits:
        return []
    end = hits[-1]
    start = max(0, end - 3)
    while start > 0 and ERRLINE.search(lines[start - 1]):
        start -= 1
    return lines[start:end + 4][:keep]


def _port_help(port: str) -> str:
    if plat() == "win":
        return f"find it with: netstat -ano | findstr :{port}  then stop it with taskkill /PID <pid> /F"
    return f"find it with: lsof -i :{port}  then stop it, or use another port"


EXPLAIN = [  # (pattern, summary, fix); {1} is the first regex group
    (r"ModuleNotFoundError: No module named '([^']+)'", "Python can't find the module {1}.", "pip install {1}, or activate the virtualenv this project uses."),
    (r"ImportError: cannot import name '([^']+)'", "Python found the module but not the name {1} in it.", "Check the spelling, or the library version: it may have been renamed or removed."),
    (r"Cannot find module '([^']+)'", "Node can't find the package {1}.", "Run npm install (or your package manager's install) in the project folder."),
    (r"(?:EADDRINUSE|[Aa]ddress already in use)", "That port is already used by another program.", None),
    (r"(?:command not found: (\S+)|(\S+): command not found|'([^']+)' is not recognized as an internal or external command)", "The command isn't installed, or isn't on your PATH.", "Install it, or open a new terminal after installing so the PATH refreshes."),
    (r"ERESOLVE", "npm can't agree on package versions (a peer dependency conflict).", "Try npm install --legacy-peer-deps, or update the conflicting package."),
    (r"Cannot connect to the Docker daemon|docker daemon is not running|error during connect", "Docker isn't running.", "Start Docker (Docker Desktop on Windows and Mac, systemctl start docker on Linux)."),
    (r"Permission denied \(publickey\)", "GitHub or the server didn't accept your SSH key.", "Add your key with ssh-add, and add the public key to your GitHub account."),
    (r"fatal: not a git repository", "You're not inside a git project.", "cd into the project folder, or run git init."),
    (r"(?:EACCES|Permission denied|PermissionError)", "The program isn't allowed to touch that file or folder.", "Check who owns it, and don't use sudo for npm or pip installs; fix the folder's permissions."),
    (r"(?:ENOENT|FileNotFoundError|No such file or directory)", "A file or folder it needs doesn't exist.", "Check the path in the message and the folder you're running from."),
    (r"(?:ECONNREFUSED|Connection refused)", "Nothing is listening where it tried to connect.", "Start the service it needs (database, API, dev server) first, and check the port."),
    (r"IndentationError", "The code's indentation is inconsistent.", "Don't mix tabs and spaces; fix the line shown."),
    (r"SyntaxError: (.+)", "There's a syntax error: {1}.", "Look at the line shown, usually a missing bracket, quote or colon just before it."),
    (r"NameError: name '([^']+)' is not defined", "{1} is used before it exists.", "Check the spelling, the import, or that it's defined above where it's used."),
    (r"AttributeError: (.+)", "The code used something that isn't there: {1}.", "Check the object's type and the spelling of the attribute."),
    (r"KeyError: (.+)", "A dictionary doesn't have the key {1}.", "Print the dictionary, or use .get() with a default."),
    (r"TypeError: (.+)", "The wrong kind of value was used: {1}.", "Check what is passed in and what the function expects."),
    (r"(?:heap out of memory|MemoryError|Out of memory)", "It ran out of memory.", "Close other programs, or raise the limit (for Node: NODE_OPTIONS=--max-old-space-size=4096)."),
    (r"error\[E\d+\]: (.+)", "The Rust compiler rejected the code: {1}.", "Read the help lines under the error; rustc usually says the fix."),
]


def explain(excerpt: list[str], text: str = "") -> tuple[str, str]:
    """(what it means, what to try) for an error excerpt, from patterns for the usual suspects."""
    blob = "\n".join(excerpt)
    for pat, summary, fix in EXPLAIN:
        m = re.search(pat, blob)
        if m:
            g1 = next((g for g in m.groups() if g), "") if m.groups() else ""
            if fix is None:
                port = re.search(r":(\d{2,5})\b", blob)
                fix = _port_help(port.group(1)) if port else "Stop the other program, or start this one on another port."
            return summary.replace("{1}", g1), fix.replace("{1}", g1)
    last = next((l.strip() for l in reversed(excerpt) if ERRLINE.search(l)), excerpt[-1].strip() if excerpt else "")
    return f"The last error says: {last[:140]}", "I don't know that one. Copy the error and ask Claude for a deeper look."


def last_terminal_output() -> tuple[str, str]:
    """(source, text): tmux's visible pane, the dev server log, then the clipboard; the first with an error in it."""
    if os.environ.get("TMUX") and which("tmux"):
        rc, out, _ = run_cmd(["tmux", "capture-pane", "-p", "-S", "-300"], timeout=4)
        if rc == 0 and extract_error(out):
            return "your tmux pane", out
    try:
        log = dev_log()
        if time.time() - os.path.getmtime(log) < 6 * 3600:
            with open(log, encoding="utf-8", errors="replace") as f:
                text = f.read()[-20000:]
            if extract_error(text):
                return "the dev server log", text
    except OSError:
        pass
    try:
        import quick
        clip = quick.clipboard()
    except Exception:  # noqa: BLE001
        clip = ""
    if clip and extract_error(clip):
        return "your clipboard", clip
    return "", ""


def explain_last_error() -> dict:
    source, text = last_terminal_output()
    if not text:
        return {"say": "I couldn't find an error to explain. Copy it and ask again",
                "card": {"type": "info", "icon": "terminal", "title": "No error found",
                         "text": "Copy the error text and ask again. I read tmux, the dev server I started, or the clipboard."}}
    ex = extract_error(text)
    what, fix = explain(ex, text)
    return {"say": f"{what} {fix}",
            "card": {"type": "notes", "title": "Terminal error", "icon": "terminal",
                     "items": [what, "Try: " + fix] + [f"from {source}:"] + [l[:160] for l in ex[-6:]]}}


# ================================================================ Docker

def docker_bin() -> str | None:
    return which("docker") or which("podman")


def docker_list() -> list[dict]:
    b = docker_bin()
    if not b:
        raise RuntimeError("Docker isn't installed on this PC")
    rc, out, err = run_cmd([b, "ps", "-a", "--format", "{{json .}}"], timeout=10)
    if rc != 0:
        low = err.lower()
        if "daemon" in low or "connect" in low or "pipe" in low or "socket" in low:
            raise RuntimeError("Docker isn't running")
        if "permission denied" in low:
            raise RuntimeError("Docker said permission denied; your user may need to be in the docker group")
        raise RuntimeError("Docker failed: " + (err.strip().splitlines() or ["unknown error"])[-1][:100])
    rows = []
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        rows.append({"name": d.get("Names", ""), "image": d.get("Image", ""), "state": (d.get("State") or "").lower(),
                     "status": d.get("Status", ""), "id": d.get("ID", "")})
    return rows


def docker_status() -> dict:
    rows = docker_list()
    if not rows:
        return {"say": "No Docker containers", "card": {"type": "info", "icon": "deployed_code", "title": "No containers", "text": "Nothing created yet"}}
    up = [r for r in rows if r["state"] == "running"]
    bad = [r for r in rows if "unhealthy" in r["status"].lower() or r["state"] in ("restarting", "dead")
           or (r["state"] == "exited" and not re.search(r"Exited \(0\)", r["status"]))]
    items = [f"{r['name']} · {r['status']}" for r in sorted(rows, key=lambda r: (r["state"] != "running", r["name"]))]
    say = f"{len(up)} of {len(rows)} containers running" + (f", {len(bad)} with problems: {', '.join(r['name'] for r in bad[:3])}" if bad else "")
    return {"say": say, "card": {"type": "notes", "title": f"{len(up)}/{len(rows)} containers running", "icon": "deployed_code", "items": items[:12]}}


def _pick_container(rows: list[dict], query: str) -> dict | None:
    q = _norm(query)
    for test in (lambda n: n == q, lambda n: n.startswith(q), lambda n: q in n):
        hits = [r for r in rows if q and test(_norm(r["name"]))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None
    return None


def docker_action(verb: str, query: str, a: dict) -> dict:
    rows = docker_list()
    c = _pick_container(rows, query)
    if not c:
        return {"say": f"I can't tell which container is {query}",
                "card": {"type": "notes", "title": "Which container?", "icon": "deployed_code", "items": [r["name"] for r in rows[:10]] or ["None"]}}
    if verb == "start" and c["state"] == "running":
        return {"say": f"{c['name']} is already running"}
    if verb in ("stop", "restart") and c["state"] != "running" and verb == "stop":
        return {"say": f"{c['name']} is already stopped"}
    if a.get("approved") is not APPROVED:
        raise NeedConfirm(f"{verb.capitalize()} the container {c['name']}?", {**a, "approved": APPROVED})
    rc, _, err = run_cmd([docker_bin() or "docker", verb, c["id"] or c["name"]], timeout=60)
    if rc != 0:
        raise RuntimeError(f"Couldn't {verb} {c['name']}: " + (err.strip().splitlines() or ["failed"])[-1][:100])
    done = {"start": "Started", "stop": "Stopped", "restart": "Restarted"}[verb]
    return {"say": f"{done} {c['name']}", "card": {"type": "info", "icon": "deployed_code", "title": f"{done} {c['name']}", "text": c["image"]}}


def docker_logs(query: str) -> dict:
    rows = docker_list()
    c = _pick_container(rows, query)
    if not c:
        return {"say": f"I can't tell which container is {query}"}
    rc, out, err = run_cmd([docker_bin() or "docker", "logs", "--tail", "15", c["id"] or c["name"]], timeout=10)
    lines = [ANSI.sub("", l)[:160] for l in (out + err).splitlines() if l.strip()][-10:]
    return {"say": f"Last lines from {c['name']}", "card": {"type": "notes", "title": f"{c['name']} logs", "icon": "terminal", "items": lines or ["No output"]}}


# ================================================================ editors

def open_project(name: str, editor: str, a: dict) -> dict:
    ed = EDITOR_NAMES.get(re.sub(r"\s+", " ", editor.lower().strip()), "") if editor else ""
    if not ed:
        ed = memory.slot("dev_editor") or next(iter(installed_editors()), "")
    if not ed or not editor_binary(ed):
        return {"say": "I can't find VS Code or Cursor on this PC",
                "card": {"type": "info", "icon": "code", "title": "No editor found", "text": "Install VS Code or Cursor and make sure its code or cursor command works"}}
    if not name or re.fullmatch(r"(?:this|the current|current|my|the|it)(?: project)?", name.strip(), re.I):
        path = need_project()
    else:
        hits = find_projects(name)
        if not hits:
            return {"say": f"I can't find a project called {name}",
                    "card": {"type": "info", "icon": "folder_off", "title": "No such project", "text": f"Looked in: {', '.join(os.path.basename(r) or r for r in project_roots()[:5])}"}}
        path = hits[0]
    argv = editor_argv(ed, path)
    if not argv:
        return {"say": f"I can't find {EDITOR_LABEL[ed]} on this PC"}
    spawn(argv)
    memory.set_slot("dev_project", path)
    memory.set_slot("dev_editor", ed)
    return {"say": f"Opening {os.path.basename(path)} in {EDITOR_LABEL[ed]}",
            "card": {"type": "info", "icon": "code", "title": os.path.basename(path), "text": f"{EDITOR_LABEL[ed]} · {path}"}}


# ================================================================ phrases

DEV_RULES: list = []


def _rule(pattern: str):
    def deco(fn):
        DEV_RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@_rule(r"^(?:(?:check|show|read|open|any|what are)\s+)?(?:my\s+)?(?:(?:any|new|unread)\s+)?github\s+(?:notifications?|inbox|alerts)\??$"
       r"|^(?:do i have|are there)\s+(?:any\s+)?(?:new\s+|unread\s+)?github\s+(?:notifications?|alerts)\??$|^check github$")
def _gh_notes(m):
    return {"do": "dev_gh_notifications"}


@_rule(r"^(?:what(?:'s| is)\s+)?(?:the\s+)?(?:status|state)\s+of\s+(?:my\s+|the\s+|this\s+)?(?:pr|pull request)(?:\s+#?(\d+))?\??$"
       r"|^(?:my\s+|the\s+|this\s+)?(?:pr|pull request)(?:\s+#?(\d+))?\s+status\??$"
       r"|^how(?:'s| is)\s+(?:my\s+|the\s+)?(?:pr|pull request)(?:\s+#?(\d+))?(?:\s+doing)?\??$"
       r"|^(?:check|show)\s+(?:my\s+|the\s+)?(?:pr|pull request)(?:\s+#?(\d+))?(?:\s+status)?$"
       r"|^(?:are|do)\s+(?:my\s+|the\s+)?(?:checks|ci|tests)\s+(?:passing|pass)\??$|^did\s+(?:my\s+|the\s+)?(?:ci|checks|build)\s+(?:pass|fail)\??$")
def _pr(m):
    return {"do": "dev_pr_status", "number": next((g for g in m.groups() if g), "")}


@_rule(r"^(?:open|create|file|raise|make|log|start)\s+(?:a\s+|an\s+)?(?:new\s+)?(?:github\s+)?(?:issue|bug report)"
       r"(?:\s+(?:about|for|on|titled|called|saying|that says)\s+(.+))?$")
def _issue(m):
    title = (m.group(1) or "").strip()
    if not title and not re.search(r"issue|github", m.group(0), re.I):
        return None  # a bare "make a bug report" saves Nimbus's own debug report instead
    return {"do": "dev_open_issue", "title": title}


@_rule(r"^(?:run|start|launch|boot|fire up|spin up)\s+(?:up\s+)?(?:my\s+|the\s+|our\s+)?(?:dev(?:elopment)?|local)\s+server$"
       r"|^(?:run|start)\s+(?:my\s+|the\s+)?(?:dev|local)\s+server\s+for\s+(?:the\s+)?(.+)$")
def _dev(m):
    return {"do": "dev_server", "project": (m.group(1) or "").strip()}


@_rule(r"^(?:explain|what(?:'s| is)|what does|why did|help me with|tell me about)\s+(?:the\s+|my\s+|this\s+)?(?:last\s+|latest\s+)?"
       r"(?:terminal\s+|build\s+|compiler\s+|console\s+)?(?:error|failure|stack ?trace|traceback|exception)"
       r"(?:\s+(?:in|from|on)\s+(?:the\s+|my\s+)?(?:terminal|console))?\??$"
       r"|^why\s+(?:did|is)\s+(?:my\s+|the\s+)?(?:build|dev server|server)\s+(?:fail|failing|crash|crashed)\??$|^what went wrong(?:\s+in\s+the\s+terminal)?\??$")
def _explain(m):
    t = m.string.lower()
    if not re.search(r"terminal|console|last|latest|build|server|went wrong", t):
        return None  # "explain this error" with the error on screen is the screen route's job
    return {"do": "dev_explain_error"}


@_rule(r"^open\s+(.+?)\s+(?:in|with|using)\s+(vs ?code|visual studio code|code|cursor|vscodium|codium)$"
       r"|^open\s+(?:the\s+|my\s+)?project\s+(.+)$")
def _editor(m):
    g = m.groups()
    name, ed = (g[0], g[1]) if g[0] else (g[2], "")
    name = re.sub(r"^(?:the|my)\s+(?:project\s+)?|\s+project$", "", name.strip(), flags=re.I)
    return {"do": "dev_open_project", "name": name, "editor": ed}


@_rule(r"^(?:(?:show|list|check|what(?:'s| is))\s+)?(?:my\s+|the\s+)?docker(?:\s+containers?)?(?:\s+status)?\??$"
       r"|^(?:what|which)\s+(?:docker\s+)?containers?\s+(?:are\s+|is\s+)?(?:running|up)\??$"
       r"|^(?:are|is)\s+(?:my\s+|the\s+)?(?:docker\s+)?containers?\s+(?:running|up|ok|healthy)\??$"
       r"|^(?:show|list|check)\s+(?:my\s+)?containers?$|^(?:is|are)\s+(?:my\s+|the\s+)?docker\s+(?:running|up|ok)\??$")
def _docker(m):
    return {"do": "dev_docker_status"}


@_rule(r"^(start|stop|restart)\s+(?:the\s+|my\s+)?(?:docker\s+)?container\s+(.+)$|^(start|stop|restart)\s+(.+?)\s+container$")
def _docker_act(m):
    g = m.groups()
    return {"do": "dev_docker_act", "verb": (g[0] or g[2]).lower(), "name": (g[1] or g[3]).strip()}


@_rule(r"^(?:show\s+|get\s+|read\s+)?(?:docker\s+|container\s+)logs\s+(?:for\s+|of\s+|from\s+)?(?:the\s+)?(.+?)(?:\s+container)?$")
def _docker_logs(m):
    return {"do": "dev_docker_logs", "name": m.group(1).strip()}


LABELS = {"dev_gh_notifications": "GitHub", "dev_pr_status": "Pull request", "dev_open_issue": "New issue",
          "dev_server": "Dev server", "dev_explain_error": "Explaining error", "dev_open_project": "Opening project",
          "dev_docker_status": "Docker", "dev_docker_act": "Docker", "dev_docker_logs": "Docker logs"}

SETUP = {"github": ("GitHub needs a one-time login",
                    "Run gh auth login in a terminal, or save a token in the github-token file in the Nimbus config folder.")}


def match(t: str) -> tuple[str, dict] | None:
    for rx, fn in DEV_RULES:
        m = rx.match(t)
        if m:
            args = fn(m)
            if args:
                return LABELS[args["do"]], args
    return None


# ================================================================ doing it

def run(a: dict, emit) -> dict:
    """Returns {"say", "card"} like quick's commands. May raise NeedConfirm, NeedProject, NotSetUp, RuntimeError."""
    do = a["do"]
    if do == "dev_gh_notifications":
        return notifications()
    if do == "dev_pr_status":
        return pr_status(a.get("number", ""))
    if do == "dev_open_issue":
        path = need_project()
        rem = git_remote(path)
        if not rem:
            return {"say": "That project isn't a GitHub repo"}
        title = a.get("title", "").strip()
        open_url(issue_url(rem[0], rem[1], title[:1].upper() + title[1:] if title else ""))
        return {"say": "The new issue is open. Check it and press Submit",
                "card": {"type": "info", "icon": "bug_report", "title": f"{rem[1]}: new issue", "text": (title or "Write the title") + " · press Submit when ready"}}
    if do == "dev_server":
        if a.get("project"):
            hits = find_projects(a["project"])
            if not hits:
                return {"say": f"I can't find a project called {a['project']}"}
            memory.set_slot("dev_project", hits[0])
        return start_dev_server(a)
    if do == "dev_explain_error":
        return explain_last_error()
    if do == "dev_open_project":
        return open_project(a.get("name", ""), a.get("editor", ""), a)
    if do == "dev_docker_status":
        return docker_status()
    if do == "dev_docker_act":
        return docker_action(a["verb"], a["name"], a)
    if do == "dev_docker_logs":
        return docker_logs(a["name"])
    raise ValueError(f"unknown developer command {do}")
