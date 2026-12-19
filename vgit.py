"""Voice git and GitHub: "stage all and commit", "new branch for the login fix", "push", "open a PR", "is CI green".

match(text) -> (label, args) or None.  run(args, emit, ctx) does it and returns what Nimbus says.

It works in the repo of the window you are looking at: the terminal's shell (and whatever runs inside it), a path in
the window title, or the repo you used last. Anything that changes the outside world (a commit, a push, a PR, a merge)
is shown as a card (diff stat and message) and waits for a yes (the bar's confirm prompt: Enter or the button, or say
yes). Nothing is ever forced: no --force, no --no-verify, no amend, no hard reset. GitHub goes through the `gh`
command, which keeps its own login; Nimbus never sees or stores a token.

Everything the OS touches goes through three small seams (`_exec`, `focused_pid`, `proc_cwd`) so tests can run on
temporary repos with a stubbed `gh`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
DIFF_LIMIT = 12000   # characters of patch the model gets
LOG_TAIL = 40        # lines of a failing job's log
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_PAGER": "cat", "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
# files whose contents must never go to a model, and that deserve a warning before they are committed
SENSITIVE = re.compile(r"(?i)(^|/)(\.env(\..*)?|id_(rsa|dsa|ecdsa|ed25519)|.*\.(pem|key|p12|pfx|kdbx)|"
                       r"credentials(\.json)?|secrets?(\.\w+)?|\.netrc|\.npmrc|\.pypirc)$")
SECRET = re.compile(r"(?i)(\b(?:key|secret|token|password|passwd|api[_-]?key|client_secret)\b[\"':= ]+)([^\s\"',}]+)"
                    r"|\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}\b|\bAKIA[0-9A-Z]{16}\b")


class VGitError(Exception):
    """Something Nimbus should say plainly: no repo, git failed, gh missing."""


# ================================================================ seams (patched in tests)

def _exec(argv: list[str], cwd: str | None = None, stdin: str | None = None, timeout: float = 30,
          env: dict | None = None) -> tuple[int, str, str]:
    """Run a command, return (code, stdout, stderr). Never raises for a missing tool."""
    full = {**os.environ, **GIT_ENV, **(env or {})}
    try:
        p = subprocess.run(argv, cwd=cwd, input=stdin, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, env=full)
    except FileNotFoundError:
        return 127, "", f"{argv[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]} timed out"
    return p.returncode, p.stdout, p.stderr


def focused_pid() -> int | None:
    """Process id of the focused window, where the OS tells us. None when it does not."""
    try:
        if WIN:
            import ctypes
            from ctypes import wintypes
            u = ctypes.windll.user32
            pid = wintypes.DWORD(0)
            u.GetWindowThreadProcessId(u.GetForegroundWindow(), ctypes.byref(pid))
            return pid.value or None
        if MAC:
            return None
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
            c, out, _ = _exec(["hyprctl", "activewindow", "-j"], timeout=3)
            return int(json.loads(out).get("pid") or 0) or None if c == 0 else None
        if os.environ.get("SWAYSOCK") and shutil.which("swaymsg"):
            c, out, _ = _exec(["swaymsg", "-t", "get_tree"], timeout=3)
            if c == 0:
                stack = [json.loads(out)]
                while stack:
                    n = stack.pop()
                    if n.get("focused") and n.get("pid"):
                        return int(n["pid"])
                    stack.extend(n.get("nodes", []) + n.get("floating_nodes", []))
            return None
        if shutil.which("xdotool"):
            c, out, _ = _exec(["xdotool", "getactivewindow", "getwindowpid"], timeout=3)
            return int(out.strip()) if c == 0 and out.strip().isdigit() else None
    except (ValueError, OSError, KeyError):
        pass
    return None


def proc_cwds(pid: int) -> list[str]:
    """Working directories of a process and its descendants, deepest first (terminal -> shell -> editor)."""
    out: list[tuple[int, str]] = []

    def walk(p: int, depth: int) -> None:
        cwd = _cwd_of(p)
        if cwd:
            out.append((depth, cwd))
        for k in _children_of(p)[:20]:
            if depth < 6:
                walk(k, depth + 1)
    walk(pid, 0)
    return [c for _, c in sorted(out, key=lambda x: -x[0])]


def _cwd_of(pid: int) -> str:
    try:
        if not WIN and not MAC:
            return os.readlink(f"/proc/{pid}/cwd")
        import psutil  # optional
        return psutil.Process(pid).cwd()
    except Exception:  # noqa: BLE001
        return ""


def _children_of(pid: int) -> list[int]:
    try:
        if not WIN and not MAC:
            kids: list[int] = []
            for t in os.listdir(f"/proc/{pid}/task"):
                with open(f"/proc/{pid}/task/{t}/children", encoding="utf-8") as f:
                    kids += [int(x) for x in f.read().split()]
            return kids
        import psutil
        return [c.pid for c in psutil.Process(pid).children()]
    except Exception:  # noqa: BLE001
        return []


# ================================================================ context and repo discovery

@dataclass
class Ctx:
    window: dict | None = None                      # the focused window from desktop.active_window()
    confirm: Callable[[str], bool] = lambda s: False  # shows the confirm prompt, True on yes
    draft: Callable[[str], str | None] = lambda p: None  # asks the model; None when unavailable
    config: dict = field(default_factory=dict)       # the "vgit" section of config.json
    notify: Callable[[str, str], None] = lambda t, b: None
    pid: int | None = None                           # focused pid, resolved lazily when None


_LAST_REPO: list[str] = []   # repo used last, the fallback when the focus tells us nothing


def git(repo: str, *args: str, stdin: str | None = None, env: dict | None = None, timeout: float = 30,
        ok: tuple[int, ...] = (0,)) -> str:
    c, out, err = _exec(["git", "-C", repo, *args], stdin=stdin, env=env, timeout=timeout)
    if c == 127:
        raise VGitError("git is not installed")
    if c not in ok:
        raise VGitError(_tidy(err or out) or f"git {args[0]} failed")
    return out


def _tidy(text: str, n: int = 240) -> str:
    text = SECRET.sub(lambda m: (m.group(1) + "***") if m.group(1) else "***", text.strip())
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return " ".join(lines[-4:])[:n]


def toplevel(path: str) -> str | None:
    if not path or not os.path.isdir(path):
        return None
    c, out, _ = _exec(["git", "-C", path, "rev-parse", "--show-toplevel"], timeout=5)
    return os.path.normpath(out.strip()) if c == 0 and out.strip() else None


PATH_IN_TITLE = re.compile(r"(~[/\\][^\s:\"'<>|]*|/(?:[\w.@+-]+/)*[\w.@+-]+|[A-Za-z]:\\(?:[^\\/:*?\"<>|\r\n]+\\?)+)")


def title_paths(title: str, config: dict) -> list[str]:
    """Directories a window title hints at: a path, or an editor's "file - folder - Code" folder name."""
    out = [os.path.expanduser(m.group(1)) for m in PATH_IN_TITLE.finditer(title or "")]
    roots = [os.path.expanduser(r) for r in config.get("roots", ["~/Projects", "~/code", "~/src", "~/dev", "~"])]
    for part in re.split(r"\s[-\u2014\u2013\u2022]\s|:\s", title or ""):
        name = part.strip().strip("[]*● ")
        if re.fullmatch(r"[\w.+-]{2,60}", name):
            out += [os.path.join(r, name) for r in roots]
    return out


