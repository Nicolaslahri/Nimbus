"""errhelp: explain the error on screen, fix it, run the tests, and tell the user when a build ends.

Two flows share this module.

1. "why did that fail" / "fix it": read the visible terminal or error text (terminal scrollback, accessibility
   text, OCR, or the browser's console through the extension), pick out the error, work out the repo it belongs to,
   and answer in a card with a fix command. "fix it" runs that command only after the user confirms; with no safe
   command it offers to hand the error and the repo path to Claude Code.
2. "run the tests" / "rerun failed" / "tell me when this build finishes": detect the project's stack (npm, pytest,
   unittest, cargo, go, make), run it in a background pty, speak the result, rerun only what failed, and watch an
   existing process until it exits.

Everything that touches the OS (process table, scrollback, a11y, OCR, terminals) sits in small adapter functions
so it can be mocked, and each has a Windows branch or degrades quietly on macOS. nimbusd.py only calls match()
and run(): the module has no import cycle with it.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
if WIN:
    STATE_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state", "errhelp")
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus", "errhelp")
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

MAX_OUTPUT = 2_000_000          # bytes of a run's output kept in memory (the log file keeps everything)
ERROR_FRESH_S = 15 * 60         # "fix it" uses an analysed error for this long
RUN_KEEP = 20                   # run logs kept on disk


# ================================================================ small helpers

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>]")


def strip_ansi(text: str) -> str:
    return ANSI.sub("", text)


def clean_output(raw: str) -> str:
    """Terminal output as plain lines: no colour codes, and a carriage return overwrites the line (progress bars)."""
    text = strip_ansi(raw).replace("\r\n", "\n")
    lines = []
    for line in text.split("\n"):
        if "\r" in line:
            line = line.split("\r")[-1] or line.rstrip("\r").split("\r")[-1]
        while "\b" in line:
            line = re.sub(r"[^\b]\b|^\b", "", line, count=1)
        lines.append(line.rstrip())
    return "\n".join(lines)


_REDACTIONS = [
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 [removed]"),
    (re.compile(r"(?i)(--?(?:api[_-]?key|token|secret|passw(?:or)?d|auth))(\s+|=)[^\s'\"-][^\s'\"]{3,}"), r"\1\2[removed]"),
    (re.compile(r"(?i)\b((?:api[_-]?key|access[_-]?key|secret[_-]?\w*|token|passw(?:or)?d|authorization|auth[_-]?token)\w*)(\s*[=:]\s*)(['\"]?)(?!\[)[^\s'\"]{4,}\3"),
     r"\1\2[removed]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "[private key removed]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "[key removed]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[token removed]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "[token removed]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[key removed]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), "[token removed]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"), "[jwt removed]"),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), r"\1***@"),
]


def redact(text: str) -> str:
    """Take keys, tokens and passwords out of text before it goes to a model, a file for Claude Code or a card."""
    for rx, repl in _REDACTIONS:
        text = rx.sub(repl, text)
    return text


def human_duration(secs: float) -> str:
    secs = int(round(secs))
    if secs < 60:
        return f"{secs} second{'s' if secs != 1 else ''}"
    m, s = divmod(secs, 60)
    if m < 60:
        return f"{m} minute{'s' if m != 1 else ''}" + (f" {s} seconds" if s and m < 10 else "")
    h, m = divmod(m, 60)
    return f"{h} hour{'s' if h != 1 else ''}" + (f" {m} minutes" if m else "")


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def join_cmd(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv) if WIN else shlex.join(argv)


def _read(path: str, limit: int = 400_000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _private_dir(path: str) -> None:
    os.makedirs(path, mode=0o700, exist_ok=True)
    if not WIN:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def write_private(path: str, text: str) -> None:
    """Write a file only the user can read (chmod 600; Windows keeps the profile folder's own rights)."""
    _private_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ================================================================ persistent state (last repo, last run per repo)

_state_lock = threading.Lock()


def _state_path() -> str:
    return os.path.join(STATE_DIR, "state.json")


def load_state() -> dict:
    try:
        return json.loads(_read(_state_path()) or "{}")
    except ValueError:
        return {}


def save_state(update: Callable[[dict], None]) -> None:
    with _state_lock:
        st = load_state()
        update(st)
        try:
            write_private(_state_path(), json.dumps(st, ensure_ascii=False, indent=1))
        except OSError:
            pass


def remember_repo(repo: str) -> None:
    save_state(lambda st: st.__setitem__("last_repo", repo))


def config_repo() -> str:
    try:
        with open(os.path.join(CONFIG_DIR, "config.json"), encoding="utf-8") as f:
            return str((json.load(f).get("errhelp") or {}).get("repo") or "")
    except (OSError, ValueError, AttributeError):
        return ""


# ================================================================ repo and stack detection

STACK_MARKERS = ("package.json", "Cargo.toml", "go.mod", "Makefile", "makefile", "GNUmakefile", "pyproject.toml",
                 "pytest.ini", "setup.py", "setup.cfg", "tox.ini", "requirements.txt")


def find_repo(path: str) -> str | None:
    """The git root above path, else the nearest folder above it that has a project file."""
    p = os.path.abspath(os.path.expanduser(path or ""))
    if os.path.isfile(p):
        p = os.path.dirname(p)
    if not os.path.isdir(p):
        return None
    marker = None
    cur = p
    while True:
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        if marker is None and any(os.path.exists(os.path.join(cur, m)) for m in STACK_MARKERS):
            marker = cur
        parent = os.path.dirname(cur)
        if parent == cur or cur == HOME:
            break
        cur = parent
    return marker


def _has_module(name: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _python(repo: str) -> str:
    for rel in ((".venv", "Scripts", "python.exe"), ("venv", "Scripts", "python.exe")) if WIN else \
            ((".venv", "bin", "python"), ("venv", "bin", "python")):
        p = os.path.join(repo, *rel)
        if os.path.exists(p):
            return p
    return "python" if WIN else "python3"


def _pkg_manager(repo: str) -> str:
    for lock, pm in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("bun.lock", "bun")):
        if os.path.exists(os.path.join(repo, lock)):
            return pm
    return "npm"


def _read_json(path: str) -> dict:
    try:
        d = json.loads(_read(path))
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _py_tests_present(repo: str) -> bool:
    for sub in ("tests", "test", "."):
        d = os.path.join(repo, sub)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        if any((n.startswith("test_") and n.endswith(".py")) or n.endswith("_test.py") for n in names):
            return True
    return False


def _make_targets(repo: str) -> set[str]:
    for name in ("GNUmakefile", "Makefile", "makefile"):
        text = _read(os.path.join(repo, name))
        if text:
            return set(re.findall(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", text, re.M))
    return set()


def detect_stacks(repo: str) -> list[dict]:
    """The ways this project runs its tests and build, best first.

    Each: {id, label, parser, test: argv|None, build: argv|None}. Only things that look configured are returned."""
    out: list[dict] = []
    pj = os.path.join(repo, "package.json")
    if os.path.exists(pj):
        data = _read_json(pj)
        scripts = data.get("scripts") or {}
        pm = _pkg_manager(repo)
        test = str(scripts.get("test") or "")
        placeholder = not test or "no test specified" in test
        parser = "vitest" if "vitest" in test else "jest" if re.search(r"jest|react-scripts|craco|ng test|karma", test) \
            else "node" if re.search(r"node\s+--test|\btap\b", test) else "auto"
        out.append({"id": "npm", "label": pm, "parser": parser,
                    "test": None if placeholder else [pm, "test"],
                    "build": [pm, "run", "build"] if scripts.get("build") else None})
    py_cfg = _read(os.path.join(repo, "pyproject.toml")) + _read(os.path.join(repo, "setup.cfg")) + _read(os.path.join(repo, "tox.ini"))
    pytest_cfg = (os.path.exists(os.path.join(repo, "pytest.ini")) or os.path.exists(os.path.join(repo, "conftest.py"))
                  or "[tool.pytest" in py_cfg or "[tool:pytest]" in py_cfg or "[pytest]" in py_cfg)
    if pytest_cfg or _py_tests_present(repo):
        py = _python(repo)
        if pytest_cfg or _has_module("pytest") or os.path.exists(os.path.join(repo, ".venv")):
            out.append({"id": "pytest", "label": "pytest", "parser": "pytest", "test": [py, "-m", "pytest"], "build": None})
        else:
            top = "tests" if os.path.isdir(os.path.join(repo, "tests")) else "."
            out.append({"id": "unittest", "label": "unittest", "parser": "unittest",
                        "test": [py, "-m", "unittest", "discover", "-s", top], "build": None})
    if os.path.exists(os.path.join(repo, "Cargo.toml")):
        out.append({"id": "cargo", "label": "cargo", "parser": "cargo", "test": ["cargo", "test"], "build": ["cargo", "build"]})
    if os.path.exists(os.path.join(repo, "go.mod")):
        out.append({"id": "go", "label": "go", "parser": "go", "test": ["go", "test", "./..."], "build": ["go", "build", "./..."]})
    targets = _make_targets(repo)
    if targets:
        test_target = "test" if "test" in targets else "check" if "check" in targets else None
        out.append({"id": "make", "label": "make", "parser": "auto",
                    "test": ["make", test_target] if test_target else None,
                    "build": ["make", "build"] if "build" in targets else (["make"] if "all" in targets else None)})
    return out


def pick_stack(repo: str, kind: str = "test") -> dict | None:
    for s in detect_stacks(repo):
        if s.get(kind):
            return s
    return None


# ================================================================ test and build log parsing

def _int(m, i=1) -> int:
    return int(m.group(i)) if m else 0


def parse_pytest(text: str) -> dict:
    failures = []
    for m in re.finditer(r"^(?:FAILED|ERROR) (\S+?)(?: - .*)?$", text, re.M):
        if m.group(1) not in failures:
            failures.append(m.group(1))
    counts: dict[str, int] = {}
    for line in reversed(text.splitlines()):
        if re.search(r"\b\d+ (?:passed|failed|error|errors|skipped)\b", line) and re.search(r"\bin [\d.:]+s?\b|=====", line):
            for n, word in re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)", line):
                counts[word.rstrip("s") if word.startswith("error") else word] = int(n)
            break
    ran_none = bool(re.search(r"no tests ran|collected 0 items", text))
    failed = counts.get("failed", 0) + counts.get("error", 0)
    return {"passed": counts.get("passed", 0), "failed": failed or len(failures), "failures": failures,
            "found": bool(counts) or ran_none, "no_tests": ran_none and not counts}


def parse_unittest(text: str) -> dict:
    failures = []
    for m in re.finditer(r"^(?:FAIL|ERROR): (\S+) \(([\w.]+)\)", text, re.M):
        name, inner = m.group(1), m.group(2)
        ident = inner if inner.endswith("." + name) or inner == name else f"{inner}.{name}"
        if ident not in failures:
            failures.append(ident)
    ran = re.search(r"^Ran (\d+) tests? in", text, re.M)
    bad = re.search(r"^FAILED \((.*?)\)", text, re.M)
    n_bad = sum(int(n) for n in re.findall(r"=(\d+)", bad.group(1))) if bad else 0
    total = _int(ran)
    return {"passed": max(0, total - n_bad), "failed": n_bad or len(failures), "failures": failures,
            "found": bool(ran), "no_tests": bool(ran) and total == 0}


def parse_jest(text: str) -> dict:
    failures, files = [], []
    for m in re.finditer(r"^\s*● (.+?)\s*$", text, re.M):
        name = m.group(1)
        if name.startswith("Console") or name in failures:
            continue
        failures.append(name)
    for m in re.finditer(r"^\s*(?:FAIL|❯)\s+(\S+\.(?:[jt]sx?|mjs|cjs))", text, re.M):
        if m.group(1) not in files:
            files.append(m.group(1))
    tests = re.search(r"^Tests:\s+(.*)$", text, re.M) or re.search(r"^\s*Tests\s+(.*)$", text, re.M)
    passed = failed = 0
    if tests:
        line = tests.group(1)
        passed = _int(re.search(r"(\d+) passed", line))
        failed = _int(re.search(r"(\d+) failed", line))
    return {"passed": passed, "failed": failed or len(failures), "failures": failures, "files": files,
            "found": bool(tests), "no_tests": bool(re.search(r"No tests found", text))}


def parse_node_tap(text: str) -> dict:
    passed = _int(re.search(r"^# pass (\d+)", text, re.M))
    failed = _int(re.search(r"^# fail (\d+)", text, re.M))
    failures = [m.group(1).strip() for m in re.finditer(r"^not ok \d+ - (.+)$", text, re.M)]
    return {"passed": passed, "failed": failed or len(failures), "failures": failures,
            "found": bool(re.search(r"^# (?:pass|fail) \d+", text, re.M)), "no_tests": False}


def parse_cargo(text: str) -> dict:
    passed = failed = 0
    results = re.findall(r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed", text, re.M)
    for p, f in results:
        passed, failed = passed + int(p), failed + int(f)
    failures = []
    for m in re.finditer(r"^test (\S+) \.\.\. FAILED", text, re.M):
        if m.group(1) not in failures:
            failures.append(m.group(1))
    compile_error = bool(re.search(r"^error(?:\[E\d+\])?: |could not compile", text, re.M)) and not results
    return {"passed": passed, "failed": failed or len(failures), "failures": failures, "found": bool(results) or compile_error,
            "no_tests": False, "compile_error": compile_error}


def parse_go(text: str) -> dict:
    failures = []
    for m in re.finditer(r"^\s*--- FAIL: ([\w/.\-]+)", text, re.M):
        top = m.group(1).split("/")[0]
        if top not in failures:
            failures.append(top)
    ok = len(re.findall(r"^ok\s+\S+", text, re.M))
    bad = len(re.findall(r"^FAIL\s+\S+", text, re.M))
    build = bool(re.search(r"^FAIL\s+\S+ \[build failed\]|^# \S+\n\S+\.go:\d+", text, re.M))
    return {"passed": ok, "failed": len(failures) or (bad if not build else 0), "failures": failures,
            "found": bool(ok or bad or failures), "no_tests": False, "compile_error": build, "unit": "packages"}


PARSERS = {"pytest": parse_pytest, "unittest": parse_unittest, "jest": parse_jest, "vitest": parse_jest,
           "node": parse_node_tap, "cargo": parse_cargo, "go": parse_go}


def detect_parser(text: str) -> str:
    if re.search(r"^=+ .*(?:test session starts|short test summary|\d+ (?:passed|failed))", text, re.M) or re.search(r"\bcollected \d+ items?", text):
        return "pytest"
    if re.search(r"^Ran \d+ tests? in ", text, re.M):
        return "unittest"
    if re.search(r"^test result: |^running \d+ tests?", text, re.M):
        return "cargo"
    if re.search(r"^(?:ok|FAIL|---)\s+(?:PASS|FAIL|\S+\s)", text, re.M) and re.search(r"^(?:ok|FAIL)\s+\S+\s+[\d.]+s|--- FAIL", text, re.M):
        return "go"
    if re.search(r"^Tests?:\s+\d+|^\s*Tests\s+\d+|Test Suites:", text, re.M):
        return "jest"
    if re.search(r"^# (?:pass|fail) \d+", text, re.M):
        return "node"
    return ""


def parse_output(parser: str, text: str, rc: int | None) -> dict:
    """What a test run said: {passed, failed, failures, files, found, summary, ok}. Never raises."""
    text = clean_output(text)
    name = parser if parser in PARSERS else detect_parser(text)
    res = PARSERS[name](text) if name else {"passed": 0, "failed": 0, "failures": [], "found": False, "no_tests": False}
    res.setdefault("files", [])
    res["parser"] = name
    ok = (rc == 0) if rc is not None else not res["failed"]
    res["ok"] = ok and not res["failed"]
    res["summary"] = summarize(res, rc)
    return res


def summarize(res: dict, rc: int | None) -> str:
    p, f, unit = res.get("passed", 0), res.get("failed", 0), res.get("unit", "tests")
    if res.get("compile_error"):
        return "It didn't compile, so no tests ran."
    if res.get("no_tests"):
        return "No tests were found."
    if f:
        return f"{f} {'test failed' if f == 1 and unit == 'tests' else 'failed' if unit != 'tests' else 'tests failed'}" + \
               (f" and {p} passed." if p else ".")
    if rc == 0:
        return f"{p} passed." if p else "It finished without errors."
    if res.get("found"):
        return f"{p} passed but it exited with code {rc}." if p else f"It exited with code {rc}."
    return f"It exited with code {rc}." if rc is not None else "It finished."


def rerun_command(stack: dict, res: dict) -> list[str] | None:
    """The command that reruns only what failed, or None when the stack cannot do that (run everything again)."""
    fails, files = res.get("failures") or [], res.get("files") or []
    if not fails and not files:
        return None
    sid, py = stack.get("id"), (stack.get("test") or [""])[0]
    if sid == "pytest":
        return [py, "-m", "pytest", *fails]
    if sid == "unittest":  # discover again with -k: the test ids only import from the folder discover adds to sys.path
        keys = [".".join(f.split(".")[-2:]) for f in fails]
        return [*stack["test"], *[x for k in keys for x in ("-k", k)]]
    if sid == "cargo":
        return ["cargo", "test", *fails]
    if sid == "go":
        pattern = "^(" + "|".join(re.escape(f) for f in fails) + ")$"
        return ["go", "test", "./...", "-run", pattern]
    if sid == "npm" and files and stack.get("parser") in ("jest", "vitest"):
        return [*stack["test"], "--", *files]
    return None


# ================================================================ finding the error in text

PY_TB = re.compile(r"^Traceback \(most recent call last\):", re.M)
ERR_WORDS = re.compile(r"\b(error|errors|failed|failure|exception|fatal|denied|cannot|can't|couldn't|not found|no such|"
                       r"refused|timed out|panic|traceback|segmentation fault|aborted|unable to|undefined|unresolved)\b", re.I)


def _tail(text: str, n: int = 400) -> list[str]:
    lines = clean_output(text).splitlines()
    return lines[-n:]


def extract_error(text: str, max_lines: int = 40) -> dict | None:
    """Find the last error in terminal-like text: {kind, title, block, files} or None when it looks clean."""
    lines = _tail(text)
    if not lines:
        return None
    found = None

    def block(start: int, end: int) -> str:
        return "\n".join(l.rstrip() for l in lines[start:end][:max_lines]).strip("\n")

    # Python traceback: from the last "Traceback" to its exception line
    last_tb = max((i for i, l in enumerate(lines) if PY_TB.match(l)), default=None)
    if last_tb is not None:
        end = last_tb + 1
        while end < len(lines) and (lines[end].startswith((" ", "\t")) or not lines[end].strip()):
            end += 1
        title = lines[end].strip() if end < len(lines) else lines[end - 1].strip()
        # during handling of the above exception ...: keep going to the final error
        tail = end + 1
        while tail < len(lines) and lines[tail].strip() == "" or (tail < len(lines) and lines[tail].startswith(("During handling", "The above exception"))):
            tail += 1
        if tail < len(lines) and PY_TB.match(lines[tail]):
            return extract_error("\n".join(lines[tail:]), max_lines)
        found = {"kind": "python", "title": title, "block": block(max(last_tb, end - max_lines + 1), end + 1)}
    if found is None:
        for i in range(len(lines) - 1, -1, -1):
            l = lines[i]
            if re.match(r"^\s*(?:Uncaught |Unhandled )?(?:[A-Z]\w*)?Error\b.*: .+", l) and any(re.match(r"^\s+at ", x) for x in lines[i + 1:i + 14]):
                end = i + 1
                while end < len(lines) and (re.match(r"^\s+at |^\s*$|^\s*\^|^\s*code: |^Node\.js|^\}|^Require stack|^- ", lines[end]) or end - i < 3):
                    end += 1
                found = {"kind": "node", "title": l.strip(), "block": block(max(0, i - 3), end)}
                break
    if found is None:
        boundary = max((i for i, l in enumerate(lines) if re.match(r"^\s*(?:Compiling|Checking|Finished|Running|Fresh) ", l)), default=-1)
        for i in range(boundary + 1, len(lines)):  # the first real error of the last build: later ones follow from it
            l = lines[i]
            if re.match(r"^error(?:\[E\d+\])?: ", l) and not re.match(r"^error: (?:aborting|could not compile|build failed)", l):
                end = i + 1
                while end < len(lines) and lines[end].strip():
                    end += 1
                found = {"kind": "rust", "title": l.strip(), "block": block(i, end)}
                break
    if found is None:
        for i in range(len(lines) - 1, -1, -1):
            l = lines[i]
            if re.match(r"^(?:panic: |\S+\.go:\d+(?::\d+)?: )", l):
                found = {"kind": "go", "title": l.strip(), "block": block(max(0, i - 2), i + 10)}
                break
    if found is None:
        for i in range(len(lines) - 1, -1, -1):
            l = lines[i]
            if re.match(r"^\S+:\d+(?::\d+)?: (?:fatal )?error: ", l):
                found = {"kind": "compiler", "title": l.strip(), "block": block(max(0, i - 1), i + 8)}
                break
    if found is None:
        npm = [i for i, l in enumerate(lines) if re.match(r"^npm (?:ERR!|error)(?=\s)", l)]
        if npm:
            first = next((i for i in npm if re.match(r"^npm (?:ERR!|error) (?:code|missing script|Missing script|errno|ERESOLVE|\w+ ERR)", lines[i])), npm[0])
            found = {"kind": "npm", "title": re.sub(r"^npm (?:ERR!|error) ", "", lines[first]).strip(),
                     "block": block(first, min(len(lines), first + max_lines))}
    if found is None:  # pytest assertion failures: "E   assert 1 == 2"
        e_lines = [i for i, l in enumerate(lines) if re.match(r"^E\s{2,}\S", l)]
        if e_lines:
            i = e_lines[-1]
            start = i
            while start > 0 and re.match(r"^E\s", lines[start - 1]):
                start -= 1
            found = {"kind": "pytest", "title": lines[start].strip()[1:].strip(), "block": block(max(0, start - 8), i + 3)}
    if found is None:  # shell and tool errors: the last line that sounds like one, with a little context
        for i in range(len(lines) - 1, -1, -1):
            l = lines[i]
            if ERR_WORDS.search(l) and not re.match(r"^\s*(?:0 errors?|no errors?)\b", l, re.I):
                found = {"kind": "shell", "title": l.strip(), "block": block(max(0, i - 6), min(len(lines), i + 4))}
                break
    if found is None:
        return None
    found["files"] = list(dict.fromkeys(re.findall(r'File "([^"]+)", line (\d+)|(\S+\.\w{1,5}):(\d+)', found["block"])))[:6]
    found["files"] = [f"{a or c}:{b or d}" for a, b, c, d in found["files"]]
    found["title"] = found["title"][:240]
    return found


# ---- quick, offline diagnoses for the common ones

PIP_NAMES = {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn", "bs4": "beautifulsoup4",
             "dotenv": "python-dotenv", "dateutil": "python-dateutil", "serial": "pyserial", "jwt": "pyjwt",
             "Crypto": "pycryptodome", "git": "gitpython", "attr": "attrs", "magic": "python-magic", "skimage": "scikit-image",
             "OpenSSL": "pyopenssl", "usb": "pyusb", "docx": "python-docx", "fitz": "pymupdf", "zmq": "pyzmq"}
SYSTEM_PY = {"gi": "PyGObject comes from your system packages, not pip", "tkinter": "tkinter comes from your system's python-tk package",
             "_tkinter": "tkinter comes from your system's python-tk package"}
VALID_PKG = re.compile(r"^(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9][A-Za-z0-9._-]*$")


def suggest_fix(err: dict, repo: str | None = None) -> dict:
    """{cmd, why, sure}: a known cause and, when one command fixes it, that command. cmd is None when unknown."""
    text = err["block"] + "\n" + err["title"]
    repo = repo or ""
    m = re.search(r"No module named ['\"]?([\w.]+)['\"]?", text)
    if m:
        top = m.group(1).split(".")[0]
        local = repo and (os.path.exists(os.path.join(repo, top)) or os.path.exists(os.path.join(repo, top + ".py")))
        if top in SYSTEM_PY:
            return {"cmd": None, "why": f"Python can't find '{top}': {SYSTEM_PY[top]}.", "sure": True}
        if local:
            return {"cmd": None, "why": f"Python can't find '{top}', but it exists in this project. Run it from the project folder "
                                        "or with the project's virtual environment.", "sure": True}
        pkg = PIP_NAMES.get(top, top.replace("_", "-"))
        if VALID_PKG.match(pkg):
            py = _python(repo) if repo else ("python" if WIN else "python3")
            return {"cmd": f"{shlex.quote(py) if not WIN else py} -m pip install {pkg}",
                    "why": f"The Python package '{pkg}' isn't installed for this interpreter.", "sure": True}
    if "externally-managed-environment" in text:
        return {"cmd": "python3 -m venv .venv", "why": "Your system Python is managed by the OS, so pip won't install into it. "
                "Make a virtual environment, then install with .venv/bin/pip.", "sure": True}
    m = re.search(r"Cannot find (?:module|package) '([^']+)'", text)
    if m:
        name = m.group(1)
        pm = _pkg_manager(repo) if repo else "npm"
        if name.startswith((".", "/")):
            return {"cmd": None, "why": f"Node can't find the file '{name}'. Check the path and that it's built.", "sure": True}
        declared = False
        if repo:
            pj = _read_json(os.path.join(repo, "package.json"))
            declared = name in {**(pj.get("dependencies") or {}), **(pj.get("devDependencies") or {})}
        if declared:
            return {"cmd": f"{pm} install", "why": f"'{name}' is in package.json but not installed.", "sure": True}
        if VALID_PKG.match(name):
            return {"cmd": f"{pm} install {name}", "why": f"The package '{name}' isn't installed in this project.", "sure": True}
    m = re.search(r"EADDRINUSE.*?:(\d{2,5})|address already in use.*?:(\d{2,5})|port (\d{2,5}) is (?:already )?in use", text, re.I)
    if m:
        port = next(g for g in m.groups() if g)
        cmd = f"netstat -ano | findstr :{port}" if WIN else f"lsof -i :{port}"
        return {"cmd": cmd, "why": f"Something else is already listening on port {port}. This lists it so you can stop it or pick another port.",
                "sure": True}
    m = re.search(r"(?:missing script|Missing script)[:\s]+\"?([\w:.-]+)", text)
    if m and repo:
        scripts = ", ".join((_read_json(os.path.join(repo, "package.json")).get("scripts") or {}).keys()) or "none"
        return {"cmd": None, "why": f"package.json has no script called '{m.group(1)}'. Available: {scripts}.", "sure": True}
    m = re.search(r"(?:bash|zsh|sh|fish):(?: line \d+:)? (?:command not found: )?(\S+?):? command not found|command not found: (\S+)|'(\S+)' is not recognized", text)
    if m:
        name = next(g for g in m.groups() if g)
        return {"cmd": None, "why": f"'{name}' isn't installed or isn't on your PATH.", "sure": True}
    m = re.search(r"(\S+): Permission denied", text)
    if m and repo:
        path = m.group(1)
        full = path if os.path.isabs(path) else os.path.join(repo, path)
        if os.path.isfile(full) and not os.access(full, os.X_OK):
            return {"cmd": f"chmod +x {shlex.quote(path)}", "why": f"'{path}' isn't marked executable.", "sure": True}
    if re.search(r"fatal: not a git repository", text):
        return {"cmd": None, "why": "That folder isn't a git repository. You're probably in the wrong directory.", "sure": True}
    if re.search(r"ENOENT.*package\.json|no such file or directory.*package\.json", text, re.I):
        return {"cmd": None, "why": "There's no package.json here. You're probably in the wrong folder.", "sure": True}
    if re.search(r"could not find `Cargo\.toml`", text):
        return {"cmd": None, "why": "There's no Cargo.toml here. You're probably in the wrong folder.", "sure": True}
    return {"cmd": None, "why": "", "sure": False}


def parse_model_answer(text: str) -> tuple[str, str | None]:
    """A model reply as (explanation, fix command or None): the FIX: line is the command, 'none' means no safe one."""
    text = (text or "").strip()
    cmd = None
    m = re.search(r"^\s*FIX:\s*(.*?)\s*$", text, re.M | re.I)
    if m:
        cmd = m.group(1).strip().strip("`").strip()
        text = (text[:m.start()] + text[m.end():]).strip()
        if not cmd or cmd.lower() in ("none", "n/a", "no", "-"):
            cmd = None
    return re.sub(r"\s+", " ", text).strip(), cmd


# ================================================================ is a command safe to run?

BLOCKED = [
    (r"\bsudo\b|\bdoas\b|\bsu\s+-?\w*\b|\bpkexec\b", "it needs administrator rights"),
    (r"\brm\s+(?:-\w*\s+)*-\w*[rf]\w*\s+(?:-\w+\s+)*(?:/|~|\$HOME|\*|\.\s*$|\.\.)", "it deletes broadly"),
    (r"\b(?:rm|del|rmdir|rd|remove-item)\b", "it deletes files"),
    (r"\b(?:mkfs|fdisk|parted|wipefs)\b|\bdd\s+[^|;&]*\bof=", "it writes to disks"),
    (r"(?:curl|wget|iwr|invoke-webrequest)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|\biex\b|invoke-expression", "it runs a download"),
    (r"\bgit\s+(?:push|reset\s+--hard|clean|checkout\s+--|restore|branch\s+-D|stash\s+drop|rebase|filter-branch)\b", "it can lose or publish work"),
    (r"\b(?:shutdown|reboot|poweroff|halt|systemctl\s+(?:poweroff|reboot|halt))\b", "it powers the machine off"),
    (r"\bdrop\s+(?:database|table)\b|\btruncate\s+table\b", "it deletes data"),
    (r"\bchmod\s+(?:-\w+\s+)*[0-7]*7[0-7]*\s+/|\bchown\s+-R\s+\S+\s+/", "it changes permissions broadly"),
    (r":\(\)\s*\{", "it is a fork bomb"),
    (r">\s*/dev/(?:sd|nvme|disk)", "it writes to a disk"),
    (r"\b(?:npm|pnpm|yarn)\s+publish\b|\bcargo\s+publish\b|\btwine\s+upload\b|\bdocker\s+push\b", "it publishes something"),
]


def assess_command(cmd: str) -> tuple[str, str]:
    """('block', why) for commands Nimbus never runs for you, else ('confirm', ''): every fix asks first."""
    c = (cmd or "").strip()
    if not c:
        return "block", "there is no command"
    if len(c) > 400 or "\n" in c:
        return "block", "it is too long to review at a glance"
    for rx, why in BLOCKED:
        if re.search(rx, c, re.I):
            return "block", why
    return "confirm", ""


# ================================================================ where is the user? (windows, processes, cwd)

BROWSER_RX = re.compile(r"chrom|brave|vivaldi|edge|opera|thorium|helium|firefox|librewolf|zen|safari|arc", re.I)
TERMINAL_RX = re.compile(r"alacritty|kitty|foot|wezterm|gnome-terminal|konsole|xterm|urxvt|rxvt|^st(?:-|$)|tilix|terminator|ghostty|"
                         r"xfce4-terminal|windowsterminal|cmd\.exe|powershell|pwsh|conhost|mintty|iterm|apple_terminal|^terminal$|"
                         r"hyper|tabby|^rio$|cosmic-term|ptyxis|blackbox|console|lxterminal|qterminal|sakura|termite|yakuake|warp", re.I)
EDITOR_RX = re.compile(r"code|cursor|zed|jetbrains|idea|pycharm|webstorm|clion|goland|rustrover|sublime|emacs|vim|nvim|kate|nova", re.I)
SHELLS = {"bash", "zsh", "fish", "sh", "dash", "ksh", "tcsh", "csh", "nu", "xonsh", "elvish", "pwsh", "powershell", "cmd",
          "powershell.exe", "pwsh.exe", "cmd.exe", "bash.exe", "wsl.exe"}
HELPERS = {"conhost.exe", "openconsole.exe", "windowsterminal.exe", "ptyxis-agent", "gnome-pty-helper", "tmux: client", "dbus-launch",
           "ssh-agent", "gpg-agent"}


def window_kind(w: dict | None) -> str:
    if not w:
        return "unknown"
    name = f"{w.get('app') or ''} {w.get('class') or ''}".strip()
    if BROWSER_RX.search(name):
        return "browser"
    if TERMINAL_RX.search(name) or re.search(r"\b(?:cmd|powershell|pwsh|bash|zsh|fish)\b", w.get("title") or "", re.I) and not EDITOR_RX.search(name):
        return "terminal"
    if EDITOR_RX.search(name):
        return "editor"
    return "other"


def _run(*cmd: str, timeout: float = 4) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8").stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def window_pid(w: dict) -> int:
    """The process id of a window (0 when this session cannot tell)."""
    addr = str(w.get("address") or "")
    try:
        if WIN:
            import winsys
            return winsys.window_pid(int(addr))
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and have("hyprctl"):
            for c in json.loads(_run("hyprctl", "clients", "-j") or "[]"):
                if c.get("address") == addr:
                    return int(c.get("pid") or 0)
        if os.environ.get("SWAYSOCK") and have("swaymsg"):
            def walk(n):
                if str(n.get("id")) == addr:
                    return int(n.get("pid") or 0)
                for k in n.get("nodes", []) + n.get("floating_nodes", []):
                    r = walk(k)
                    if r:
                        return r
                return 0
            return walk(json.loads(_run("swaymsg", "-t", "get_tree") or "{}"))
        if have("xdotool") and addr:
            return int(_run("xdotool", "getwindowpid", str(int(addr, 16))).strip() or 0)
    except (ValueError, OSError, TypeError):
        pass
    return 0


@dataclass
class Proc:
    pid: int
    ppid: int
    pgid: int = 0
    tpgid: int = -1
    stat: str = ""
    comm: str = ""
    args: str = ""


def process_table() -> list[Proc]:
    """Every process: from ps on Linux and macOS, from CIM on Windows."""
    if WIN:
        try:
            import winsys
            r = winsys.ps("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress", timeout=20)
            data = json.loads(r.stdout or "[]")
            data = data if isinstance(data, list) else [data]
            return [Proc(int(d["ProcessId"]), int(d["ParentProcessId"] or 0), comm=str(d.get("Name") or ""), args=str(d.get("CommandLine") or ""))
                    for d in data]
        except Exception:  # noqa: BLE001
            return []
    return parse_ps(_run("ps", "-axo", "pid=,ppid=,pgid=,tpgid=,stat=,comm=,args=", timeout=6))


def parse_ps(out: str) -> list[Proc]:
    procs = []
    for line in out.splitlines():
        p = line.split(None, 6)
        if len(p) < 6:
            continue
        try:
            procs.append(Proc(int(p[0]), int(p[1]), int(p[2]), int(p[3]), p[4], os.path.basename(p[5]), p[6] if len(p) > 6 else ""))
        except ValueError:
            continue
    return procs


def descendants(procs: list[Proc], root: int) -> list[Proc]:
    kids: dict[int, list[Proc]] = {}
    for p in procs:
        kids.setdefault(p.ppid, []).append(p)
    out, todo, seen = [], [root], {root}
    while todo:
        for k in kids.get(todo.pop(), []):
            if k.pid not in seen:
                seen.add(k.pid)
                out.append(k)
                todo.append(k.pid)
    return out


def _is_shell(p: Proc) -> bool:
    return p.comm.lower().lstrip("-") in SHELLS


def foreground_job(procs: list[Proc], root: int) -> Proc | None:
    """What is running in the terminal that owns process root: the foreground job of its shell, not the idle shell."""
    tree = descendants(procs, root)
    if not tree:
        return None
    by_pid = {p.pid: p for p in procs}
    jobs = []
    for sh in (p for p in tree if _is_shell(p)):
        if sh.tpgid > 0 and sh.tpgid != sh.pgid and sh.tpgid in by_pid:  # POSIX: the tty's foreground group is not the shell's
            jobs.append(by_pid[sh.tpgid])
    if jobs:
        return max(jobs, key=lambda p: p.pid)
    if any(p.tpgid > 0 for p in tree):  # a POSIX tty and every shell is idle
        return None
    busy = [p for p in tree if not _is_shell(p) and p.comm.lower() not in HELPERS and not p.stat.startswith("Z")]
    if not busy:  # Windows: no foreground-group info, so any non-shell descendant counts
        return None
    parents = {p.ppid for p in busy}
    leaves = [p for p in busy if p.pid not in parents] or busy
    return max(leaves, key=lambda p: p.pid)


def shell_cwd(procs: list[Proc], root: int) -> str:
    """The working directory of the shell in the terminal whose process is root ('' when unknown)."""
    tree = descendants(procs, root)
    shells = [p for p in tree if _is_shell(p)] or tree
    for p in sorted(shells, key=lambda p: -p.pid):
        d = proc_cwd(p.pid)
        if d:
            return d
    return proc_cwd(root)


def proc_cwd(pid: int) -> str:
    try:
        if WIN:
            return ""
        if sys.platform.startswith("linux"):
            return os.readlink(f"/proc/{pid}/cwd")
        out = _run("lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn")
        m = re.search(r"^n(.+)$", out, re.M)
        return m.group(1) if m else ""
    except OSError:
        return ""


def cwd_from_title(title: str) -> str:
    """A folder named in a terminal's title ("me@box: ~/proj", "PS C:\\Users\\me\\proj>"), when it exists."""
    best = ""
    for m in re.finditer(r"(~[/\\][^\s:>\"']*|~(?=\s|$|:)|/[\w.@+-]+(?:/[\w.@+ -]+)*|[A-Za-z]:\\[^<>:\"|?*\n]*)", title or ""):
        p = os.path.expanduser(m.group(1).strip().rstrip(">:"))
        if os.path.isdir(p):
            best = p
    return best


# ---- the text on screen

class Unavailable(Exception):
    """A source of screen text cannot be used on this machine (the message says what to install)."""


def tmux_text() -> str:
    if not have("tmux"):
        return ""
    return _run("tmux", "capture-pane", "-p", "-J", "-S", "-300")


def kitty_text() -> str:
    if not have("kitty") or not os.environ.get("KITTY_LISTEN_ON"):
        return ""
    return _run("kitty", "@", "get-text", "--extent=all")


def wezterm_text() -> str:
    if not have("wezterm"):
        return ""
    return _run("wezterm", "cli", "get-text", "--start-line", "-300")


def scrollback_text() -> str:
    """Terminal scrollback from a multiplexer or terminal that can export it (tmux, kitty, WezTerm)."""
    for fn in (tmux_text, kitty_text, wezterm_text):
        try:
            t = fn()
        except Exception:  # noqa: BLE001
            t = ""
        if t.strip():
            return t
    return ""


def atspi_text(window: dict | None) -> str:
    """Text from the focused window through accessibility (AT-SPI on Linux, UI Automation on Windows)."""
    if WIN:
        try:
            import winsys
            script = ("Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes;"
                      "$f=[System.Windows.Automation.AutomationElement]::FocusedElement;"
                      "$w=$f; $t=$null;"
                      "for($i=0;$i -lt 6 -and $w -ne $null;$i++){ if($w.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern,[ref]$t)){break}; "
                      "$w=[System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($w)};"
                      "if($t){ $t.DocumentRange.GetText(20000) }")
            return winsys.ps(script, timeout=8).stdout or ""
        except Exception:  # noqa: BLE001
            return ""
    if MAC:
        return ""
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except (ImportError, ValueError):
        return ""
    try:
        deadline = time.time() + 2.0
        desk = Atspi.get_desktop(0)
        chunks: list[str] = []
        budget = [3000]

        def active(node) -> bool:
            try:
                return node.get_state_set().contains(Atspi.StateType.ACTIVE)
            except Exception:  # noqa: BLE001
                return False

        def collect(node, depth: int) -> None:
            if budget[0] <= 0 or depth > 14 or time.time() > deadline:
                return
            budget[0] -= 1
            try:
                iface = node.get_text_iface() if hasattr(node, "get_text_iface") else None
                if iface:
                    n = iface.get_character_count()
                    if 20 < n < 200_000:
                        chunks.append(iface.get_text(0, min(n, 60_000)))
                        return
                for i in range(node.get_child_count()):
                    collect(node.get_child_at_index(i), depth + 1)
            except Exception:  # noqa: BLE001
                return

        for i in range(desk.get_child_count()):
            app = desk.get_child_at_index(i)
            for j in range(app.get_child_count()):
                frame = app.get_child_at_index(j)
                if active(frame):
                    collect(frame, 0)
        return "\n".join(chunks)[-60_000:]
    except Exception:  # noqa: BLE001
        return ""


def ocr_text(window: dict | None) -> str:
    """OCR of the focused window with tesseract. Raises Unavailable when there is no OCR or no screenshot tool."""
    if not have("tesseract"):
        raise Unavailable("OCR needs tesseract (install the tesseract package)")
    tmp = tempfile.mkdtemp(prefix="nimbus-ocr-")
    try:
        os.chmod(tmp, 0o700)
        png = os.path.join(tmp, "w.png")
        if WIN:
            import winsys
            winsys.capture("window").save(png)
        elif MAC:
            subprocess.run(["screencapture", "-x", png], timeout=10)
        elif have("grim"):
            geo = []
            if window and window.get("at") and window.get("size"):
                geo = ["-g", f"{window['at'][0]},{window['at'][1]} {window['size'][0]}x{window['size'][1]}"]
            subprocess.run(["grim", *geo, png], timeout=10)
        elif have("scrot"):
            subprocess.run(["scrot", "-u", png], timeout=10)
        else:
            raise Unavailable("OCR needs a screenshot tool (grim or scrot)")
        if not os.path.exists(png):
            raise Unavailable("the screenshot for OCR failed")
        r = subprocess.run(["tesseract", png, "-", "--psm", "6"], capture_output=True, text=True, timeout=30, encoding="utf-8")
        return r.stdout
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def last_command() -> str:
    """The last command typed in a shell, from its history file (best effort, secrets removed)."""
    data = os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share"))
    files = [os.environ.get("HISTFILE", ""), os.path.join(data, "fish", "fish_history"), os.path.join(HOME, ".zsh_history"),
             os.path.join(HOME, ".bash_history"),
             os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "PowerShell", "PSReadLine", "ConsoleHost_history.txt")]
    files = [f for f in files if f and os.path.isfile(f)]
    if not files:
        return ""
    path = max(files, key=os.path.getmtime)
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = [l for l in tail.splitlines() if l.strip()]
    for l in reversed(lines):
        if l.startswith("- cmd: "):
            return redact(l[7:].strip())
        if l.startswith(": ") and ";" in l:
            return redact(l.split(";", 1)[1].strip())
        if not l.startswith(("  when:", "  paths:", "- ")):
            return redact(l.strip())
    return ""


@dataclass
class Seen:
    text: str = ""
    source: str = ""
    cwd: str = ""
    repo: str = ""
    kind: str = "unknown"
    notes: list[str] = field(default_factory=list)


def gather(ctx: "Context") -> Seen:
    """Everything visible about the error: text from the best source, plus the folder it happened in."""
    w = ctx.window or {}
    kind = window_kind(w)
    seen = Seen(kind=kind)
    pid = window_pid(w) if w else 0
    procs: list[Proc] = []
    if pid and kind in ("terminal", "editor"):
        procs = process_table()
        seen.cwd = shell_cwd(procs, pid)
    if not seen.cwd and kind in ("terminal", "editor"):
        seen.cwd = cwd_from_title(w.get("title", ""))
    base = seen.cwd or cwd_from_title(w.get("title", ""))
    seen.repo = (find_repo(base) if base else None) or ""
    sources: list[tuple[str, Callable[[], str]]] = []
    if kind == "browser" and ctx.bridge_call:
        sources.append(("browser console", lambda: _console_text(ctx.bridge_call)))
    if kind in ("terminal", "editor", "unknown", "other"):
        sources.append(("terminal scrollback", scrollback_text))
    sources.append(("accessibility text", lambda: atspi_text(w)))
    sources.append(("screen OCR", lambda: ocr_text(w)))
    first_text = ("", "")
    for name, fn in sources:
        try:
            t = fn() or ""
        except Unavailable as e:
            seen.notes.append(str(e))
            continue
        except Exception as e:  # noqa: BLE001
            seen.notes.append(f"{name} failed: {e}")
            continue
        if not t.strip():
            continue
        if extract_error(t):
            seen.text, seen.source = t, name
            return seen
        first_text = first_text if first_text[0] else (t, name)
    seen.text, seen.source = first_text
    return seen


def _console_text(bridge_call) -> str:
    """The page's console errors from the extension, as lines a traceback reader understands."""
    data = bridge_call("console_errors", timeout=6) or {}
    lines = []
    for e in data.get("errors", []):
        lines.append(f"{e.get('type', 'error')}: {e.get('message', '')}")
        for s in (e.get("stack") or "").splitlines()[:8]:
            lines.append("    at " + s.strip().removeprefix("at "))
    if data.get("url"):
        lines.insert(0, f"(page {data['url']})")
    return "\n".join(lines)


# ================================================================ context handed in by nimbusd

@dataclass
class Context:
    emit: Callable[[str, object], None]
    confirm: Callable[[str], bool] = lambda summary: False
    ask: Callable[[str], str] | None = None          # a text-only model: prompt in, answer out
    window: dict | None = None
    bridge_call: Callable | None = None              # Bridge.call: the browser extension
    notify: Callable[[str, str], None] | None = None
    dry: bool = False

    def say(self, text: str) -> None:
        self.emit("say", text)


# ================================================================ running things in the background

class Run:
    def __init__(self, cmd: str, cwd: str, label: str, kind: str, stack: dict | None = None) -> None:
        self.id = f"r{time.time_ns()}"
        self.cmd, self.cwd, self.label, self.kind, self.stack = cmd, cwd, label, kind, stack
        self.started = time.time()
        self.ended: float | None = None
        self.rc: int | None = None
        self.proc: subprocess.Popen | None = None
        self.buf = bytearray()
        self.truncated = False
        self.log_path = ""
        self.cancelled = False
        self.error = ""
        self.done = threading.Event()
        self.callbacks: list[Callable[["Run"], None]] = []
        self._lock = threading.Lock()

    @property
    def output(self) -> str:
        with self._lock:
            return clean_output(self.buf.decode("utf-8", "replace"))

    def _append(self, data: bytes) -> None:
        with self._lock:
            self.buf += data
            if len(self.buf) > MAX_OUTPUT:
                del self.buf[:len(self.buf) - MAX_OUTPUT]
                self.truncated = True
        if self.log_path:
            try:
                with open(self.log_path, "ab") as f:
                    f.write(data)
            except OSError:
                pass

    def wait(self, timeout: float | None = None) -> bool:
        return self.done.wait(timeout)


def _shell_argv(cmd: str) -> list[str]:
    if WIN:
        return ["powershell", "-NoProfile", "-Command", cmd]
    return ["bash", "-lc", cmd]


class Runner:
    """Starts commands in a pty (a pipe on Windows) and calls back when they exit."""

    def __init__(self, directory: str | None = None) -> None:
        self.dir = directory or os.path.join(STATE_DIR, "runs")
        self.active: dict[str, Run] = {}
        self.lock = threading.Lock()

    def running_in(self, cwd: str, kind: str | None = None) -> Run | None:
        with self.lock:
            for r in self.active.values():
                if r.cwd == cwd and (kind is None or r.kind == kind):
                    return r
        return None

    def start(self, cmd: str, cwd: str, label: str, kind: str, stack: dict | None = None,
              on_done: Callable[[Run], None] | None = None) -> Run:
        run = Run(cmd, cwd, label, kind, stack)
        if on_done:
            run.callbacks.append(on_done)
        _private_dir(self.dir)
        self.prune()
        run.log_path = os.path.join(self.dir, f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}-{run.id[-6:]}.log")
        try:
            fd = os.open(run.log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.close(fd)
        except OSError:
            run.log_path = ""
        env = dict(os.environ, CI="1", NO_COLOR="1", PYTHONUNBUFFERED="1", FORCE_COLOR="0")
        master = None
        try:
            if WIN:
                run.proc = subprocess.Popen(_shell_argv(cmd), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, creationflags=0x08000000)
                stream = run.proc.stdout
            else:
                import fcntl
                import pty
                import struct
                import termios
                master, slave = pty.openpty()
                try:
                    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 160, 0, 0))
                except OSError:
                    pass
                env["TERM"] = "xterm"
                try:
                    run.proc = subprocess.Popen(_shell_argv(cmd), cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=slave,
                                                stderr=slave, start_new_session=True, close_fds=True)
                finally:
                    os.close(slave)
                stream = None
        except (OSError, ValueError) as e:
            run.error = str(e)
            run.rc = 127
            run.ended = time.time()
            run.done.set()
            self._finish(run)
            return run
        with self.lock:
            self.active[run.id] = run
        threading.Thread(target=self._watch, args=(run, master, stream), daemon=True).start()
        return run

    def _watch(self, run: Run, master: int | None, stream) -> None:
        def pump() -> None:
            try:
                while True:
                    data = os.read(master, 65536) if master is not None else stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
                    if not data:
                        break
                    run._append(data)
            except (OSError, ValueError):
                pass

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        try:
            run.rc = run.proc.wait()
        except Exception:  # noqa: BLE001
            run.rc = -1
        reader.join(2.0)  # a grandchild holding the pty open must not keep us waiting
        if master is not None:
            try:
                os.close(master)
            except OSError:
                pass
        run.ended = time.time()
        with self.lock:
            self.active.pop(run.id, None)
        run.done.set()
        self._finish(run)

    def _finish(self, run: Run) -> None:
        for cb in list(run.callbacks):
            try:
                cb(run)
            except Exception:  # noqa: BLE001
                pass

    def cancel(self, run: Run) -> None:
        run.cancelled = True
        p = run.proc
        if not p or p.poll() is not None:
            return
        try:
            if WIN:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10)
            else:
                import signal
                os.killpg(p.pid, signal.SIGTERM)
                threading.Timer(3.0, lambda: p.poll() is None and os.killpg(p.pid, signal.SIGKILL)).start()
        except (OSError, subprocess.SubprocessError):
            pass

    def prune(self) -> None:
        try:
            files = sorted((os.path.join(self.dir, f) for f in os.listdir(self.dir) if f.endswith(".log")), key=os.path.getmtime)
        except OSError:
            return
        for f in files[:-RUN_KEEP] + [f for f in files[-RUN_KEEP:] if time.time() - os.path.getmtime(f) > 7 * 86400]:
            try:
                os.remove(f)
            except OSError:
                pass


