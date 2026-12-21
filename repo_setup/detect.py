"""Stack detection: read the cloned tree (never execute anything) and report what it is made of.

`detect(root)` -> Detection with one StackHit per recognised stack (and per sub-folder for monorepos), each with
facts the planner turns into steps: package manager, version requirements, scripts, entry points, ports, system
libraries. Providers are plain functions `fn(dir, rel, ctx) -> StackHit | None`; add one to extend."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import safety
from .model import EnvKey, _Json

try:  # Python 3.11+
    import tomllib as _toml_lib
except ImportError:  # pragma: no cover
    _toml_lib = None

SKIP_DIRS = {"node_modules", ".git", "vendor", "docs", "doc", "test", "tests", "examples", "example", "third_party", "thirdparty",
             "external", "build", "dist", "target", "venv", ".venv", "__pycache__", "assets", "images", "scripts", "samples", "site-packages"}
MAX_READ = 400_000


@dataclass
class StackHit(_Json):
    id: str = ""
    confidence: float = 0.8
    root: str = "."  # folder of the manifest, relative to the clone
    facts: dict = field(default_factory=dict)


@dataclass
class Detection(_Json):
    root: str = ""
    name: str = ""
    stacks: list[StackHit] = field(default_factory=list)
    env_keys: list[EnvKey] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def all(self, sid: str) -> list[StackHit]:
        return [s for s in self.stacks if s.id == sid]

    def get(self, sid: str) -> StackHit | None:
        hits = self.all(sid)
        return hits[0] if hits else None

    def has(self, sid: str) -> bool:
        return bool(self.all(sid))

    def ids(self) -> list[str]:
        out: list[str] = []
        for s in self.stacks:
            if s.id not in out:
                out.append(s.id)
        return out


# ---------------------------------------------------------------- readers
def _isfile(p) -> bool:
    """A regular file, and not a link: a repo's link to ~/.ssh or /etc must not count as its manifest."""
    p = Path(p)
    return p.is_file() and not p.is_symlink()


def _text(p: Path, limit: int = MAX_READ) -> str:
    """A regular file's text. A symlink is never followed: a cloned repo could point one at ~/.ssh or /etc."""
    try:
        if Path(p).is_symlink() or not Path(p).is_file():
            return ""
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def _json(p: Path) -> dict:
    try:
        v = json.loads(_text(p))
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def _toml(p: Path) -> dict:
    if not _toml_lib or not _isfile(p):
        return {}
    try:
        return _toml_lib.loads(_text(p))
    except (ValueError, TypeError):
        return {}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _req_names(text: str, base: Path | None = None, depth: int = 0) -> set[str]:
    out: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith(("-r ", "--requirement")) and base is not None and depth < 2:
            ref = line.split(None, 1)[1].strip()
            out |= _req_names(_text(base / ref), base, depth + 1)
            continue
        if line.startswith("-") or "://" in line and "#egg=" not in raw:
            continue
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if m:
            out.add(_norm(m.group(1)))
    return out


def _ls(d: Path) -> set[str]:
    try:
        return {p.name for p in d.iterdir() if not p.is_symlink()}
    except OSError:
        return set()


def _first_port(text: str) -> int:
    m = re.search(r"(?:--port[= ]|-p[= ]|\bPORT=|\b\w*port\s*[=:]\s*)(\d{2,5})\b", text)
    return int(m.group(1)) if m and 80 <= int(m.group(1)) <= 65535 else 0


# ---------------------------------------------------------------- env example
_ENV_FILES = (".env.example", ".env.sample", ".env.template", "example.env", "env.example", ".env.dist", ".env.default", "sample.env")
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS|CREDENTIAL|PRIVATE|AUTH|DSN|WEBHOOK)", re.I)
_GENERATED = re.compile(r"(SECRET_KEY|JWT_SECRET|SESSION_SECRET|ENCRYPTION_KEY|APP_KEY|AUTH_SECRET|NEXTAUTH_SECRET|COOKIE_SECRET|SALT)$", re.I)
_PLACEHOLDER = re.compile(r"^(your[-_ ]|<.*>$|xxx+|changeme|change[-_]me|replace|todo|insert|\.\.\.|sk-\.\.\.|\$\{|example|placeholder|secret$|password$)", re.I)