def find_repo(ctx: Ctx) -> str:
    cands: list[str] = []
    pid = ctx.pid if ctx.pid is not None else focused_pid()
    if pid:
        cands += proc_cwds(pid)
    cands += title_paths((ctx.window or {}).get("title", ""), ctx.config)
    for p in cands:
        p = p if os.path.isdir(p) else os.path.dirname(p)
        top = toplevel(p)
        if top:
            _LAST_REPO[:] = [top]
            return top
    for p in [ctx.config.get("default_repo", ""), *(_LAST_REPO or [])]:
        top = toplevel(os.path.expanduser(p)) if p else None
        if top:
            return top
    raise VGitError("I can't tell which repo you mean. Focus a terminal or editor inside it, or set vgit.default_repo")


# ================================================================ the words

RULES: list[tuple[re.Pattern, Callable]] = []


def rule(pattern: str):
    def deco(fn):
        RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


_PR = r"(?:pr|pull request|pull-request)"
_NUM = r"(?:\s*(?:number\s*|#\s*)?(\d+))?"


@rule(r"^(?:git status|(?:what(?:'s| is)|show|check|give me)(?: me)?(?: the)? (?:git |repo(?:sitory)? )?status(?: of (?:this|the) repo(?:sitory)?)?"
      r"|(?:what|which files) (?:has |have )?changed(?: in (?:this|the) repo(?:sitory)?)?)$")
def _status(m):
    return {"do": "vgit", "what": "status"}


@rule(r"^(?:stage (?:all|everything)(?: (?:the )?changes)? and commit|commit (?:all|everything)|stage and commit|git add (?:all|\.) and commit"
      r"|commit (?:all )?(?:my |the )?changes)(?:\s+(?:with (?:the )?message|saying|with)\s+(.+))?$")
def _commit(m):
    return {"do": "vgit", "what": "commit", "all": True, "message": (m.group(1) or "").strip()}


@rule(r"^(?:git commit|commit (?:the )?staged(?: changes| files)?)(?:\s+(?:with (?:the )?message|saying)\s+(.+))?$")
def _commit_staged(m):
    return {"do": "vgit", "what": "commit", "all": False, "message": (m.group(1) or "").strip()}


@rule(r"^(?:new|create|make|start|open) (?:a )?(?:new )?(?:git )?branch(?: (?:for|called|named|to)\s+(?:the\s+)?(.+))$")
def _branch(m):
    return {"do": "vgit", "what": "branch", "topic": m.group(1).strip()}


@rule(r"^(?:git )?stash(?: (?:my |the )?(?:changes|work|files))?$|^stash (?:this|everything)$")
def _stash(m):
    return {"do": "vgit", "what": "stash"}


@rule(r"^(?:git )?stash pop$|^(?:pop|restore|unstash)(?: (?:my|the|last))? stash$|^(?:bring|get) (?:back )?(?:my |the )?stash(?: back)?$")
def _stash_pop(m):
    return {"do": "vgit", "what": "stash_pop"}


@rule(r"^(?:git push|push (?:this|the|my|current)? ?(?:branch|changes|commits?|work|code)(?: to (?:origin|github|remote))?|push (?:it|to (?:origin|github|remote)))$")
def _push(m):
    return {"do": "vgit", "what": "push"}


@rule(r"^(?:open|create|make|raise|file|send) (?:me )?(?:a |the )?(?:new )?" + _PR + r"(?: for (?:this|the|my) (?:branch|changes|work))?(?: (?:as|in) (draft))?(?:\s+to\s+(?:the\s+)?(\w[\w./-]*))?$")
def _openpr(m):
    return {"do": "vgit", "what": "open_pr", "draft": bool(m.group(1)), "base": m.group(2) or ""}


@rule(r"^(?:what|which)\s+" + _PR + r"s?\s+(?:need|needs|are waiting for|await|are awaiting)\s+(?:my\s+)?(?:review|reviewing)$"
      r"|^(?:what|which)\s+" + _PR + r"s?\s+(?:do i|should i)\s+(?:need to\s+)?review$|^(?:any|show(?: me)?(?: my)?)\s+" + _PR + r"s?\s+(?:to review|for review|awaiting review|review requests?)$"
      r"|^(?:my\s+)?(?:pr|pull request)\s+review\s+(?:queue|requests?)$")