RUNNER = Runner()


# ================================================================ watching a process until it exits

def pid_alive(pid: int) -> bool:
    if WIN:
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                return k.WaitForSingleObject(h, 0) == 0x102  # WAIT_TIMEOUT: still running
            finally:
                k.CloseHandle(h)
        except Exception:  # noqa: BLE001
            return False
    out = _run("ps", "-p", str(pid), "-o", "stat=").strip()
    return bool(out) and not out.startswith("Z")


def windows_exit_code(pid: int) -> int | None:
    """The exit code of a Windows process we can still open (None when unknown)."""
    if not WIN:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        try:
            code = wintypes.DWORD()
            return int(code.value) if k.GetExitCodeProcess(h, ctypes.byref(code)) else None
        finally:
            k.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None


GENERIC_TARGETS = {"", "it", "this", "that", "build", "builds", "the build", "test", "tests", "compile", "compilation", "install",
                   "installation", "upgrade", "update", "deploy", "deployment", "script", "command", "process", "job", "run",
                   "task", "backup", "migration", "sync", "download", "training", "render", "export", "import", "scan"}
KNOWN_TOOLS = {"make", "ninja", "cmake", "cargo", "rustc", "npm", "pnpm", "yarn", "bun", "pip", "pip3", "python", "python3", "node",
               "go", "gradle", "mvn", "maven", "dotnet", "docker", "podman", "gcc", "clang", "apt", "pacman", "yay", "paru", "brew",
               "dnf", "git", "rsync", "ffmpeg", "tar", "zip", "scp", "wget", "curl", "yt-dlp", "whisper", "terraform", "ansible",
               "kubectl", "pytest", "jest", "webpack", "vite", "tsc"}