def env_keys(root: Path) -> list[EnvKey]:
    """Names (never values) from an example env file, classified: secret (ask via masked field), generated (Nimbus
    makes a random value), default (the example value is usable), ask (plain question)."""
    path = next((root / n for n in _ENV_FILES if _isfile((root / n))), None)
    if not path:
        return []
    keys: list[EnvKey] = []
    comment = ""
    seen = set()
    for raw in _text(path).splitlines():
        line = raw.strip()
        if line.startswith("#"):
            body = line.lstrip("# ").strip()
            m = re.match(r"([A-Z][A-Z0-9_]{2,})\s*=(.*)$", body)  # a commented-out variable is optional
            if m and m.group(1) not in seen:
                seen.add(m.group(1))
                keys.append(EnvKey(m.group(1), "default" if m.group(2).strip() and not _PLACEHOLDER.match(m.group(2).strip()) else "ask",
                                   "", False, "optional (commented out in the example)"))
                comment = ""
            else:
                comment = body[:120]
            continue
        m = re.match(r"(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not m:
            comment = ""
            continue
        name, val = m.group(1), m.group(2).strip().strip("'\"")
        if name in seen:
            continue
        seen.add(name)
        blank = val == "" or bool(_PLACEHOLDER.match(val))
        if _GENERATED.search(name) and blank:
            kind, req = "generated", False
        elif _SECRET_NAME.search(name) and (blank or len(val) > 12 and re.search(r"[A-Za-z]", val) and re.search(r"\d", val)):
            kind, req = "secret", blank
        elif blank:
            kind, req = "ask", False
        else:
            kind, req = "default", False
        optional = bool(re.search(r"optional", comment, re.I))
        keys.append(EnvKey(name, kind, "" if kind in ("secret", "generated") else val[:80], req and not optional, comment))
        comment = ""
    return keys


# ---------------------------------------------------------------- python
_PY_GUI = {"pyqt5", "pyqt6", "pyside2", "pyside6", "customtkinter", "kivy", "pygame", "wxpython", "dearpygui", "flet", "tkinter"}
_PY_ENTRY_FILES = ("main.py", "app.py", "run.py", "server.py", "start.py", "webui.py", "launch.py", "gui.py", "cli.py", "__main__.py")
_PY_SERVER_PORTS = {"streamlit": 8501, "gradio": 7860, "flask": 5000, "fastapi": 8000, "django": 8000, "uvicorn": 8000, "aiohttp": 8080,
                    "tornado": 8888, "sanic": 8000, "bottle": 8080, "nicegui": 8080, "reflex": 3000}


def _py_spec(d: Path, pp: dict) -> str:
    v = _text(d / ".python-version").strip().splitlines()
    if v and re.match(r"(?:cpython-)?\d", v[0].strip()):
        return v[0].strip().replace("cpython-", "")
    m = re.search(r"python-?\s*(\d[\d.]*)", _text(d / "runtime.txt"))
    if m:
        return m.group(1)
    m = re.search(r"^python\s+(\d[\d.]*)", _text(d / ".tool-versions"), re.M)
    if m:
        return m.group(1)
    rp = (pp.get("project") or {}).get("requires-python")
    if rp:
        return str(rp)
    poetry = (pp.get("tool") or {}).get("poetry") or {}
    if isinstance(poetry.get("dependencies"), dict) and poetry["dependencies"].get("python"):
        return str(poetry["dependencies"]["python"])
    m = re.search(r"python_version\s*=\s*\"([\d.]+)\"", _text(d / "Pipfile"))
    if m:
        return m.group(1)
    for n in ("environment.yml", "environment.yaml"):
        m = re.search(r"-\s*python\s*([=<>~!]+\s*[\d.*]+(?:\s*,\s*[<>=!]+\s*[\d.]+)?)", _text(d / n))
        if m:
            return m.group(1).replace("==", "").lstrip("=").strip()
    m = re.search(r"python_requires\s*=\s*[\"']([^\"']+)", _text(d / "setup.py") + _text(d / "setup.cfg"))
    if m:
        return m.group(1)
    m = re.search(r"python_requires\s*=\s*(\S[^\n]*)", _text(d / "setup.cfg"))
    return m.group(1).strip() if m else ""


def _py_entry(d: Path, files: set[str], deps: set[str], scripts: list[str], repo: str, pkg_dirs: list[str]) -> dict | None:
    """The entry point, only when its name is safe to put in a command line (cmd.exe and PowerShell read & ; ` as syntax)."""
    e = _py_entry_raw(d, files, deps, scripts, repo, pkg_dirs)
    return e if e and safety.safe_name(e.get("value")) else None


def _py_entry_raw(d: Path, files: set[str], deps: set[str], scripts: list[str], repo: str, pkg_dirs: list[str]) -> dict | None:
    gui = bool(deps & _PY_GUI)
    if scripts:
        return {"type": "script", "value": scripts[0], "kind": "cli", "port": 0, "why": "console script in pyproject"}
    cands = [f for f in _PY_ENTRY_FILES if f in files and f != "__main__.py"]
    if f"{repo}.py" in files and f"{repo}.py" not in cands:
        cands.append(f"{repo}.py")
    for name in ("streamlit_app.py", "Home.py"):
        if name in files:
            cands.insert(0, name)
    for f in cands:
        src = _text(d / f, 60_000)
        stem = f[:-3]
        if "streamlit" in deps and re.search(r"^\s*(import|from)\s+streamlit", src, re.M):
            return {"type": "streamlit", "value": f, "kind": "server", "port": 8501, "why": f"{f} imports streamlit"}
        if re.search(r"FastAPI\s*\(", src):
            m = re.search(r"^(\w+)\s*=\s*FastAPI\s*\(", src, re.M)
            return {"type": "uvicorn", "value": f"{stem}:{m.group(1) if m else 'app'}", "kind": "server",
                    "port": _first_port(src) or 8000, "why": f"{f} defines a FastAPI app"}
        if re.search(r"Flask\s*\(\s*__name__", src) and "gradio" not in deps:
            return {"type": "flask", "value": f, "kind": "server", "port": _first_port(src) or 5000, "why": f"{f} defines a Flask app"}
        if "gradio" in deps and re.search(r"\.launch\s*\(", src):
            return {"type": "file", "value": f, "kind": "server", "port": _first_port(src) or 7860, "why": f"{f} launches Gradio"}
        if f == "manage.py" or ("django" in deps and f == "manage.py"):
            return {"type": "django", "value": f, "kind": "server", "port": 8000, "why": "Django project"}
    if "manage.py" in files and "django" in deps:
        return {"type": "django", "value": "manage.py", "kind": "server", "port": 8000, "why": "Django project"}
    for pkg in pkg_dirs:
        if _isfile((d / pkg / "__main__.py")):
            return {"type": "module", "value": pkg.replace("/", "."), "kind": "gui" if gui else "cli", "port": 0, "why": f"{pkg}/__main__.py"}
    if cands:
        f = cands[0]
        port = _first_port(_text(d / f, 60_000))
        fw = next((k for k in _PY_SERVER_PORTS if k in deps), "")
        kind = "gui" if gui else "server" if (port or fw) else "cli"
        return {"type": "file", "value": f, "kind": kind, "port": port or (_PY_SERVER_PORTS.get(fw, 0) if kind == "server" else 0),
                "why": f"{f} at the top level"}
    return None


def _python(d: Path, rel: str, ctx) -> StackHit | None:
    files = _ls(d)
    pp = _toml(d / "pyproject.toml")
    has_pp = "pyproject.toml" in files
    reqs = [n for n in ("requirements.txt", "requirements/base.txt", "requirements/prod.txt", "requirements/common.txt", "requirements/main.txt")
            if _isfile((d / n))]
    marks = {"uv.lock", "poetry.lock", "Pipfile", "Pipfile.lock", "pdm.lock", "environment.yml", "environment.yaml", "setup.py", "setup.cfg"}
    if not (has_pp or reqs or files & marks):
        return None
    tool = pp.get("tool") or {}
    proj = pp.get("project") or {}
    poetry = tool.get("poetry") or {}
    if "uv.lock" in files or "uv" in tool:
        mgr = "uv"
    elif "poetry.lock" in files or poetry:
        mgr = "poetry"
    elif {"Pipfile", "Pipfile.lock"} & files:
        mgr = "pipenv"
    elif "pdm.lock" in files or "pdm" in tool:
        mgr = "pdm"
    elif {"environment.yml", "environment.yaml"} & files:
        mgr = "conda"
    elif reqs:
        mgr = "pip"
    elif has_pp and (proj or "build-system" in pp):
        mgr = "pip-project"
    elif "setup.py" in files or "setup.cfg" in files:
        mgr = "pip-setup"
    else:
        return None
    deps: set[str] = set()
    for n in reqs:
        deps |= _req_names(_text(d / n), d)
    for n in sorted(files):
        if re.fullmatch(r"requirements[-_.](?!dev|test|lint|docs)[\w.-]*\.txt", n):
            deps |= _req_names(_text(d / n), d)
    for item in proj.get("dependencies") or []:
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", str(item))
        if m:
            deps.add(_norm(m.group(1)))
    deps |= {_norm(k) for k in (poetry.get("dependencies") or {}) if k != "python"}
    pipfile = _text(d / "Pipfile")
    if pipfile:
        sect = pipfile.split("[packages]", 1)[-1].split("[dev-packages]")[0]
        deps |= {_norm(m) for m in re.findall(r"^([A-Za-z0-9][\w.-]*)\s*=", sect, re.M)}
    scripts = list((proj.get("scripts") or {}).keys()) or list((poetry.get("scripts") or {}).keys())
    pkg_dirs = [n for n in sorted(files | ({f"src/{x}" for x in _ls(d / "src")} if "src" in files else set()))
                if _isfile((d / n / "__init__.py")) and not n.startswith(("test", "docs", "tests"))]
    py_files = {n for n in files if n.endswith(".py")}
    gpu = sorted(deps & {"torch", "torchvision", "torchaudio", "tensorflow", "jax", "jaxlib", "onnxruntime-gpu", "xformers", "bitsandbytes"})
    needs = sorted(deps & {"psycopg2", "mysqlclient", "dlib", "pyaudio", "pygobject", "pycairo", "pyodbc", "python-ldap", "soundfile",
                           "pygame", "wxpython"})
    facts = {
        "manager": mgr, "spec": _py_spec(d, pp), "requirements": reqs, "deps": sorted(deps), "gpu_deps": gpu, "native_deps": needs,
        "has_lock": bool({"uv.lock", "poetry.lock", "Pipfile.lock", "pdm.lock"} & files),
        "installable": ("build-system" in pp and bool(proj or poetry)) or "setup.py" in files or "setup.cfg" in files,
        "scripts": scripts, "entry": _py_entry(d, py_files | files, deps, scripts, ctx["name"], pkg_dirs),
        "torch": bool({"torch"} & deps), "pinned_cuda": any("+cu" in _text(d / n) for n in reqs),
    }
    return StackHit("python", 0.9 if mgr in ("uv", "poetry", "pip") else 0.8, rel, facts)


# ---------------------------------------------------------------- node
_NODE_FRAMEWORK_PORTS = {"next": 3000, "nuxt": 3000, "vite": 5173, "astro": 4321, "@sveltejs/kit": 5173, "react-scripts": 3000,
                         "@angular/cli": 4200, "gatsby": 8000, "webpack-dev-server": 8080, "@remix-run/dev": 3000, "express": 3000,
                         "fastify": 3000, "koa": 3000, "@nestjs/core": 3000, "hono": 3000, "@hapi/hapi": 3000}


def _node_spec(d: Path, pj: dict) -> str:
    for n in (".nvmrc", ".node-version"):
        t = _text(d / n).strip().splitlines()
        if t and t[0].strip():
            return t[0].strip()
    m = re.search(r"^(?:nodejs|node)\s+(\d[\d.]*)", _text(d / ".tool-versions"), re.M)
    if m:
        return m.group(1)
    v = (pj.get("volta") or {}).get("node")
    if v:
        return str(v)
    return str((pj.get("engines") or {}).get("node") or "")


def _node(d: Path, rel: str, ctx) -> StackHit | None:
    files = _ls(d)
    if "package.json" not in files:
        return None
    pj = _json(d / "package.json")
    if not pj:
        return None
    deps = set((pj.get("dependencies") or {})) | set((pj.get("devDependencies") or {}))
    scripts = {k: str(v) for k, v in (pj.get("scripts") or {}).items()}
    pm_field = str(pj.get("packageManager") or "")
    if pm_field:
        pm, pm_ver = (pm_field.split("@", 1) + [""])[:2]
        pm_ver = pm_ver.split("+")[0]
    else:
        pm, pm_ver = "", ""
    if pm not in ("npm", "pnpm", "yarn", "bun"):  # the field is repo text: only these four names are ever run
        pm, pm_ver = "", ""
    if not re.fullmatch(r"\d+(?:\.\d+){0,2}(?:-[0-9A-Za-z.]+)?", pm_ver):  # and only a plain version ever reaches `npx pnpm@<version>`
        pm_ver = ""
    if not pm:
        pm = ("bun" if {"bun.lockb", "bun.lock"} & files else "pnpm" if "pnpm-lock.yaml" in files else
              "yarn" if "yarn.lock" in files else "npm")
    lock = {"npm": bool({"package-lock.json", "npm-shrinkwrap.json"} & files), "pnpm": "pnpm-lock.yaml" in files,
            "yarn": "yarn.lock" in files, "bun": bool({"bun.lockb", "bun.lock"} & files)}.get(pm, False)
    fw = [k for k in _NODE_FRAMEWORK_PORTS if k in deps]
    electron = "electron" in deps
    tauri = "@tauri-apps/cli" in deps
    kind = "gui" if electron else "server" if fw else "cli"
    entry = None
    pick = None
    if electron:
        pick = next((s for s in ("start", "dev", "electron", "app") if s in scripts), None)
    elif "build" in scripts and "start" in scripts and fw:
        pick = "start"
    else:
        pick = next((s for s in ("start", "dev", "serve", "develop", "preview") if s in scripts), None)
    if pick:
        port = _first_port(scripts[pick]) or next((_NODE_FRAMEWORK_PORTS[k] for k in fw), 0)
        if not fw and not _first_port(scripts[pick]) and not re.search(r"server|serve|express|http|listen", scripts[pick] + " " + " ".join(deps)):
            port = 0
        entry = {"type": "script", "value": pick, "kind": kind if (kind != "cli" or port == 0) else "server", "port": port,
                 "build": "build" in scripts and pick == "start" and not electron,
                 "why": f"package.json script '{pick}'"}
        if port and entry["kind"] == "cli":
            entry["kind"] = "server"
    elif pj.get("bin"):
        b = pj["bin"]
        entry = {"type": "bin", "value": b if isinstance(b, str) else next(iter(b.values())), "kind": "cli", "port": 0,
                 "why": "bin in package.json"}
    elif pj.get("main") and not fw:
        entry = {"type": "main", "value": str(pj["main"]), "kind": "cli", "port": 0, "why": "main in package.json"}
    if entry and entry["type"] in ("bin", "main"):  # a path, never an option or something outside the folder
        v = str(entry["value"]).replace("\\", "/")
        v = v[2:] if v.startswith("./") else v
        entry = {**entry, "value": v} if safety.safe_name(v) else None
    tauri_major = 0
    if tauri:
        m = re.search(r"\d+", str((pj.get("devDependencies") or {}).get("@tauri-apps/cli") or (pj.get("dependencies") or {}).get("@tauri-apps/cli") or ""))
        tauri_major = int(m.group()) if m else 2
    facts = {
        "manager": pm, "manager_version": pm_ver, "lock": lock, "spec": _node_spec(d, pj), "scripts": scripts, "framework": fw,
        "electron": electron, "tauri": tauri, "tauri_major": tauri_major, "workspaces": bool(pj.get("workspaces")),
        "private": bool(pj.get("private")), "entry": entry, "name": str(pj.get("name") or ""),
        "has_build": "build" in scripts, "native_deps": sorted(deps & {"sharp", "sqlite3", "better-sqlite3", "node-gyp", "canvas", "bcrypt", "node-sass", "serialport"}),
        "deps_count": len(deps), "berry": ".yarnrc.yml" in files or (pm == "yarn" and bool(pm_ver) and not pm_ver.startswith("1.")),
    }
    return StackHit("node", 0.9, rel, facts)


# ---------------------------------------------------------------- rust / go
def _rust(d: Path, rel: str, ctx) -> StackHit | None:
    ct = d / "Cargo.toml"
    if not _isfile(ct):
        return None
    cargo = _toml(ct)
    pkg = cargo.get("package") or {}
    ws = cargo.get("workspace") or {}
    bins: list[str] = [b.get("name") for b in cargo.get("bin") or [] if isinstance(b, dict) and b.get("name")]
    members = [m for m in (ws.get("members") or []) if "*" not in str(m)]
    for mem in members[:30]:
        mc = _toml(d / mem / "Cargo.toml")
        mp = mc.get("package") or {}
        mb = [b.get("name") for b in mc.get("bin") or [] if isinstance(b, dict) and b.get("name")]
        if mb:
            bins += mb
        elif _isfile((d / mem / "src" / "main.rs")) and mp.get("name"):
            bins.append(mp["name"])
    if pkg.get("name") and _isfile((d / "src" / "main.rs")) and pkg["name"] not in bins:
        bins.append(pkg["name"])
    chan = ""
    for n in ("rust-toolchain.toml", "rust-toolchain"):
        t = _text(d / n)
        m = re.search(r"channel\s*=\s*\"([^\"]+)\"", t) or re.match(r"\s*([\w.-]+)\s*$", t)
        if m:
            chan = m.group(1)
            break
    dep_text = json.dumps(cargo.get("dependencies") or {}) + _text(d / "Cargo.lock", 800_000)
    tauri = "tauri" in (cargo.get("dependencies") or {}) or _isfile((d / "tauri.conf.json"))
    repo = ctx["name"]
    facts = {"bins": bins, "bin": next((b for b in bins if b == repo), bins[0] if bins else ""), "workspace": bool(ws), "channel": chan,
             "tauri": tauri, "openssl": 'name = "openssl-sys"' in dep_text or "openssl" in (cargo.get("dependencies") or {}),
             "build_rs": _isfile((d / "build.rs")), "library_only": not bins, "name": pkg.get("name", ""),
             "cli": bool({"clap", "structopt", "argh", "bpaf", "pico-args", "lexopt"} & set((cargo.get("dependencies") or {})))}
    return StackHit("rust", 0.9, rel, facts)


def _go(d: Path, rel: str, ctx) -> StackHit | None:
    gm = d / "go.mod"
    if not _isfile(gm):
        return None
    t = _text(gm, 20_000)
    ver = re.search(r"^go\s+(\d+(?:\.\d+)*)", t, re.M)
    tc = re.search(r"^toolchain\s+go(\d+(?:\.\d+)*)", t, re.M)
    mains: list[str] = []
    if "package main" in _text(d / "main.go", 4000):
        mains.append(".")
    cmd = d / "cmd"
    if cmd.is_dir():
        for sub in sorted(_ls(cmd))[:30]:
            if _isfile((cmd / sub / "main.go")) or any(n.endswith(".go") and "package main" in _text(cmd / sub / n, 4000) for n in _ls(cmd / sub)):
                mains.append(f"cmd/{sub}")
    repo = ctx["name"]
    pick = next((m for m in mains if m.split("/")[-1] == repo), mains[0] if mains else "")
    return StackHit("go", 0.9, rel, {"version": ver.group(1) if ver else "", "toolchain": tc.group(1) if tc else "", "mains": mains,
                                       "main": pick, "binary": (repo if pick in (".", "") else pick.split("/")[-1]),
                                       "module": (re.search(r"^module\s+(\S+)", t, re.M) or [None, ""])[1],
                                       "cgo": bool(re.search(r"^import \"C\"", _text(d / "main.go", 20_000), re.M)),
                                       "cli": bool(re.search(r"spf13/cobra|urfave/cli|alecthomas/kong|\"flag\"", _text(d / "main.go", 20_000) + _text(d / "go.mod", 20_000)))})


# ---------------------------------------------------------------- containers
_COMPOSE = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")


def _compose(d: Path, rel: str, ctx) -> StackHit | None:
    f = next((n for n in _COMPOSE if _isfile((d / n))), None)
    if not f:
        return None
    t = _text(d / f)
    sect = re.search(r"^services:\s*\n((?:[ \t]+.*\n?|\s*\n)*)", t + "\n", re.M)
    body = sect.group(1) if sect else ""
    services = re.findall(r"^  ([A-Za-z0-9][\w.-]*):\s*$", body, re.M)
    ports: list[int] = []
    for m in re.finditer(r"^\s+-\s*[\"']?(?:[\d.]+:)?(\d{2,5})(?::(\d{2,5}))?(?:/\w+)?[\"']?\s*$", body, re.M):
        ports.append(int(m.group(1)))
    required = sorted(set(re.findall(r"\$\{(\w+):\?", t)))
    env_files = sorted(set(re.findall(r"env_file:\s*\n?\s*-?\s*([\w./-]+)", t)))
    return StackHit("compose", 0.95, rel, {"file": f, "services": services, "ports": sorted(set(ports)), "has_build": bool(re.search(r"^\s+build:", t, re.M)),
                                           "required_vars": required, "env_files": env_files, "privileged": bool(re.search(r"privileged:\s*true|/var/run/docker\.sock", t))})


def _dockerfile(d: Path, rel: str, ctx) -> StackHit | None:
    f = d / "Dockerfile"
    if not _isfile(f):
        return None
    t = _text(f, 60_000)
    ports = [int(p) for p in re.findall(r"^EXPOSE\s+(\d+)", t, re.M | re.I)]
    return StackHit("dockerfile", 0.7, rel, {"ports": ports, "base": (re.search(r"^FROM\s+(\S+)", t, re.M | re.I) or [None, ""])[1]})


# ---------------------------------------------------------------- make / cmake / meson / autotools / just / task
def _make(d: Path, rel: str, ctx) -> StackHit | None:
    f = next((n for n in ("GNUmakefile", "Makefile", "makefile") if _isfile((d / n))), None)
    if not f:
        return None
    t = _text(d / f)
    targets = []
    for m in re.finditer(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*:(?!=)", t, re.M):
        if m.group(1) not in targets and not m.group(1).startswith("."):
            targets.append(m.group(1))
    return StackHit("make", 0.5, rel, {"file": f, "targets": targets[:60]})


def _just(d: Path, rel: str, ctx) -> StackHit | None:
    f = next((n for n in ("justfile", "Justfile", ".justfile") if _isfile((d / n))), None)
    if not f:
        return None
    return StackHit("just", 0.4, rel, {"targets": re.findall(r"^([A-Za-z][\w-]*)[^:\n=]*:(?!=)", _text(d / f), re.M)[:60]})


def _task(d: Path, rel: str, ctx) -> StackHit | None:
    f = next((n for n in ("Taskfile.yml", "Taskfile.yaml") if _isfile((d / n))), None)
    if not f:
        return None
    t = _text(d / f)
    sect = t.split("\ntasks:", 1)[-1] if "tasks:" in t else ""
    return StackHit("task", 0.4, rel, {"targets": re.findall(r"^  ([A-Za-z][\w:-]*):\s*$", sect, re.M)[:60]})


def _cmake(d: Path, rel: str, ctx) -> StackHit | None:
    f = d / "CMakeLists.txt"
    if not _isfile(f):
        return None
    t = _text(f)
    low = re.sub(r"#.*", "", t)
    find = sorted({m.lower() for m in re.findall(r"find_package\s*\(\s*([\w+.-]+)", low, re.I) if m.lower() not in ("threads", "python", "python3", "git")})
    pkgcfg = sorted({m.lower() for m in re.findall(r"pkg_(?:check|search)_modules\s*\(\s*\w+\s+(?:REQUIRED\s+)?(?:IMPORTED_TARGET\s+)?([\w+.-]+)", low, re.I)})
    opts = re.findall(r"^\s*option\s*\(\s*(\w+)", low, re.M | re.I)
    exes = re.findall(r"add_executable\s*\(\s*([\w.-]+)", low, re.I)
    exes = [e for e in exes if "${" not in e]
    ver = re.search(r"cmake_minimum_required\s*\(\s*VERSION\s+([\d.]+)", low, re.I)
    return StackHit("cmake", 0.85, rel, {"project": (re.search(r"project\s*\(\s*([\w.-]+)", low, re.I) or [None, ""])[1], "find_packages": find,
                                         "pkg_modules": pkgcfg, "options": opts[:80], "executables": exes[:20], "min_version": ver.group(1) if ver else "",
                                         "cuda_options": [o for o in opts if re.search(r"CUDA", o, re.I) and not re.search(r"ARCH|HOST|GRAPH|FA_ALL|FORCE", o, re.I)],
                                         "presets": _isfile((d / "CMakePresets.json"))})


def _meson(d: Path, rel: str, ctx) -> StackHit | None:
    f = d / "meson.build"
    if not _isfile(f):
        return None
    t = _text(f)
    return StackHit("meson", 0.85, rel, {"project": (re.search(r"project\s*\(\s*'([^']+)'", t) or [None, ""])[1],
                                         "executables": re.findall(r"executable\s*\(\s*'([^']+)'", t)[:10],
                                         "deps": sorted(set(re.findall(r"dependency\s*\(\s*'([^']+)'", t)))[:30]})


def _autotools(d: Path, rel: str, ctx) -> StackHit | None:
    files = _ls(d)
    if "configure" not in files and "configure.ac" not in files and "configure.in" not in files:
        return None
    return StackHit("autotools", 0.8, rel, {"configure": "configure" in files, "autogen": "autogen.sh" in files or "bootstrap" in files,
                                            "pkg_modules": sorted(set(re.findall(r"PKG_CHECK_MODULES\s*\(\s*\[?\w+\]?\s*,\s*\[?([\w+.-]+)", _text(d / "configure.ac"))))})


# ---------------------------------------------------------------- dotnet / java / flatpak / misc
def _dotnet(d: Path, rel: str, ctx) -> StackHit | None:
    projs: list[Path] = []
    sln = [n for n in _ls(d) if n.endswith((".sln", ".slnx"))]
    kids = [d / s for s in sorted(_ls(d)) if (d / s).is_dir() and s not in SKIP_DIRS and not s.startswith(".")][:25]
    kids += [d / "src" / s for s in sorted(_ls(d / "src")) if (d / "src" / s).is_dir()][:25]
    for base in [d] + kids:
        projs += [base / n for n in sorted(_ls(base)) if n.endswith((".csproj", ".fsproj", ".vbproj"))]
    if not projs and not sln:
        return None
    gj = _json(d / "global.json")
    sdk = str((gj.get("sdk") or {}).get("version") or "")
    best, info = None, []
    repo = ctx["name"].lower()
    for p in projs[:40]:
        t = _text(p, 60_000)
        tfm = re.search(r"<TargetFrameworks?>\s*([^<]+)<", t)
        tfms = [x.strip() for x in tfm.group(1).split(";")] if tfm else []
        major = 0
        for x in tfms:
            m = re.match(r"net(?:coreapp)?(\d+)(?:\.(\d+))?", x)
            if m:
                major = max(major, int(m.group(1)) if int(m.group(1)) >= 5 or "coreapp" not in x else 0)
        exe = bool(re.search(r"<OutputType>\s*(Exe|WinExe)\s*<", t)) or 'Sdk="Microsoft.NET.Sdk.Web"' in t or "Microsoft.NET.Sdk.Worker" in t
        windows = bool(re.search(r"<UseWPF>\s*true|<UseWindowsForms>\s*true", t, re.I)) or any("-windows" in x for x in tfms)
        web = 'Sdk="Microsoft.NET.Sdk.Web"' in t
        rec = {"path": str(p.relative_to(d)), "tfm": tfms, "major": major, "exe": exe, "windows": windows, "web": web}
        info.append(rec)
        if exe and (best is None or p.stem.lower() == repo or (not best["web"] and web)):
            best = rec
    sdk_major = int(re.match(r"\d+", sdk).group()) if re.match(r"\d+", sdk) else max([i["major"] for i in info] + [0])
    port = 0
    if best and best["web"]:
        ls = _text(d / Path(best["path"]).parent / "Properties" / "launchSettings.json", 20_000)
        m = re.search(r"https?://[^\"]*?:(\d{2,5})", ls)
        port = int(m.group(1)) if m else 5000
    return StackHit("dotnet", 0.9, rel, {"solution": sln[0] if sln else "", "projects": info, "launch": best["path"] if best else "",
                                         "sdk_major": sdk_major or 8, "windows_only": bool(info) and all(i["windows"] for i in info if i["exe"]) and any(i["exe"] for i in info),
                                         "port": port, "web": bool(best and best["web"])})


def _java(d: Path, rel: str, ctx) -> StackHit | None:
    files = _ls(d)
    maven, gradle = "pom.xml" in files, bool({"build.gradle", "build.gradle.kts"} & files)
    if not (maven or gradle):
        return None
    t = _text(d / "pom.xml") + _text(d / "build.gradle") + _text(d / "build.gradle.kts")
    ver = 0
    for rx in (r"<maven\.compiler\.release>\s*(\d+)", r"<release>\s*(\d+)\s*<", r"<java\.version>\s*(?:1\.)?(\d+)", r"<maven\.compiler\.(?:source|target)>\s*(?:1\.)?(\d+)",
               r"JavaLanguageVersion\.of\(\s*(\d+)", r"sourceCompatibility\s*=\s*['\"]?(?:JavaVersion\.VERSION_)?(?:1[._])?(\d+)", r"jvmTarget\s*=\s*['\"](\d+)"):
        m = re.search(rx, t)
        if m:
            ver = int(m.group(1))
            break
    if not ver:
        m = re.search(r"^java=(\d+)", _text(d / ".sdkmanrc"), re.M) or re.match(r"\s*(?:1\.)?(\d+)", _text(d / ".java-version"))
        ver = int(m.group(1)) if m else 0
    boot = "spring-boot" in t
    app_plugin = bool(re.search(r"application\b|id\s*\(?['\"]application['\"]", t)) and gradle
    return StackHit("java", 0.9, rel, {"build": "maven" if maven else "gradle", "version": ver, "wrapper": ("mvnw" in files if maven else "gradlew" in files),
                                       "spring_boot": boot, "application_plugin": app_plugin, "kotlin": "kotlin" in t.lower(),
                                       "port": 8080 if boot else 0})


def _flatpak(d: Path, rel: str, ctx) -> StackHit | None:
    dirs = [d] + [d / s for s in ("flatpak", "build-aux/flatpak", "packaging/flatpak", "dist/flatpak", "build-aux") if (d / s).is_dir()]
    for base in dirs:
        for n in sorted(_ls(base)):
            if not n.endswith((".yml", ".yaml", ".json")):
                continue
            t = _text(base / n, 12_000)
            m = re.search(r"^(?:app-id|id):\s*([\w.-]+\.[\w.-]+)", t, re.M) or re.search(r"\"(?:app-id|id)\"\s*:\s*\"([\w.-]+\.[\w.-]+)\"", t)
            if m and re.search(r"modules", t) and re.search(r"runtime", t):
                rv = re.search(r"runtime-version:\s*['\"]?([\w.]+)", t) or re.search(r"\"runtime-version\"\s*:\s*\"([\w.]+)\"", t)
                rt = re.search(r"^runtime:\s*(\S+)", t, re.M) or re.search(r"\"runtime\"\s*:\s*\"([\w.]+)\"", t)
                return StackHit("flatpak", 0.6, rel, {"app_id": m.group(1), "manifest": str((base / n).relative_to(d)), "runtime": rt.group(1) if rt else "",
                                                      "runtime_version": rv.group(1) if rv else ""})
    return None


def _pinokio(d: Path, rel: str, ctx) -> StackHit | None:
    f = _ls(d)
    if "pinokio.js" in f or ("install.js" in f and "start.js" in f) or ("install.json" in f and "start.json" in f):
        return StackHit("pinokio", 0.9, rel, {})
    return None


def _devcontainer(d: Path, rel: str, ctx) -> StackHit | None:
    if _isfile((d / ".devcontainer" / "devcontainer.json")) or _isfile((d / ".devcontainer.json")):
        return StackHit("devcontainer", 0.3, rel, {})
    return None


def _swift(d: Path, rel: str, ctx) -> StackHit | None:
    f = _ls(d)
    if "Package.swift" in f or any(n.endswith((".xcodeproj", ".xcworkspace")) for n in f):
        return StackHit("swift", 0.8, rel, {})
    return None


_STATIC_DIRS = (".", "public", "docs", "dist", "www", "site", "src", "app", "build")


def _static(d: Path, rel: str, ctx) -> StackHit | None:
    """A plain website: index.html and no build manifest. Only used when nothing else was found (see planner)."""
    if rel != ".":
        return None
    for sub in _STATIC_DIRS:
        folder, index = d / sub, d / sub / "index.html"
        if folder.is_symlink() or index.is_symlink():  # a link could publish the home folder on localhost
            continue
        if _isfile(index):
            return StackHit("static", 0.6, ".", {"dir": sub})
    return None


# provider order is also priority: container/author-intent first, then languages, then generic build tools
PROVIDERS = [_pinokio, _compose, _dockerfile, _python, _node, _rust, _go, _dotnet, _java, _cmake, _meson, _autotools, _flatpak,
             _make, _just, _task, _devcontainer, _swift, _static]
_CONTAINER_DIRS = ("docker", "deploy", "deployment", ".docker", "container", "self-host", "selfhost", "server")
_ROOT_ONLY = {"_compose", "_dockerfile", "_pinokio", "_devcontainer", "_flatpak", "_make", "_just", "_task", "_swift", "_static"}


def detect(root, name: str = "", providers=None) -> Detection:
    root = Path(root)
    ctx = {"name": name or root.name}
    found: list[StackHit] = []
    children = [c for c in sorted(_ls(root)) if (root / c).is_dir() and not (root / c).is_symlink() and c not in SKIP_DIRS
                and not c.startswith(".")][:40]
    for fn in providers or PROVIDERS:
        hit = fn(root, ".", ctx)
        if hit:
            found.append(hit)
            continue
        if fn.__name__ in ("_compose", "_dockerfile"):
            # the ready-to-run container often lives one folder down (live 2026-12-21: onepacedownloader keeps
            # docker/docker-compose.yml next to a Windows-only desktop app, and the setup gave up)
            for c in _CONTAINER_DIRS:
                if (root / c).is_dir() and not (root / c).is_symlink():
                    sub = fn(root / c, c, ctx)
                    if sub:
                        sub.confidence = round(sub.confidence * 0.95, 2)
                        found.append(sub)
                        break
            continue
        if fn.__name__ in _ROOT_ONLY:
            continue
        for c in children:  # monorepo: the same manifest one folder down
            sub = fn(root / c, c, ctx)
            if sub:
                sub.confidence = round(sub.confidence * 0.8, 2)
                found.append(sub)
    # src-tauri is a Rust crate that lives in a skipped-name-free folder; make sure it is seen
    if _isfile((root / "src-tauri" / "Cargo.toml")) and not any(s.id == "rust" and s.root == "src-tauri" for s in found):
        sub = _rust(root / "src-tauri", "src-tauri", ctx)
        if sub:
            sub.facts["tauri"] = True
            found.append(sub)
    for s in found:
        if s.id == "rust" and s.root == "src-tauri":
            s.facts["tauri"] = True
    det = Detection(root=str(root), name=ctx["name"], stacks=found, env_keys=env_keys(root))
    if not found:
        det.notes.append("no known build manifest found")
    return det