def _review_queue(m):
    return {"do": "vgit", "what": "review_queue"}


@rule(r"^is (?:ci|the ci|the build|the checks?|the pipeline|github actions)(?: green| passing| failing| ok| okay| done)?(?: (?:on|for) (?:this|the|my|current) (?:branch|pr|pull request))?\??$"
      r"|^(?:are|do) (?:the )?(?:ci )?(?:checks?|tests?) (?:green|passing|pass|passed|done)(?: (?:on|for) (?:this|the|my) (?:branch|" + _PR + r"))?\??$"
      r"|^(?:ci|build|checks?) status(?: (?:of|on|for) (?:this|the|my) (?:branch|" + _PR + r"))?$"
      r"|^how(?:'s| is) (?:ci|the build|the checks?)(?: (?:on|for) (?:this|the|my) (?:branch|" + _PR + r"))?\??$")
def _ci(m):
    return {"do": "vgit", "what": "ci"}


@rule(r"^(?:summari[sz]e|sum up|explain|what(?:'s| is) in|tell me about)\s+(?:this |the |that |my )?" + _PR + _NUM + r"$")
def _prsum(m):
    return {"do": "vgit", "what": "pr_summary", "number": m.group(1) or ""}


@rule(r"^(?:why did|why has|why is)\s+(?:ci|the ci|the build|the checks?|the pipeline|the tests?|that)\s*(?:fail|failed|failing|red|broken)?\??$"
      r"|^(?:show|read|get|give me|what(?:'s| is))\s+(?:me\s+)?(?:the\s+)?(?:failing|failed|broken)\s+(?:ci\s+)?(?:job|run|build|step)?\s*(?:log|logs|output|error|errors)(?:\s+tail)?$"
      r"|^(?:show|read|get)\s+(?:me\s+)?(?:the\s+)?(?:ci|build|job)\s+(?:log|logs|failure|errors?)$")
def _ci_log(m):
    return {"do": "vgit", "what": "ci_log"}


@rule(r"^(?:merge|squash and merge|squash merge)\s+(?:this |the |that |my )?(?:" + _PR + r")?" + _NUM + r"$")
def _merge(m):
    if not re.search(r"pr|pull|\d|this|the|that|my", m.string, re.I):
        return None
    return {"do": "vgit", "what": "merge", "number": m.group(1) or ""}


@rule(r"^(?:watch|monitor|keep an eye on|tell me when)\s+(?:this |the |my )?(?:" + _PR + r"(?:'s)?\s+)?(?:ci|checks?|build)(?:\s+(?:finish(?:es)?|is done|completes?|passes|fails))?$"
      r"|^watch\s+(?:this |the |that |my )?" + _PR + _NUM + r"(?:'s)?(?: checks?| ci)?$")
def _watch(m):
    return {"do": "vgit", "what": "watch", "number": (m.groups() + ("",))[0] or ""}


@rule(r"^(?:stop watching|unwatch)\s+(?:the |my |this )?(?:" + _PR + r"|checks?|ci|builds?)s?$|^stop watching$")
def _unwatch(m):
    return {"do": "vgit", "what": "unwatch"}


LABELS = {"status": "Git status", "commit": "Commit", "branch": "New branch", "stash": "Stash", "stash_pop": "Stash pop",
          "push": "Push", "open_pr": "Open pull request", "review_queue": "PRs to review", "ci": "CI status",
          "pr_summary": "Summarise PR", "ci_log": "Failing log", "merge": "Merge PR", "watch": "Watch checks",
          "unwatch": "Stop watching"}


def match(text: str) -> tuple[str, dict] | None:
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I).rstrip("?").strip()
    for rx, fn in RULES:
        m = rx.match(t)
        if m:
            args = fn(m)
            if args:
                return LABELS.get(args["what"], "Git"), args
    return None


def label(args: dict) -> str:
    return LABELS.get(args.get("what", ""), "Git")


# ================================================================ helpers on a repo

def branch_of(repo: str) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()


def porcelain(repo: str) -> list[tuple[str, str]]:
    """[(XY, path)] from git status, with untracked files listed one by one."""
    out = git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    items, parts = [], out.split("\0")
    i = 0
    while i < len(parts):
        e = parts[i]
        if len(e) > 3:
            items.append((e[:2], e[3:]))
            if e[0] in "RC":
                i += 1  # the old name follows
        i += 1
    return items


def slug(topic: str, prefix: str = "") -> str:
    s = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:48].strip("-")
    return (prefix + s) if s else ""


def stat_line(shortstat: str) -> str:
    return shortstat.strip() or "no changes"


def _trim(patch: str, limit: int = DIFF_LIMIT) -> str:
    return patch if len(patch) <= limit else patch[:limit] + "\n... (diff cut)"


def _without_sensitive(patch: str) -> str:
    """Drop the file sections of a unified diff whose path looks secret, before the model sees them."""
    keep, skip = [], False
    for ln in patch.splitlines(keepends=True):
        if ln.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+?) b/(.+)$", ln.rstrip("\n"))
            skip = bool(m and SENSITIVE.search(m.group(2)))
            if skip:
                keep.append(f"# {m.group(2)}: contents hidden (looks like a secret)\n")
        if not skip:
            keep.append(ln)
    return "".join(keep)