_ARTICLES = re.compile(r"^(?:the|my|this|that|our|a|an)\s+", re.I)


def watch_target_words(phrase: str) -> str:
    p = re.sub(r"\b(?:build|compile|process|job|command|install|run)$", "", _ARTICLES.sub("", phrase.strip().lower())).strip()
    return p


def find_named_process(procs: list[Proc], name: str) -> Proc | None:
    name = name.lower().removesuffix(".exe")
    hits = [p for p in procs if p.comm.lower().removesuffix(".exe") == name and not p.stat.startswith("Z")
            and p.pid != os.getpid()]
    return max(hits, key=lambda p: p.pid) if hits else None


class Watches:
    """Background threads that wait for a process to exit and then speak."""

    def __init__(self) -> None:
        self.items: dict[int, dict] = {}
        self.lock = threading.Lock()

    def add(self, pid: int, label: str, on_exit: Callable[[dict], None], poll: float = 1.0) -> dict:
        item = {"pid": pid, "label": label, "started": time.time()}
        with self.lock:
            if pid in self.items:
                return self.items[pid]
            self.items[pid] = item

        def loop() -> None:
            while pid_alive(pid):
                time.sleep(poll)
            item["ended"] = time.time()
            item["rc"] = windows_exit_code(pid)
            with self.lock:
                self.items.pop(pid, None)
            try:
                on_exit(item)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=loop, daemon=True).start()
        return item