def preview(repo: str, stage_all: bool) -> dict:
    """What a commit would contain, without touching the real index: files, stat, patch, secret-looking paths."""
    env = None
    tmp = None
    if stage_all:
        idx = git(repo, "rev-parse", "--git-path", "index").strip()
        idx = idx if os.path.isabs(idx) else os.path.join(repo, idx)
        fd, tmp = tempfile.mkstemp(prefix="nimbus-index-")
        os.close(fd)
        if os.path.exists(idx):
            shutil.copyfile(idx, tmp)
        else:
            os.unlink(tmp)  # git wants a missing or valid index file, not an empty one
        env = {"GIT_INDEX_FILE": tmp}
        git(repo, "add", "-A", env=env)
    try:
        names = [n for n in git(repo, "diff", "--cached", "--name-only", "-z", env=env).split("\0") if n]
        stat = git(repo, "diff", "--cached", "--stat=60,40", env=env).strip()
        short = git(repo, "diff", "--cached", "--shortstat", env=env).strip()
        patch = git(repo, "diff", "--cached", "--no-color", "--unified=2", env=env)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)
    return {"files": names, "stat": stat, "short": short, "patch": _trim(_without_sensitive(patch)),
            "secrets": [n for n in names if SENSITIVE.search(n)]}


# ================================================================ model drafts

def clean_message(text: str | None) -> str:
    """A model's commit message: no fences, no preamble, subject up to 72 characters, body kept."""
    if not text:
        return ""
    t = re.sub(r"^```\w*\n|\n```\s*$", "", text.strip())
    t = re.sub(r"^(?:here(?:'s| is)[^\n]*:|commit message:)\s*\n?", "", t, flags=re.I).strip().strip('"')
    lines = t.splitlines()
    if not lines:
        return ""
    subject = lines[0].strip()
    if len(subject) > 72:
        subject = subject[:69].rstrip() + "..."
    body = "\n".join(lines[1:]).strip()
    return subject + (("\n\n" + body) if body else "")


def fallback_message(files: list[str], short: str) -> str:
    """When no model answers: a plain, true message from the file list."""
    names = [os.path.basename(f) for f in files]
    if not names:
        return "Update files"
    if len(names) == 1:
        return f"Update {names[0]}"
    if len(names) <= 3:
        return "Update " + ", ".join(names[:-1]) + " and " + names[-1]
    return f"Update {len(names)} files"


def draft_message(repo: str, pv: dict, ctx: Ctx) -> tuple[str, bool]:
    """(message, written_by_model)"""
    recent = ""
    try:
        recent = git(repo, "log", "-5", "--pretty=%s")
    except VGitError:
        pass  # a fresh repo has no log yet
    prompt = ("Write a git commit message for this staged diff. First line: imperative, at most 72 characters, "
              "no trailing period. Add a blank line and a short body only if the change needs it. Match the style "
              "of the recent subjects. Reply with the message only.\n\n"
              f"Recent subjects:\n{recent}\nDiff stat:\n{pv['stat']}\n\nPatch:\n{pv['patch']}")
    msg = clean_message(ctx.draft(prompt))
    if msg:
        return msg, True
    return fallback_message(pv["files"], pv["short"]), False


def model_draft(prompt: str, cfg: dict, claude_cmd: list[str] | None = None, timeout: float = 60) -> str | None:
    """Ask the local OpenAI-compatible model from config (vgit.url or intent.url), else Claude Code's print mode."""
    c = (cfg.get("vgit") or {})
    url = c.get("url") or (cfg.get("intent") or {}).get("url")
    try:
        if url:
            body = json.dumps({"model": c.get("model") or (cfg.get("intent") or {}).get("model", ""), "max_tokens": 600,
                               "temperature": 0.2, "chat_template_kwargs": {"enable_thinking": False},
                               "messages": [{"role": "user", "content": prompt}]}).encode()
            req = urllib.request.Request(url.rstrip("/") + "/chat/completions", body, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)["choices"][0]["message"]["content"]
        if claude_cmd:
            code, out, _ = _exec([*claude_cmd, "-p", "--model", c.get("claude_model", "claude-haiku-5-5"),
                                  "--output-format", "text"], stdin=prompt, timeout=timeout)
            return out.strip() if code == 0 and out.strip() else None
    except Exception:  # noqa: BLE001
        return None
    return None


# ================================================================ gh

def gh(repo: str, *args: str, stdin: str | None = None, timeout: float = 40, ok: tuple[int, ...] = (0,)) -> str:
    c, out, err = _exec(["gh", *args], cwd=repo, stdin=stdin, timeout=timeout)
    if c == 127:
        raise VGitError("GitHub's gh tool isn't installed. Install it and run gh auth login")
    if c not in ok:
        low = (err + out).lower()
        if "auth login" in low or "not logged" in low or "authentication" in low:
            raise VGitError("gh isn't signed in. Run gh auth login in a terminal")
        raise VGitError(_tidy(err or out) or f"gh {args[0]} failed")
    return out


def gh_json(repo: str, *args: str, **kw):
    out = gh(repo, *args, **kw)
    try:
        return json.loads(out or "null")
    except ValueError as e:
        raise VGitError("gh answered something I couldn't read") from e


PR_FIELDS = "number,title,body,author,state,isDraft,additions,deletions,changedFiles,reviewDecision,mergeable,url,headRefName,baseRefName,statusCheckRollup"


def checks_summary(rollup: list[dict] | None) -> dict:
    """Pass/fail/pending counts from gh's statusCheckRollup (CheckRun and StatusContext shapes)."""
    n = {"pass": 0, "fail": 0, "pending": 0, "failed": []}
    for c in rollup or []:
        s = (c.get("conclusion") or c.get("state") or c.get("status") or "").upper()
        name = c.get("name") or c.get("context") or "check"
        if s in ("SUCCESS", "NEUTRAL", "SKIPPED", "PASS"):
            n["pass"] += 1
        elif s in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "FAIL"):
            n["fail"] += 1
            n["failed"].append(name)
        else:
            n["pending"] += 1
    return n


def say_checks(c: dict) -> str:
    total = c["pass"] + c["fail"] + c["pending"]
    if not total:
        return "No checks have run"
    if c["fail"]:
        return f"{c['fail']} failing: " + ", ".join(c["failed"][:3]) + (f" and {c['fail'] - 3} more" if c["fail"] > 3 else "")
    if c["pending"]:
        return f"{c['pending']} of {total} still running"
    return f"All {total} checks passed"


def current_pr(repo: str, number: str = "") -> dict:
    args = ["pr", "view"] + ([number] if number else []) + ["--json", PR_FIELDS]
    c, out, err = _exec(["gh", *args], cwd=repo, timeout=40)
    if c == 127:
        raise VGitError("GitHub's gh tool isn't installed. Install it and run gh auth login")
    if c != 0:
        if re.search(r"no pull requests? found", err, re.I):
            raise VGitError(f"No pull request for {branch_of(repo)}")
        raise VGitError(_tidy(err or out) or "gh pr view failed")
    return json.loads(out)


# ================================================================ the commands

def _card(emit, icon: str, title: str, text: str, **extra) -> None:
    emit("card", {"type": "info", "icon": icon, "title": title, "text": text, **extra})


def do_status(repo, emit, ctx, a) -> str:
    br = branch_of(repo)
    items = porcelain(repo)
    staged = sum(1 for x, _ in items if x[0] not in " ?")
    modified = sum(1 for x, _ in items if x[1] not in " ?")
    untracked = sum(1 for x, _ in items if x == "??")
    sync = ""
    c, out, _ = _exec(["git", "-C", repo, "rev-list", "--left-right", "--count", "@{u}...HEAD"], timeout=8)
    if c == 0 and out.split():
        behind, ahead = (int(v) for v in out.split()[:2])
        sync = (f"{ahead} ahead" if ahead else "") + (", " if ahead and behind else "") + (f"{behind} behind" if behind else "")
    elif c != 0:
        sync = "not pushed yet"
    parts = [p for p in (f"{staged} staged" if staged else "", f"{modified} changed" if modified else "",
                         f"{untracked} new" if untracked else "") if p]
    state = ", ".join(parts) or "clean"
    lines = [f"{x.replace(' ', '·')} {p}" for x, p in items[:8]]
    if len(items) > 8:
        lines.append(f"... {len(items) - 8} more")
    _card(emit, "account_tree", f"{os.path.basename(repo)} · {br}", "\n".join([state + (f" · {sync}" if sync else "")] + lines))
    said = f"On {br}, {state}" + (f", {sync}" if sync else "")
    emit("say", said)
    return said


def do_commit(repo, emit, ctx, a) -> str:
    stage_all = a.get("all", True)
    if not porcelain(repo):
        said = "Nothing to commit, the tree is clean"
        emit("say", said)
        return said
    pv = preview(repo, stage_all)
    if not pv["files"]:
        said = "Nothing is staged. Say stage all and commit to include everything"
        emit("say", said)
        return said
    given = a.get("message", "")
    if given:
        msg, by_model = given[0].upper() + given[1:], False
    else:
        msg, by_model = draft_message(repo, pv, ctx)
    br = branch_of(repo)
    warn = ""
    if pv["secrets"]:
        warn = "\n⚠ Looks like secrets: " + ", ".join(pv["secrets"][:4])
    text = (pv["stat"] + "\n\n" if pv["stat"] else "") + msg + warn
    _card(emit, "commit", f"Commit to {br}: {pv['short'] or str(len(pv['files'])) + ' files'}", text, preview=True)
    q = f"Commit {len(pv['files'])} file(s) on {br}" + (" (stage all)" if stage_all else "") + f":\n{msg}" + warn
    if not ctx.confirm(q):
        said = "Okay, not committing"
        emit("say", said)
        return said
    if stage_all:
        git(repo, "add", "-A")
    c, out, err = _exec(["git", "-C", repo, "commit", "-F", "-"], stdin=msg + "\n", timeout=120)
    if c != 0:
        why = _tidy(err or out)
        if re.search(r"(?i)please tell me who you are|empty ident|unable to auto-detect", err + out):
            why = "git doesn't know your name and email yet. Set user.name and user.email"
        raise VGitError("The commit failed: " + why)
    sha = git(repo, "rev-parse", "--short", "HEAD").strip()
    said = f"Committed {sha} on {br}"
    _card(emit, "check_circle", said, msg.splitlines()[0])
    emit("say", said)
    return said


def do_branch(repo, emit, ctx, a) -> str:
    name = slug(a.get("topic", ""), ctx.config.get("branch_prefix", ""))
    if not name:
        raise VGitError("What should the branch be for?")
    c, _, err = _exec(["git", "-C", repo, "check-ref-format", "--branch", name], timeout=5)
    if c != 0:
        raise VGitError(f"{name} isn't a valid branch name")
    if _exec(["git", "-C", repo, "show-ref", "--verify", "--quiet", f"refs/heads/{name}"], timeout=5)[0] == 0:
        raise VGitError(f"A branch called {name} already exists")
    git(repo, "switch", "-c", name)
    dirty = len(porcelain(repo))
    said = f"New branch {name}" + (f", your {dirty} changed files came with you" if dirty else "")
    _card(emit, "call_split", said, os.path.basename(repo))
    emit("say", said)
    return said


def do_stash(repo, emit, ctx, a) -> str:
    if not porcelain(repo):
        said = "Nothing to stash"
        emit("say", said)
        return said
    n = len(porcelain(repo))
    git(repo, "stash", "push", "--include-untracked", "-m", "nimbus " + time.strftime("%Y-%m-%d %H:%M"))
    said = f"Stashed {n} file{'s' if n != 1 else ''}. Say stash pop to bring them back"
    _card(emit, "inventory_2", f"Stashed {n} files", os.path.basename(repo))
    emit("say", said)
    return said