WATCHES = Watches()


# ================================================================ handing off to Claude Code

def terminal_launcher(cmd: str, cwd: str) -> list[str] | None:
    """argv that opens a terminal window running cmd in cwd, for the terminal this machine has."""
    if WIN:
        if have("wt"):
            return ["wt", "-d", cwd, "powershell", "-NoExit", "-Command", cmd]
        return ["powershell", "-NoExit", "-Command", f"Set-Location -LiteralPath '{cwd}'; {cmd}"]
    if MAC:
        script = f'tell application "Terminal" to do script "cd {shlex.quote(cwd)}; {cmd}"'
        return ["osascript", "-e", script.replace("\\", "\\\\")]
    inner = f"{cmd}; exec ${{SHELL:-bash}}"
    for exe, flag in (("kitty", []), ("alacritty", ["-e"]), ("foot", []), ("wezterm", ["start", "--"]), ("ghostty", ["-e"]),
                      ("gnome-terminal", ["--"]), ("konsole", ["-e"]), ("xfce4-terminal", ["-x"]), ("xterm", ["-e"])):
        if have(exe):
            extra = ["--working-directory", cwd] if exe in ("gnome-terminal", "konsole") else []
            return [exe, *extra, *flag, "bash", "-lc", inner]
    return None


def claude_prompt(err: dict, repo: str, command: str = "") -> str:
    head = f"Nimbus handed this error to you. The project is at {repo}.\n" if repo else "Nimbus handed this error to you.\n"
    if command:
        head += f"The command that failed was: {command}\n"
    return (head + "Find the cause and fix it in the project. Show me what you change.\n\nError:\n```\n"
            + redact(err["block"])[:6000] + "\n```\n")