def do_stash_pop(repo, emit, ctx, a) -> str:
    if not git(repo, "stash", "list").strip():
        said = "There is nothing in the stash"
        emit("say", said)
        return said
    c, out, err = _exec(["git", "-C", repo, "stash", "pop"], timeout=60)
    if c != 0:
        raise VGitError("The stash didn't apply cleanly, it is still saved. " + _tidy(err or out, 120))
    said = "Stash restored"
    _card(emit, "inventory_2", said, os.path.basename(repo))
    emit("say", said)
    return said


def _ahead(repo: str) -> tuple[int, bool]:
    """(commits not on the remote, has an upstream)"""
    c, out, _ = _exec(["git", "-C", repo, "rev-list", "--count", "@{u}..HEAD"], timeout=8)
    if c == 0:
        return int(out.strip() or 0), True
    return int(git(repo, "rev-list", "--count", "HEAD").strip() or 0), False


def _remote(repo: str) -> str:
    remotes = git(repo, "remote").split()
    if not remotes:
        raise VGitError("This repo has no remote to push to")
    return "origin" if "origin" in remotes else remotes[0]


def push_branch(repo: str) -> str:
    br = branch_of(repo)
    if br == "HEAD":
        raise VGitError("You're on a detached HEAD. Make a branch first")
    c, out, err = _exec(["git", "-C", repo, "push", "-u", _remote(repo), "HEAD"], timeout=120)
    if c != 0:
        raise VGitError("The push failed: " + _tidy(err or out))
    return br


def do_push(repo, emit, ctx, a) -> str:
    br = branch_of(repo)
    ahead, upstream = _ahead(repo)
    if upstream and ahead == 0:
        said = f"{br} is already up to date with the remote"
        emit("say", said)
        return said
    default = ctx.config.get("protected", ["main", "master"])
    warn = f"\n⚠ {br} is a main branch" if br in default else ""
    where = _remote(repo)
    text = f"{ahead} commit{'s' if ahead != 1 else ''} → {where}/{br}" + ("" if upstream else " (new branch)") + warn
    log = git(repo, "log", "--pretty=%h %s", "-5", "@{u}..HEAD" if upstream else "HEAD").strip()
    _card(emit, "cloud_upload", f"Push {br}", text + "\n" + log, preview=True)
    if not ctx.confirm(f"Push {br} to {where}: {ahead} commit{'s' if ahead != 1 else ''}" + warn):
        said = "Okay, not pushing"
        emit("say", said)
        return said
    push_branch(repo)
    said = f"Pushed {br}"
    _card(emit, "cloud_done", said, text)
    emit("say", said)
    return said


def _default_base(repo: str, given: str) -> str:
    if given:
        return given
    c, out, _ = _exec(["git", "-C", repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], timeout=5)
    if c == 0 and out.strip():
        return out.strip().split("/", 1)[-1]
    for b in ("main", "master"):
        if _exec(["git", "-C", repo, "show-ref", "--verify", "--quiet", f"refs/heads/{b}"], timeout=5)[0] == 0:
            return b
    return "main"


def do_open_pr(repo, emit, ctx, a) -> str:
    br = branch_of(repo)
    base = _default_base(repo, a.get("base", ""))
    if br == base:
        raise VGitError(f"You're on {base}. Make a branch first, say new branch for something")
    existing = _exec(["gh", "pr", "view", br, "--json", "url,number"], cwd=repo, timeout=30)
    if existing[0] == 0:
        info = json.loads(existing[1] or "{}")
        said = f"There's already a pull request for {br}, number {info.get('number')}"
        _card(emit, "merge_type", said, info.get("url", ""), url=info.get("url", ""))
        emit("say", said)
        return said
    if _exec(["gh", "--version"], timeout=5)[0] == 127:
        raise VGitError("GitHub's gh tool isn't installed. Install it and run gh auth login")
    ahead, upstream = _ahead(repo)
    rng = f"{base}..HEAD"
    if _exec(["git", "-C", repo, "rev-parse", "--verify", "--quiet", base], timeout=5)[0] != 0:
        rng = f"origin/{base}..HEAD"
    commits = git(repo, "log", "--pretty=%s", rng, ok=(0, 128)).strip().splitlines()
    if not commits:
        raise VGitError(f"{br} has no commits that {base} doesn't, nothing to open a PR for")
    stat = git(repo, "diff", "--stat=60,40", f"{rng.replace('..', '...')}", ok=(0, 128)).strip()
    prompt = ("Write a GitHub pull request title and description for these commits. Reply as: first line is the title "
              "(at most 70 characters, no period), then a blank line, then the description in Markdown, short and "
              "factual: what changed and why. No headings beyond one 'Summary'.\n\nCommits:\n" + "\n".join(commits[:30])
              + f"\n\nDiff stat:\n{stat}")
    msg = clean_message(ctx.draft(prompt))
    if msg:
        title, _, body = msg.partition("\n")
        body = body.strip()
    else:
        title = commits[-1] if len(commits) == 1 else slug(br).replace("-", " ").capitalize()
        body = "\n".join(f"- {c}" for c in reversed(commits[:20]))
    plan = []
    if not upstream or ahead:
        plan.append(f"push {br}")
    plan.append(f"open {'draft ' if a.get('draft') else ''}PR into {base}")
    _card(emit, "merge_type", f"Open PR: {title}", (stat + "\n\n" if stat else "") + body[:400], preview=True)
    if not ctx.confirm(" and ".join(plan).capitalize() + f":\n{title}"):
        said = "Okay, not opening it"
        emit("say", said)
        return said
    if not upstream or ahead:
        push_branch(repo)
    args = ["pr", "create", "--title", title, "--body", body or title, "--base", base, "--head", br]
    if a.get("draft"):
        args.append("--draft")
    out = gh(repo, *args, timeout=60)
    url = next((ln.strip() for ln in out.splitlines() if ln.strip().startswith("http")), "")
    said = "Pull request opened"
    _card(emit, "merge_type", said, f"{title}\n{url}", url=url)
    emit("say", said)
    return said


def do_review_queue(repo, emit, ctx, a) -> str:
    rows = gh_json(repo, "search", "prs", "--review-requested=@me", "--state=open", "--limit", "10",
                   "--json", "number,title,repository,url,author")
    if not rows:
        said = "No pull requests are waiting for your review"
        _card(emit, "task_alt", said, "")
        emit("say", said)
        return said
    lines = [f"#{r['number']} {r.get('repository', {}).get('name', '')}: {r['title']} ({(r.get('author') or {}).get('login', '')})"
             for r in rows]
    _card(emit, "rate_review", f"{len(rows)} PR{'s' if len(rows) != 1 else ''} to review", "\n".join(lines[:8]))
    said = f"{len(rows)} pull request{'s' if len(rows) != 1 else ''} need your review. " + "; ".join(r["title"] for r in rows[:3])
    emit("say", said)
    return said


def do_ci(repo, emit, ctx, a) -> str:
    br = branch_of(repo)
    c, out, err = _exec(["gh", "pr", "checks", "--json", "name,bucket,state,link"], cwd=repo, timeout=40)
    if c == 127:
        raise VGitError("GitHub's gh tool isn't installed. Install it and run gh auth login")
    rows = []
    if c in (0, 1, 8) and out.strip().startswith("["):  # 1: some failed, 8: some pending; the JSON is still printed
        rows = json.loads(out)
        n = {"pass": 0, "fail": 0, "pending": 0, "failed": []}
        for r in rows:
            b = (r.get("bucket") or "").lower()
            k = "pass" if b in ("pass", "skipping") else "fail" if b in ("fail", "cancel") else "pending"
            n[k] += 1
            if k == "fail":
                n["failed"].append(r.get("name", "check"))
    elif re.search(r"no pull requests? found|no checks", err, re.I) or c == 1:
        runs = gh_json(repo, "run", "list", "--branch", br, "--limit", "1", "--json", "status,conclusion,name,url")
        if not runs:
            said = f"No CI has run on {br}"
            emit("say", said)
            return said
        r = runs[0]
        n = checks_summary([{"name": r.get("name"), "conclusion": r.get("conclusion"), "status": r.get("status")}])
    else:
        raise VGitError(_tidy(err or out))
    said = f"{br}: {say_checks(n)}"
    icon = "error" if n["fail"] else "pending" if n["pending"] else "check_circle"
    _card(emit, icon, said, "\n".join(f"{(r.get('bucket') or r.get('state') or '?')}: {r.get('name')}" for r in rows[:8]))
    emit("say", said)
    return said


def do_pr_summary(repo, emit, ctx, a) -> str:
    pr = current_pr(repo, a.get("number", ""))
    num = pr["number"]
    checks = checks_summary(pr.get("statusCheckRollup"))
    facts = (f"#{num} {pr['title']} by {(pr.get('author') or {}).get('login', '?')} · {pr['changedFiles']} files, "
             f"+{pr['additions']} -{pr['deletions']} · {'draft, ' if pr.get('isDraft') else ''}{(pr.get('reviewDecision') or 'no review yet').lower().replace('_', ' ')}"
             f" · {say_checks(checks)}")
    summary = ""
    if ctx.draft:
        try:
            diff = _trim(_without_sensitive(gh(repo, "pr", "diff", str(num), "--color=never")), 9000)
        except VGitError:
            diff = ""
        prompt = ("Summarise this pull request in three or four short sentences for a developer who has not read it: "
                  "what it changes and anything risky. Plain text, no preamble.\n\n"
                  f"Title: {pr['title']}\nDescription:\n{(pr.get('body') or '')[:1500]}\n\nDiff:\n{diff}")
        summary = (ctx.draft(prompt) or "").strip()
    _card(emit, "rate_review", f"PR #{num}: {pr['title']}", facts + ("\n\n" + summary if summary else ""), url=pr.get("url", ""))
    said = summary.split("\n")[0][:300] if summary else f"Pull request {num}, {pr['title']}. {say_checks(checks)}"
    emit("say", said)
    return said


def do_ci_log(repo, emit, ctx, a) -> str:
    br = branch_of(repo)
    runs = gh_json(repo, "run", "list", "--branch", br, "--status", "failure", "--limit", "1",
                   "--json", "databaseId,name,url,displayTitle")
    if not runs:
        said = f"No failed runs on {br}"
        emit("say", said)
        return said
    r = runs[0]
    log = gh(repo, "run", "view", str(r["databaseId"]), "--log-failed", timeout=90)
    lines = [re.sub(r"^\S+\t\S+\t\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", ln) for ln in log.splitlines() if ln.strip()]
    redact = lambda t: SECRET.sub(lambda m: (m.group(1) + "***") if m.group(1) else "***", t)  # noqa: E731
    lines = [redact(ln) for ln in lines]
    tail = "\n".join(lines[-LOG_TAIL:])
    err = next((ln for ln in reversed(lines) if re.search(r"(?i)\berror\b|failed|assert|exception|fatal", ln)), lines[-1] if lines else "")
    _card(emit, "error", f"Failed: {r.get('name', 'run')}", tail[-1800:], url=r.get("url", ""))
    said = f"{r.get('name', 'The run')} failed. " + err.strip()[:160]
    emit("say", said)
    return said