def launch_claude_code(err: dict, repo: str, command: str = "") -> str:
    """Open Claude Code in the repo with the error as its first message. Returns what happened, or raises Unavailable."""
    exe = shutil.which("claude")
    if not exe:
        raise Unavailable("Claude Code isn't installed (npm install -g @anthropic-ai/claude-code)")
    cwd = repo or HOME
    prompt_file = os.path.join(STATE_DIR, f"handoff-{int(time.time())}.md")
    write_private(prompt_file, claude_prompt(err, repo, command))
    if WIN:
        cmd = f"claude (Get-Content -Raw -LiteralPath '{prompt_file}')"
    else:
        cmd = f'claude "$(cat {shlex.quote(prompt_file)})"'
    argv = terminal_launcher(cmd, cwd)
    if not argv:
        raise Unavailable("I couldn't find a terminal to open Claude Code in")
    subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=not WIN)
    return f"Opened Claude Code in {os.path.basename(cwd) or cwd}"


# ================================================================ understanding the request

_SUBJ = (r"(?:that|this|it|everything|the (?:build|tests?|install(?:ation)?|command|script|run|deploy(?:ment)?|compile|compilation|"
         r"server|app|code|program|migration|pipeline|job|page|site)|my (?:build|tests?|code|script|command|app|program)|"
         r"npm|pip|cargo|make|git|docker|python|node|go)")