def do_merge(repo, emit, ctx, a) -> str:
    pr = current_pr(repo, a.get("number", ""))
    num = pr["number"]
    if pr.get("state") != "OPEN":
        raise VGitError(f"Pull request {num} is {str(pr.get('state')).lower()}, not open")
    if pr.get("isDraft"):
        raise VGitError(f"Pull request {num} is still a draft")
    checks = checks_summary(pr.get("statusCheckRollup"))
    method = ctx.config.get("merge_method", "squash")
    if method not in ("squash", "merge", "rebase"):
        method = "squash"
    risk = ""
    if checks["fail"] or checks["pending"]:
        risk += "\n⚠ " + say_checks(checks)
    if pr.get("mergeable") == "CONFLICTING":
        raise VGitError(f"Pull request {num} has merge conflicts")
    if pr.get("reviewDecision") in ("CHANGES_REQUESTED", "REVIEW_REQUIRED"):
        risk += "\n⚠ review: " + pr["reviewDecision"].lower().replace("_", " ")
    _card(emit, "merge", f"Merge #{num}: {pr['title']}", f"{method} into {pr.get('baseRefName', '')}\n{say_checks(checks)}" + risk,
          preview=True, url=pr.get("url", ""))
    if not ctx.confirm(f"Merge PR #{num} \"{pr['title']}\" into {pr.get('baseRefName', '')} ({method})" + risk):
        said = "Okay, not merging"
        emit("say", said)
        return said
    gh(repo, "pr", "merge", str(num), f"--{method}", timeout=90)
    said = f"Merged pull request {num}"
    _card(emit, "merge", said, pr["title"])
    emit("say", said)
    return said


# ---------------------------------------------------------------- watching checks

@dataclass
class Watch:
    repo: str
    number: str
    title: str
    last: str = ""        # last overall state: pending, pass, fail
    started: float = field(default_factory=time.time)


WATCHES: list[Watch] = []
_WLOCK = threading.Lock()
_POLLER: list[threading.Thread] = []
WATCH_MAX_S = 2 * 3600


def overall(c: dict) -> str:
    return "fail" if c["fail"] else "pending" if c["pending"] or not (c["pass"]) else "pass"


def poll_once(emit, ctx: Ctx, now: float | None = None) -> int:
    """Check every watch once; announce those that finished. Returns how many are still being watched."""
    now = now or time.time()
    with _WLOCK:
        watches = list(WATCHES)
    for w in watches:
        try:
            pr = current_pr(w.repo, w.number)
        except VGitError:
            continue
        state = overall(checks_summary(pr.get("statusCheckRollup")))
        done = state in ("pass", "fail") or pr.get("state") != "OPEN"
        if done or now - w.started > WATCH_MAX_S:
            with _WLOCK:
                if w in WATCHES:
                    WATCHES.remove(w)
            if state == "pending":
                continue  # gave up silently
            said = f"Pull request {pr['number']}: " + say_checks(checks_summary(pr.get("statusCheckRollup"))) \
                if pr.get("state") == "OPEN" else f"Pull request {pr['number']} is {str(pr.get('state')).lower()}"
            _card(emit, "check_circle" if state == "pass" else "error", f"CI {'passed' if state == 'pass' else 'failed'}: #{pr['number']}",
                  pr["title"], url=pr.get("url", ""))
            emit("say", said)
            ctx.notify("CI " + ("passed" if state == "pass" else "failed"), pr["title"])
        w.last = state
    with _WLOCK:
        return len(WATCHES)


def _poller(emit, ctx: Ctx, interval: float, sleep=time.sleep) -> None:
    while poll_once(emit, ctx):
        sleep(interval)


def do_watch(repo, emit, ctx, a) -> str:
    pr = current_pr(repo, a.get("number", ""))
    checks = checks_summary(pr.get("statusCheckRollup"))
    if overall(checks) != "pending" and checks["pass"] + checks["fail"]:
        said = f"Pull request {pr['number']} is already done: {say_checks(checks)}"
        emit("say", said)
        return said
    with _WLOCK:
        if len(WATCHES) >= 5:
            raise VGitError("Already watching five pull requests")
        if not any(w.repo == repo and w.number == str(pr["number"]) for w in WATCHES):
            WATCHES.append(Watch(repo, str(pr["number"]), pr["title"]))
        alive = [t for t in _POLLER if t.is_alive()]
        _POLLER[:] = alive
        if not alive and not ctx.config.get("no_poll"):
            t = threading.Thread(target=_poller, args=(emit, ctx, float(ctx.config.get("poll_seconds", 60))), daemon=True)
            _POLLER.append(t)
            t.start()
    said = f"Watching the checks on pull request {pr['number']}. I'll tell you when they finish"
    _card(emit, "visibility", said, pr["title"])
    emit("say", said)
    return said


def do_unwatch(repo, emit, ctx, a) -> str:
    with _WLOCK:
        n = len(WATCHES)
        WATCHES.clear()
    said = f"Stopped watching {n} pull request{'s' if n != 1 else ''}" if n else "I wasn't watching anything"
    emit("say", said)
    return said


HANDLERS = {"status": do_status, "commit": do_commit, "branch": do_branch, "stash": do_stash, "stash_pop": do_stash_pop,
            "push": do_push, "open_pr": do_open_pr, "review_queue": do_review_queue, "ci": do_ci,
            "pr_summary": do_pr_summary, "ci_log": do_ci_log, "merge": do_merge, "watch": do_watch, "unwatch": do_unwatch}
NO_REPO = ("review_queue", "unwatch")  # these do not need a repo


def run(args: dict, emit, ctx: Ctx) -> str:
    """Do one command and return what was said. Raises VGitError with a plain sentence for anything that goes wrong."""
    what = args.get("what", "")
    fn = HANDLERS.get(what)
    if not fn:
        raise VGitError(f"I don't know the git command {what}")
    if shutil.which("git") is None:
        raise VGitError("git is not installed")
    try:
        repo = find_repo(ctx)
    except VGitError:
        if what not in NO_REPO:
            raise
        repo = os.path.expanduser("~")
    return fn(repo, emit, ctx, args)