_FAIL = (r"(?:fail(?:ed|ing)?|break|broke|broken|crash(?:ed|ing)?|error(?:ed)?(?: out)?|not working|stop(?:ped)? working|"
         r"(?:doesn't|didn't|won't|isn't) work|keep(?:s)? failing)")

INTENTS: list[tuple[str, re.Pattern]] = [
    ("claude", re.compile(r"^(?:(?:have|get|let|ask) claude(?: code)? (?:to )?(?:fix|solve|handle|debug|look at|sort out)(?: for me)? (?:it|that|this|the (?:error|problem|failure|bug|issue))"
                          r"|(?:hand|give|send|pass) (?:it|this|that|the error) (?:over )?to claude(?: code)?"
                          r"|(?:open|start|launch) claude(?: code)? (?:on|for|with) (?:this|that|the) (?:error|failure|problem|bug))$", re.I)),
    ("fix", re.compile(r"^(?:(?:yes,? )?(?:fix|solve|resolve|sort out) (?:it|that|this|the (?:error|problem|failure|issue|bug)|that error|this error)(?: for me)?"
                       r"|(?:apply|run|do|try) (?:the |that |your )?(?:suggested )?(?:fix|suggestion))$", re.I)),
    ("explain", re.compile(rf"^(?:why (?:did|does|is|was|has|are|do) {_SUBJ}(?: \w+)? (?:just )?{_FAIL}(?: again)?"
                           r"|what(?:'s| is| was) (?:this|that|the) (?:\w+ )?(?:error|exception|traceback|stack ?trace|failure|problem|bug)(?: (?:on|in) (?:my |the )?(?:screen|terminal|console))?"
                           r"|what does (?:this|that|the) (?:\w+ )?(?:error|exception|message) (?:mean|say)"
                           r"|what went wrong(?: here)?"
                           r"|explain (?:this|that|the) (?:\w+ )?(?:error|exception|traceback|stack ?trace|failure|problem|bug)(?: to me)?"
                           r"|(?:read|look at|check) (?:this|that|the) (?:\w+ )?(?:error|exception|traceback)"
                           r"|why is (?:the )?(?:build|it|that|this|my (?:build|code|app)|the (?:tests?|console|terminal)) (?:failing|broken|erroring|crashing|red)"
                           r"|(?:what|why) (?:is|'s) (?:the )?(?:terminal|console|build|compiler|it) (?:saying|complaining|failing))$", re.I)),
    ("rerun", re.compile(r"^(?:(?:re-?run|run|try|retry|redo) (?:just |only )?(?:the )?(?:failed|failing|broken|red) (?:tests?|ones|specs?)?(?: again)?"
                         r"|(?:re-?run|retry|run again|try again) (?:the )?(?:failures?|failed(?: tests?)?)"
                         r"|run (?:the )?(?:failed|failing) (?:tests? )?again)$", re.I)),
    ("tests", re.compile(r"^(?:(?:run|start|execute|kick off) (?:the |my |all |our )?(?:unit |project |repo )?tests?(?: again| now)?"
                         r"(?: (?:in|for|of|on) (?:the )?(?P<name>[\w][\w ./~-]*?)(?: (?:project|repo|repository|folder|directory))?)?(?: in the background)?"
                         r"|(?:re-?run|run) (?:the )?tests? again|test (?:this|the) (?:project|repo|repository|code))$", re.I)),
    ("build", re.compile(r"^(?:run|start|do|kick off) (?:the |a |my )?(?:build|compile)(?: again| now)?$", re.I)),
    ("cancel", re.compile(r"^(?:cancel|stop|kill|abort) (?:the |my )?(?:test(?:s| run)?|build)(?: run)?$", re.I)),
    ("watch", re.compile(r"^(?:(?:tell|let|notify|ping|alert|warn) me|let me know|give me a (?:shout|ping)) (?:when|once|as soon as|after) "
                         r"(?P<what>.+?)(?: (?:is |has |are )?(?:finish(?:es|ed)?|done|complete[ds]?|ends?|ended|stops?|stopped|exits?|exited|over|ready))$"
                         r"|^(?:watch|monitor) (?:this|the|that) (?:build|process|job|command|install|run|compile)(?: and (?:tell|let|notify|ping) me.*)?$", re.I)),
]
LABELS = {"explain": "Why it failed", "fix": "Fix the error", "claude": "Hand to Claude Code", "tests": "Run the tests", "build": "Run the build",
          "rerun": "Rerun failed tests", "watch": "Watch for the finish", "cancel": "Stop the run"}


def match(text: str) -> tuple[str, list[dict]] | None:
    """(label, [action]) when the request is an error or test-run request, else None."""
    t = re.sub(r"\s+", " ", (text or "").strip().rstrip(".!?").strip().lower())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t)
    t = re.sub(r"\s+please$", "", t)
    if not t or len(t.split()) > 14:
        return None
    for what, rx in INTENTS:
        m = rx.match(t)
        if not m:
            continue
        action = {"do": "errhelp", "what": what}
        gd = m.groupdict()
        if what == "tests" and gd.get("name"):
            action["name"] = gd["name"].strip()
        if what == "watch":
            target = watch_target_words(gd.get("what") or "")
            if target not in GENERIC_TARGETS and target.split()[0] not in KNOWN_TOOLS:
                return None  # "tell me when the timer ends" is somebody else's job
            action["target"] = target
        return LABELS[what], [action]
    return None


# ================================================================ the flows

_last: dict = {}
_last_lock = threading.Lock()


def _set_last(**kw) -> None:
    with _last_lock:
        _last.clear()
        _last.update(kw, at=time.time())


def _get_last() -> dict:
    with _last_lock:
        return dict(_last) if _last and time.time() - _last.get("at", 0) < ERROR_FRESH_S else {}


def stack_summary(repo: str) -> str:
    return ", ".join(s["label"] for s in detect_stacks(repo)) if repo else ""


def model_prompt(err: dict, repo: str, command: str) -> str:
    return ("A developer asks why this failed. Terminal or console output follows. Reply in plain text with 1-3 short sentences saying "
            "what went wrong and why, no markdown. Then a new line: FIX: followed by ONE shell command that fixes it, run from the "
            "project folder. Write FIX: none when there is no single safe command. Never use sudo, rm, git push, git reset or git clean.\n"
            f"OS: {'Windows' if WIN else 'macOS' if MAC else 'Linux'}. Project: {repo or 'unknown'}"
            + (f" ({stack_summary(repo)})" if repo and stack_summary(repo) else "")
            + (f". Last command typed: {command}" if command else "") + "\n\nOutput:\n" + redact(err["block"])[:6000])


def analyse(ctx: Context) -> tuple[dict | None, str]:
    """Read the screen and work out what went wrong. Returns (analysis dict or None, message when none)."""
    seen = gather(ctx)
    err = extract_error(seen.text) if seen.text else None
    source = seen.source
    repo = seen.repo
    if err is None:
        # a run Nimbus did itself in the last few minutes is as good as the screen
        last = load_state().get("last_failed_run") or {}
        if last and time.time() - last.get("at", 0) < ERROR_FRESH_S and last.get("error"):
            err, source, repo = last["error"], "your last run", last.get("repo") or repo
    if err is None:
        if seen.text.strip():
            return None, "I read the screen and don't see an error in it."
        hint = f" {seen.notes[0]}." if seen.notes else ""
        return None, "FAILED: I couldn't read any text on screen." + hint
    command = last_command() if seen.kind in ("terminal", "editor") else ""
    fix = suggest_fix(err, repo)
    explanation, cmd, how = fix["why"], fix["cmd"], "known"
    if not fix["sure"]:
        how = "model"
        if ctx.ask:
            try:
                explanation, cmd = parse_model_answer(ctx.ask(model_prompt(err, repo, command)))
            except Exception:  # noqa: BLE001
                explanation, cmd = "", None
        if not explanation:
            explanation = f"It says: {err['title']}"
            how = "plain"
    if cmd:
        verdict, why = assess_command(cmd)
        if verdict == "block":
            explanation += f" (I won't run the suggested command {cmd!r}: {why}.)"
            cmd = None
    info = {"err": err, "explanation": explanation, "cmd": cmd, "repo": repo, "source": source, "how": how, "command": command}
    _set_last(**info)
    if repo:
        remember_repo(repo)
    return info, ""


def explain(ctx: Context) -> str:
    info, msg = analyse(ctx)
    if info is None:
        if msg.startswith("FAILED"):
            return msg
        ctx.emit("card", {"type": "info", "icon": "task_alt", "title": "No error found", "text": msg})
        ctx.say(msg)
        return msg
    text = info["explanation"] + (f"\n\nFix: {info['cmd']}" if info["cmd"] else "")
    if info["repo"]:
        text += f"\n\nProject: {info['repo']}"
    ctx.emit("card", {"type": "answer", "q": "Why that failed", "text": text, "fix": info["cmd"] or "", "repo": info["repo"]})
    speak = _spoken(info["explanation"])
    speak += " Say fix it and I'll run the fix after you confirm." if info["cmd"] else " Say have Claude fix it if you want it handed to Claude Code."
    ctx.say(speak)
    return "explained: " + info["err"]["title"][:120]


def _spoken(text: str, limit: int = 260) -> str:
    text = re.sub(r"[`*_#]", "", text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[:max(cut.rfind(". "), cut.rfind(", "), 80)].rstrip(" ,.") + "."


def fix_it(ctx: Context) -> str:
    info = _get_last()
    if not info:
        info, msg = analyse(ctx)
        if info is None:
            return msg if msg.startswith("FAILED") else (ctx.say(msg) or msg)
    repo = info.get("repo") or ""
    cmd = info.get("cmd")
    if not cmd:
        return hand_to_claude(ctx, info)
    verdict, why = assess_command(cmd)
    if verdict == "block":
        ctx.say(f"I won't run that: {why}. I copied nothing; here it is on the card.")
        return f"refused: {why}"
    cwd = repo or HOME
    if ctx.dry:
        return f"would run {cmd} in {cwd}"
    if not ctx.confirm(f"Run the fix: {cmd}\nIn {cwd}"):
        raise PermissionError("you said no")
    run = RUNNER.start(cmd, cwd, "fix", "fix", on_done=lambda r: _fix_done(ctx, r))
    ctx.emit("card", {"type": "info", "icon": "build", "title": "Running the fix", "text": f"{cmd}\n{cwd}"})
    if run.error:
        return f"FAILED: couldn't start: {run.error}"
    run.wait(8)  # most fixes finish quickly and the answer comes straight back
    if run.done.is_set():
        return f"fix {'worked' if run.rc == 0 else 'failed'}: exit {run.rc}"
    ctx.say("Running it. I'll tell you when it's done.")
    return "fix running in the background"


def _fix_done(ctx: Context, run: Run) -> None:
    ok = run.rc == 0
    tail = "\n".join(run.output.strip().splitlines()[-6:])
    title = "Fix applied" if ok else f"The fix failed (exit {run.rc})"
    ctx.emit("card", {"type": "info", "icon": "check_circle" if ok else "error", "title": title,
                      "text": (tail or run.error or "")[:400]})
    ctx.say(("Fix applied. Run it again to check." if ok else "The fix didn't work. Say have Claude fix it to hand it over.")
            if not ctx.dry else "")
    if ctx.notify:
        ctx.notify(title, run.cmd[:80])


def hand_to_claude(ctx: Context, info: dict | None = None) -> str:
    info = info or _get_last()
    if not info:
        info, msg = analyse(ctx)
        if info is None:
            return msg
    repo = info.get("repo") or ""
    if ctx.dry:
        return f"would open Claude Code in {repo or HOME}"
    if not ctx.confirm(f"Open Claude Code in {repo or HOME} with this error?\n{info['err']['title'][:160]}"):
        raise PermissionError("you said no")
    try:
        msg = launch_claude_code(info["err"], repo, info.get("command", ""))
    except Unavailable as e:
        ctx.say(str(e))
        return f"FAILED: {e}"
    ctx.say(msg)
    return msg


# ---- tests and builds

def resolve_repo(ctx: Context, name: str = "") -> tuple[str, str]:
    """(repo, how) for a test or build request: a named project, the terminal's folder, the last used or the configured one."""
    if name:
        r = repo_by_name(name)
        if r:
            return r, "named"
        return "", f"I couldn't find a project called {name}."
    seen_cwd = ""
    w = ctx.window or {}
    kind = window_kind(w)
    if kind in ("terminal", "editor"):
        pid = window_pid(w)
        if pid:
            seen_cwd = shell_cwd(process_table(), pid)
        seen_cwd = seen_cwd or cwd_from_title(w.get("title", ""))
        repo = find_repo(seen_cwd) if seen_cwd else None
        if repo:
            return repo, "terminal"
    for cand in (load_state().get("last_repo") or "", config_repo()):
        if cand and os.path.isdir(cand):
            return cand, "last"
    return "", "I don't know which project. Open a terminal in it, or say run the tests in the project's name."


def repo_by_name(name: str) -> str:
    want = re.sub(r"[\s_-]+", "", name.lower())
    roots = [os.path.dirname(p) for p in (load_state().get("last_repo"), config_repo()) if p]
    roots += [os.path.join(HOME, d) for d in ("Projects", "projects", "dev", "code", "src", "workspace", "repos", "git", "Documents", "")]
    for root in dict.fromkeys(roots):
        try:
            for entry in os.listdir(root):
                full = os.path.join(root, entry)
                if os.path.isdir(full) and re.sub(r"[\s_-]+", "", entry.lower()) == want and not entry.startswith("."):
                    return full
        except OSError:
            continue
    return ""


def start_run(ctx: Context, kind: str, repo: str, stack: dict, argv: list[str], rerun: bool = False) -> Run | str:
    existing = RUNNER.running_in(repo)
    if existing and existing.kind in ("tests", "build"):
        return f"{existing.label} is already running in {os.path.basename(repo)}."
    cmd = join_cmd(argv)
    exe = argv[0]
    if not have(exe) and not os.path.isabs(exe):
        return f"FAILED: {exe} isn't installed, so I can't run {stack['label']} here."
    name = os.path.basename(repo)
    label = ("Rerunning failed tests" if rerun else "Running the tests" if kind == "tests" else "Running the build")
    ctx.emit("card", {"type": "info", "icon": "play_circle" if kind == "tests" else "build", "title": f"{label} in {name}",
                      "text": f"{cmd}\nI'll tell you when it's done."})
    run = RUNNER.start(cmd, repo, f"{stack['label']} {kind}", kind, stack, on_done=lambda r: _run_done(ctx, r, rerun))
    remember_repo(repo)
    return run


def _run_done(ctx: Context, run: Run, rerun: bool = False) -> None:
    out = run.output
    stack = run.stack or {}
    took = human_duration((run.ended or time.time()) - run.started)
    name = os.path.basename(run.cwd)
    if run.cancelled:
        ctx.emit("card", {"type": "info", "icon": "cancel", "title": "Stopped", "text": f"{run.label} in {name}"})
        ctx.say(f"Stopped the {run.kind} run.")
        return
    if run.error:
        ctx.emit("card", {"type": "info", "icon": "error", "title": "Couldn't start", "text": run.error})
        ctx.say(f"I couldn't start it: {run.error}")
        return
    res = parse_output(stack.get("parser", "auto"), out, run.rc)
    record = {"stack": stack.get("id"), "cmd": run.cmd, "rc": run.rc, "ok": res["ok"], "failures": res["failures"][:200],
              "files": res.get("files", [])[:50], "at": time.time(), "summary": res["summary"], "kind": run.kind}
    ok = res["ok"]
    err = None
    if not ok:
        err = extract_error(out)
        if err:
            _set_last(err=err, explanation="", cmd=None, repo=run.cwd, source="your last run", how="run", command=run.cmd)
            record["error"] = err
    rc_cmd = rerun_command(stack, res) if stack else None
    record["rerun_cmd"] = join_cmd(rc_cmd) if rc_cmd else ""

    def upd(st: dict) -> None:
        st.setdefault("repos", {}).setdefault(run.cwd, {})[("last_tests" if run.kind == "tests" else "last_build")] = record
        if not ok and err:
            st["last_failed_run"] = {"at": time.time(), "repo": run.cwd, "error": err}
        elif ok:
            st.pop("last_failed_run", None)
    save_state(upd)
    word = "Tests" if run.kind == "tests" else "Build"
    if ok:
        title, text = f"{word} passed", f"{res['summary']}\n{name} · {took}"
        say = f"{word} passed in {name}. {res['summary']}" if run.kind == "tests" else f"The build finished in {name}, in {took}."
        icon = "check_circle"
    else:
        shown = ", ".join(f.split("::")[-1] for f in res["failures"][:4])
        title = f"{word} failed" if run.kind == "build" or not res["failures"] else f"{len(res['failures'])} failed"
        text = res["summary"] + (f"\nFailed: {shown}" if shown else "") + (f"\n{err['title']}" if err and not res["failures"] else "") + f"\n{name} · {took}"
        say = f"{word} failed in {name}. {res['summary']}"
        if shown:
            say += f" Failed: {shown}."
        elif err:
            say += f" {_spoken(err['title'], 120)}"
        say += " Say rerun failed to try again." if run.kind == "tests" and rc_cmd else " Say why did that fail, for more."
        icon = "error"
    ctx.emit("card", {"type": "info", "icon": icon, "title": title, "text": text})
    ctx.say(say)
    if ctx.notify:
        ctx.notify(title, f"{name}: {res['summary']}")


def run_tests(ctx: Context, kind: str = "tests", name: str = "") -> str:
    repo, how = resolve_repo(ctx, name)
    if not repo:
        ctx.say(how)
        return how
    stack = pick_stack(repo, "test" if kind == "tests" else "build")
    if not stack:
        msg = f"I don't see a {'test' if kind == 'tests' else 'build'} setup in {os.path.basename(repo)}."
        ctx.say(msg)
        return msg
    argv = stack["test" if kind == "tests" else "build"]
    if ctx.dry:
        return f"would run {join_cmd(argv)} in {repo}"
    res = start_run(ctx, kind, repo, stack, argv)
    if isinstance(res, str):
        if not res.startswith("FAILED"):
            ctx.say(res)
        return res
    ctx.say(f"Running {'the tests' if kind == 'tests' else 'the build'} in {os.path.basename(repo)} with {stack['label']}. I'll tell you when it finishes.")
    return f"started {join_cmd(argv)} in {repo}"


def rerun_failed(ctx: Context) -> str:
    repo, how = resolve_repo(ctx)
    if not repo:
        ctx.say(how)
        return how
    last = ((load_state().get("repos") or {}).get(repo) or {}).get("last_tests")
    if not last:
        msg = f"I haven't run the tests in {os.path.basename(repo)} yet. Say run the tests."
        ctx.say(msg)
        return msg
    if last.get("ok"):
        msg = "Nothing failed last time. Say run the tests to run them all again."
        ctx.say(msg)
        return msg
    stack = next((s for s in detect_stacks(repo) if s["id"] == last.get("stack")), None) or pick_stack(repo, "test")
    if not stack:
        msg = "I don't see a test setup here any more."
        ctx.say(msg)
        return msg
    argv = shlex.split(last["rerun_cmd"], posix=not WIN) if last.get("rerun_cmd") else stack["test"]
    if ctx.dry:
        return f"would run {join_cmd(argv)} in {repo}"
    res = start_run(ctx, "tests", repo, stack, argv, rerun=bool(last.get("rerun_cmd")))
    if isinstance(res, str):
        if not res.startswith("FAILED"):
            ctx.say(res)
        return res
    n = len(last.get("failures") or [])
    ctx.say(f"Rerunning the {n} failed test{'s' if n != 1 else ''}." if last.get("rerun_cmd") else
            "I can't rerun just the failures with this setup, so I'm running everything again.")
    return f"started {join_cmd(argv)} in {repo}"


def cancel_run(ctx: Context) -> str:
    with RUNNER.lock:
        runs = list(RUNNER.active.values())
    if not runs:
        ctx.say("Nothing is running.")
        return "nothing running"
    for r in runs:
        RUNNER.cancel(r)
    return f"stopped {len(runs)} run(s)"


def watch(ctx: Context, target: str = "") -> str:
    """Speak when a process exits: Nimbus's own run, the terminal's foreground job, or a named program."""
    procs = process_table()
    run = None
    with RUNNER.lock:
        runs = list(RUNNER.active.values())
    if runs and target in ("", "it", "this", "that", "test", "tests"):
        run = max(runs, key=lambda r: r.started)
        if run.done.is_set():
            run = None
    if run is not None:
        ctx.say(f"I'll tell you when {run.label} finishes. It will say how it went.")
        return f"{run.label} already reports when it finishes"
    proc = None
    w = ctx.window or {}
    if target in GENERIC_TARGETS:
        pid = window_pid(w) if w else 0
        if pid:
            proc = foreground_job(procs, pid)
            if proc is None and window_kind(w) in ("terminal", "editor"):
                msg = "Nothing is running in that terminal right now."
                ctx.say(msg)
                return msg
        if proc is None:
            msg = "I can't tell which process you mean. Say the program's name, like tell me when cargo finishes."
            ctx.say(msg)
            return msg
    else:
        name = target.split()[0]
        proc = find_named_process(procs, name)
        if proc is None:
            msg = f"I don't see {name} running."
            ctx.say(msg)
            return msg
    label = proc.comm or f"process {proc.pid}"
    seen_window = dict(w)
    if ctx.dry:
        return f"would watch {label} (pid {proc.pid})"

    def done(item: dict) -> None:
        took = human_duration(item["ended"] - item["started"])
        rc = item.get("rc")
        outcome = ""
        text = ""
        try:  # the scrollback shows how it ended where the terminal can export it
            text = scrollback_text()
        except Exception:  # noqa: BLE001
            text = ""
        err = extract_error(text[-6000:]) if text else None
        if rc not in (None, 0):
            outcome = f" It exited with code {rc}."
        elif err and rc is None and re.search(r"\b(error|failed|fatal|panic)\b", err["title"], re.I):
            outcome = f" It may have failed: {_spoken(err['title'], 100)}"
        title = f"{item['label']} finished"
        ctx.emit("card", {"type": "info", "icon": "check_circle" if not outcome else "error", "title": title,
                          "text": f"Took {took}.{outcome}".strip()})
        ctx.say(f"{item['label']} has finished after {took}.{outcome}")
        if err and outcome:
            _set_last(err=err, explanation="", cmd=None, repo="", source="the terminal", how="watch", command=item["label"])
        if ctx.notify:
            ctx.notify(title, f"Took {took}.{outcome}")

    WATCHES.add(proc.pid, label, done)
    ctx.emit("card", {"type": "info", "icon": "visibility", "title": f"Watching {label}", "text": "I'll tell you when it finishes."})
    ctx.say(f"Okay, I'll tell you when {label} finishes.")
    return f"watching {label} (pid {proc.pid})"


def run(action: dict, ctx: Context) -> str:
    """Do an errhelp action built by match(). Returns the result line nimbusd logs (FAILED... falls back to the model)."""
    what = action.get("what")
    if what == "explain":
        return explain(ctx)
    if what == "fix":
        return fix_it(ctx)
    if what == "claude":
        return hand_to_claude(ctx)
    if what in ("tests", "build"):
        return run_tests(ctx, what, str(action.get("name") or ""))
    if what == "rerun":
        return rerun_failed(ctx)
    if what == "watch":
        return watch(ctx, str(action.get("target") or ""))
    if what == "cancel":
        return cancel_run(ctx)
    raise ValueError(f"unknown errhelp action {what!r}")
