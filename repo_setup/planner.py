"""Turn a Detection into a Plan: ordered steps, runtimes pinned the user-local way, system packages as elevated steps,
a launch spec with a check, an uninstall list and honest warnings.

`plan(ref, root, trust, settings)` has the shape of `Services.plan`. Nothing here executes anything; it only reads the
tree and the host description. Order of a plan: system packages (elevated) -> user-local runtimes -> dependencies ->
build. Paths in steps are relative to the clone, because the clone is moved after approval."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import socket
from dataclasses import dataclass, field
from pathlib import Path

from . import safety, sysdeps
from .detect import Detection, StackHit, detect
from .host import Host, probe
from .model import Check, EnvKey, LaunchSpec, Plan, RepoRef, Stage, Step, Tier, TrustReport
from .versions import host_ok, lts_java, pick_node, pick_python, vtuple

LANG_STACKS = ("python", "node", "rust", "go", "dotnet", "java", "cmake", "meson", "autotools")
FALLBACK_STACKS = ("make", "just", "task", "static")
SERVER_PRIORITY = ("python", "go", "rust", "dotnet", "java", "node", "cmake", "meson", "make")
CUDA_TAGS = [((13, 0), "cu130"), ((12, 8), "cu128"), ((12, 6), "cu126"), ((12, 4), "cu124"), ((12, 1), "cu121"), ((11, 8), "cu118")]
BENIGN_CMAKE = {"threads", "python", "python3", "git", "pkgconfig", "doxygen", "ccache", "catch2", "gtest", "googletest", "benchmark",
                "sanitizers", "openmp", "ctest", "perl", "bash", "codecov"}
NODE_GYP_NEEDS = {"node-sass", "canvas", "bcrypt", "serialport", "node-gyp", "sqlite3", "better-sqlite3"}


# ---------------------------------------------------------------- command helpers
@dataclass
class Cmd:
    argv: list = field(default_factory=list)
    shell: str | None = None


_ps_quote = safety.ps_quote


def quote_cmd(argv: list[str], host: Host) -> str:
    return "& " + " ".join(_ps_quote(a) for a in argv) if host.win else shlex.join(argv)


def cmd_argv(cmd: "Cmd", host: Host) -> list[str]:
    """A Cmd as a plain argv (launch specs have no shell field)."""
    if cmd.argv:
        return list(cmd.argv)
    return ["powershell", "-NoProfile", "-Command", cmd.shell or ""] if host.win else ["sh", "-c", cmd.shell or ""]


def prefix_path_cmd(argv: list[str], rel_dir: str, host: Host) -> Cmd:
    """Run argv with <cwd>/rel_dir first on PATH (a project-local runtime)."""
    if host.win:
        return Cmd(shell=f"$env:PATH = \"$PWD\\{rel_dir.replace('/', chr(92))};$env:PATH\"; {quote_cmd(argv, host)}")
    return Cmd(shell=f'PATH="$PWD/{rel_dir}:$PATH" {shlex.join(argv)}')


def join_rel(root: str, *parts: str) -> str:
    return "/".join(p for p in ([] if root in ("", ".") else [root]) + list(parts))


def venv_python(host: Host, root: str) -> str:
    return join_rel(root, ".venv", "Scripts/python.exe") if host.win else join_rel(root, ".venv", "bin/python")


def venv_exe(host: Host, root: str, name: str) -> str:
    return join_rel(root, ".venv", f"Scripts/{name}.exe") if host.win else join_rel(root, ".venv", f"bin/{name}")


def run_rel(host: Host, rel_path: str, args: list[str] | None = None) -> list[str]:
    """argv for a project-relative executable; Windows goes through cmd so the path resolves against the step's cwd."""
    path = rel_path.replace("/", "\\") if host.win else rel_path
    return (["cmd", "/c", path] if host.win else [path]) + list(args or [])


def _rel_to(root: str, path: str) -> str:
    """A path relative to the clone -> relative to the hit's own folder (steps run with cwd = that folder)."""
    return os.path.relpath(path, root) if root not in ("", ".") else path


# ---------------------------------------------------------------- builder state
@dataclass
class B:
    host: Host
    ref: RepoRef
    settings: object
    sys: list = field(default_factory=list)       # logical system deps, in order
    runtime: list = field(default_factory=list)   # user-local runtime steps
    deps: list = field(default_factory=list)
    build: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    runtimes: list = field(default_factory=list)  # human strings
    env: list = field(default_factory=list)
    uninstall: list = field(default_factory=list)
    alt: list = field(default_factory=list)
    stack: list = field(default_factory=list)
    launches: list = field(default_factory=list)  # (priority, LaunchSpec)
    dl_mb: int = 0
    disk_mb: int = 0
    unknown_size: bool = False
    tier: Tier = Tier.LOCAL
    platform_notes: list = field(default_factory=list)
    seen_ids: set = field(default_factory=set)
    root: str = ""        # the clone folder being read (for existence checks only)
    ports_extra: list = field(default_factory=list)

    def need(self, *names: str) -> None:
        for n in names:
            if n not in self.sys:
                self.sys.append(n)

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def step(self, bucket: list, sid: str, title: str, cmd: Cmd, cwd: str = ".", stage: Stage = Stage.INSTALL, **kw) -> Step:
        base, n = sid, 2
        while sid in self.seen_ids:
            sid, n = f"{base}-{n}", n + 1
        self.seen_ids.add(sid)
        st = Step(id=sid, stage=stage, title=title, argv=list(cmd.argv), shell=cmd.shell, cwd=cwd or ".", **kw)
        bucket.append(st)
        return st

    def add_runtime(self, text: str) -> None:
        if text not in self.runtimes:
            self.runtimes.append(text)


def _suffix(root: str) -> str:
    return "" if root in ("", ".") else "-" + re.sub(r"[^a-z0-9]+", "-", root.lower()).strip("-")


def _port_check(port: int, timeout: int = 120) -> Check:
    return Check("port", {"port": port}, timeout)


# ---------------------------------------------------------------- python
def torch_index(host: Host) -> tuple[str, int, int]:
    """(index url or '', download MB, disk MB) for the PyTorch wheels that match this PC's GPU."""
    base = "https://download.pytorch.org/whl/"
    if host.gpu == "nvidia" and host.os != "darwin":
        have = vtuple(host.cuda) if host.cuda else (12, 6)
        tag = next((t for ver, t in CUDA_TAGS if have >= ver), "cu118")
        return base + tag, 2800, 7500
    if host.gpu == "amd" and host.os == "linux":
        return base + "rocm6.3", 3600, 10000
    if host.os == "linux":
        return base + "cpu", 250, 900
    return "", 250, 900


def _py_uv(b: B, root: str) -> list[str]:
    """argv prefix that runs uv from this folder: system uv, a package, or a project-local copy."""
    host = b.host
    if host.has("uv"):
        return ["uv"]
    e = sysdeps.DEPS["uv"]
    avail = (e.get("win") if host.win else e.get(host.family))
    if avail:
        b.need("uv")
        return ["uv"]
    if host.win or not host.pkg:
        b.warn("uv is not available for this PC; install it from https://docs.astral.sh/uv/ and try again.")
        return ["uv"]
    b.need("python", "python-venv")
    b.step(b.runtime, "uv-local" + _suffix(root), "Install uv inside the project (python venv)", Cmd(shell="python3 -m venv .nimbus/uv && .nimbus/uv/bin/pip install uv"),
           root, network=True, writes=[join_rel(root, ".nimbus/uv")], timeout_s=600)
    return [".nimbus/uv/bin/uv"]


def python_route(hit: StackHit, b: B) -> None:
    f, root, host = hit.facts, hit.root, b.host
    sfx = _suffix(root)
    mgr = f["manager"]
    if mgr == "conda":
        tool = next((t for t in ("micromamba", "mamba", "conda") if host.has(t)), "")
        if not tool:
            b.warn("This project uses a conda environment.yml and no conda/mamba is installed. Install Miniforge, then ask again.")
            return
        b.step(b.deps, "py-conda" + sfx, "Create the conda environment inside the project",
               Cmd([tool, "env", "create", "-y", "-p", ".venv", "-f", "environment.yml" if (Path(b.root) / root / "environment.yml").exists() else "environment.yaml"]),
               root, timeout_s=3600, writes=[join_rel(root, ".venv")])
        b.dl_mb, b.disk_mb = b.dl_mb + 800, b.disk_mb + 3000
        b.uninstall.append(join_rel(root, ".venv"))
        _python_launch(hit, b, conda=True)
        return
    uv = _py_uv(b, root)
    # version: honour the requirement, prefer what is already installed, cap ML stacks at a version their wheels support
    pin = None
    try:
        pin = pick_python(f.get("spec", ""))
    except ValueError:
        b.warn(f"This project needs Python {f.get('spec')}, which Nimbus cannot provide. It will try the default Python.")
    hv = host.version("python3") or host.version("python")
    hv_minor = ".".join(hv.split(".")[:2]) if hv else ""
    heavy = bool(f.get("gpu_deps"))
    if f.get("spec") and hv and host_ok(f["spec"], hv, 2) and not (heavy and vtuple(hv_minor) > (3, 12)):
        pin = hv_minor
    elif not f.get("spec") and heavy and hv and vtuple(hv_minor) > (3, 12):
        pin = "3.12"
    if pin:
        b.add_runtime(f"python {pin} (uv, kept inside this app)")
        if pin != hv_minor:
            b.step(b.runtime, "py-runtime" + sfx, f"Get Python {pin} (uv, user-local)", Cmd(uv + ["python", "install", pin]), root,
                   timeout_s=900, writes=["~/.local/share/uv (app home)"])
            b.dl_mb, b.disk_mb = b.dl_mb + 40, b.disk_mb + 120
    pyargs = ["--python", pin] if pin else []
    venv_check = Check("file", {"path": venv_python(host, root)}, 30)
    if f["native_deps"] and not host.win:
        for n in f["native_deps"]:
            b.need(*sysdeps.PY_NEEDS.get(n, []))
    if mgr == "uv":
        lock = ["--frozen"] if (Path(b.root) / root / "uv.lock").exists() else []
        b.step(b.deps, "py-sync" + sfx, "Install Python dependencies (uv sync)", Cmd(uv + ["sync"] + lock + pyargs), root, timeout_s=1800,
               writes=[join_rel(root, ".venv")], verify=venv_check)
    elif mgr in ("poetry", "pdm", "pipenv"):
        runner = uv + ["tool", "run"] + pyargs + [mgr]
        env = {"poetry": {"POETRY_VIRTUALENVS_IN_PROJECT": "1"}, "pipenv": {"PIPENV_VENV_IN_PROJECT": "1"}, "pdm": {}}[mgr]
        sub = {"poetry": ["install"], "pdm": ["install"], "pipenv": ["sync" if f["has_lock"] else "install"]}[mgr]
        b.step(b.deps, "py-install" + sfx, f"Install Python dependencies ({mgr})", Cmd(runner + sub), root, timeout_s=1800, env=env,
               writes=[join_rel(root, ".venv")], verify=venv_check)
    elif mgr == "pip":
        req = f["requirements"][0]
        extra: list[str] = []
        dl, disk = 150, 500
        if f["torch"] and not f["pinned_cuda"]:
            url, dl, disk = torch_index(host)
            if url:
                extra = ["--extra-index-url", url]
                b.add_runtime(f"PyTorch wheels for {url.rsplit('/', 1)[-1]}")
        elif f["gpu_deps"]:
            dl, disk = 800, 2500
        b.step(b.deps, "py-venv" + sfx, "Create the project's Python environment", Cmd(uv + ["venv"] + pyargs + [".venv"]), root, timeout_s=300,
               writes=[join_rel(root, ".venv")], verify=venv_check)
        b.step(b.deps, "py-deps" + sfx, f"Install Python dependencies ({req})", Cmd(uv + ["pip", "install", "-r", req] + extra), root,
               timeout_s=3600, writes=[join_rel(root, ".venv")])
        b.dl_mb, b.disk_mb = b.dl_mb + dl, b.disk_mb + disk
        if f["installable"] and f["scripts"]:
            b.step(b.deps, "py-editable" + sfx, "Install the project's commands", Cmd(uv + ["pip", "install", "--no-deps", "-e", "."]), root, timeout_s=600)
    else:  # pip-project / pip-setup
        b.step(b.deps, "py-venv" + sfx, "Create the project's Python environment", Cmd(uv + ["venv"] + pyargs + [".venv"]), root, timeout_s=300,
               writes=[join_rel(root, ".venv")], verify=venv_check)
        b.step(b.deps, "py-install" + sfx, "Install the project and its dependencies", Cmd(uv + ["pip", "install", "-e", "."]), root, timeout_s=3600)
        b.dl_mb, b.disk_mb = b.dl_mb + 150, b.disk_mb + 500
    if mgr in ("uv", "poetry", "pdm", "pipenv"):
        dl, disk = (2800, 7500) if f["torch"] else (150, 500)
        b.dl_mb, b.disk_mb = b.dl_mb + dl, b.disk_mb + disk
    if f["gpu_deps"] and set(f["gpu_deps"]) - {"torch", "torchvision", "torchaudio"}:
        b.warn("This app uses a machine-learning framework. Models are not downloaded by Nimbus; if the app fetches them on first run, Nimbus asks first.")
    b.uninstall.append(join_rel(root, ".venv"))
    _python_launch(hit, b)


def _python_launch(hit: StackHit, b: B, conda: bool = False) -> None:
    f, host, root = hit.facts, b.host, hit.root
    e = f.get("entry")
    if not e:
        b.warn("Could not find how this Python project starts. It is installed, but there is no run command yet.")
        return
    py = venv_python(host, root)
    cwdpy = _rel_to(root, py)
    v, port = e["value"], e["port"]
    t = e["type"]
    if t == "script":
        argv = run_rel(host, _rel_to(root, venv_exe(host, root, v)))
        chk = Check("cmd", {"argv": argv + ["--help"]}, 30)
    elif t == "module":
        argv, chk = run_rel(host, cwdpy, ["-m", v]), Check("cmd", {"argv": run_rel(host, cwdpy, ["-m", v, "--help"])}, 30)
    elif t == "streamlit":
        argv, chk = run_rel(host, cwdpy, ["-m", "streamlit", "run", v, "--server.headless", "true", "--server.address", "127.0.0.1"]), _port_check(port)
    elif t == "uvicorn":
        argv, chk = run_rel(host, cwdpy, ["-m", "uvicorn", v, "--host", "127.0.0.1", "--port", str(port)]), _port_check(port)
    elif t == "flask":
        argv, chk = run_rel(host, cwdpy, ["-m", "flask", "--app", v[:-3], "run", "--host", "127.0.0.1", "--port", str(port)]), _port_check(port)
    elif t == "django":
        argv, chk = run_rel(host, cwdpy, [v, "runserver", f"127.0.0.1:{port}"]), _port_check(port)
    else:
        argv = run_rel(host, cwdpy, [v])
        chk = _port_check(port) if e["kind"] == "server" and port else None
    b.launches.append((SERVER_PRIORITY.index("python"), LaunchSpec(argv=argv, cwd=root, kind=e["kind"], port=port if e["kind"] == "server" else 0,
                                                                 url=f"http://127.0.0.1:{port}/" if e["kind"] == "server" and port else "", check=chk)))


# ---------------------------------------------------------------- node
@dataclass
class NodeEnv:
    want: str = ""        # major to use, or ""
    how: str = ""         # "" (host node is fine) | fnm | mise | local
    ready: bool = True


def _node_env(hit: StackHit, b: B) -> NodeEnv:
    f, host, root = hit.facts, b.host, hit.root
    sfx = _suffix(root)
    spec = f.get("spec", "")
    try:
        want = pick_node(spec) or ""
    except ValueError:
        b.warn(f"This project needs Node {spec}, which Nimbus cannot provide. It will use the Node already installed.")
        want = ""
    hv = host.version("node")
    if want == "lts":
        want = "22"
        if host.has("node"):
            return NodeEnv()
    if not host.has("node"):
        if want and host.has("fnm"):
            pass
        elif want and host.has("mise"):
            pass
        else:
            b.need("nodejs")
            b.add_runtime("node (system package)")
            if want and not host.win and host.family in ("arch", "debian", "rhel", "suse", "alpine"):
                b.warn(f"This project asks for Node {want}; the system package may be a different version.")
            return NodeEnv()
    if not want or (hv and host_ok(spec, hv)):
        return NodeEnv()
    if host.has("fnm"):
        b.step(b.runtime, "node-runtime" + sfx, f"Get Node {want} (fnm, user-local)", Cmd(["fnm", "install", want]), root, timeout_s=900)
        b.add_runtime(f"node {want} (fnm, kept inside this app)")
        return NodeEnv(want, "fnm")
    if host.has("mise"):
        b.step(b.runtime, "node-runtime" + sfx, f"Get Node {want} (mise, user-local)", Cmd(["mise", "install", f"node@{want}"]), root, timeout_s=900)
        b.add_runtime(f"node {want} (mise, kept inside this app)")
        return NodeEnv(want, "mise")
    b.need("nodejs")  # npm itself is needed to fetch the local copy
    b.step(b.runtime, "node-runtime" + sfx, f"Get Node {want} inside the project (npm)",
           _npm_node_cmd(want, b.host), root, timeout_s=900,
           writes=[join_rel(root, ".nimbus/node")])
    b.add_runtime(f"node {want} (npm, kept inside the project folder)")
    b.uninstall.append(join_rel(root, ".nimbus"))
    return NodeEnv(want, "local")


_NODE_PKG = '{"name":"nimbus-node","private":true,"allowScripts":{"node":true}}'


def _npm_node_cmd(want: str, host: Host) -> Cmd:
    """npm 11+ blocks the `node` package's own install script unless the folder's package.json allows it,
    and without that script no node binary is linked. So write that file first."""
    npm = f"npm install --prefix .nimbus/node node@{want} --no-audit --no-fund"
    if host.win:
        return Cmd(shell=f"New-Item -ItemType Directory -Force .nimbus/node | Out-Null; Set-Content -Path .nimbus/node/package.json -Value '{_NODE_PKG}'; {npm}")
    return Cmd(shell=f"mkdir -p .nimbus/node && printf '%s' '{_NODE_PKG}' > .nimbus/node/package.json && {npm}")


def _wrap_node(argv: list[str], env: NodeEnv, b: B) -> Cmd:
    if env.how == "fnm":
        return Cmd(["fnm", "exec", f"--using={env.want}"] + argv)
    if env.how == "mise":
        return Cmd(["mise", "exec", f"node@{env.want}", "--"] + argv)
    if env.how == "local":
        return prefix_path_cmd(argv, ".nimbus/node/node_modules/.bin", b.host)
    return Cmd(list(argv))


def _pm_prefix(f: dict, host: Host) -> list[str]:
    pm = f["manager"]
    if pm == "npm":
        return ["npm"]
    if host.has(pm):
        return [pm]
    if pm in ("pnpm", "yarn") and host.has("corepack"):
        return ["corepack", pm]
    ver = f.get("manager_version") or ""
    return ["npx", "--yes", f"{pm}@{ver}" if ver else pm]


_LIFECYCLE = ("preinstall", "install", "postinstall", "prepare")


def risky_lifecycle(scripts: dict) -> list[tuple[str, str]]:
    """The package.json install hooks that download code, decode it or call out, as (name, body)."""
    from .trust import _BENIGN_LIFECYCLE, _RISKY_BODY
    return [(k, str(scripts[k])) for k in _LIFECYCLE
            if scripts.get(k) and not _BENIGN_LIFECYCLE.match(str(scripts[k])) and _RISKY_BODY.search(str(scripts[k]))]


def node_route(hit: StackHit, b: B, tauri: StackHit | None = None) -> None:
    f, root, host = hit.facts, hit.root, b.host
    sfx = _suffix(root)
    env = _node_env(hit, b)
    pm = f["manager"]
    pre = _pm_prefix(f, host)
    if pre[0] in ("corepack", "npx") and not host.has("node"):
        b.need("nodejs")
    install = {"npm": ["ci"] if f["lock"] else ["install"],
               "pnpm": ["install", "--frozen-lockfile"] if f["lock"] else ["install"],
               "yarn": (["install", "--immutable"] if f["berry"] else ["install", "--frozen-lockfile"]) if f["lock"] else ["install"],
               "bun": ["install", "--frozen-lockfile"] if f["lock"] else ["install"]}[pm]
    if pm == "npm":
        install += ["--no-audit", "--no-fund"]
    risky = risky_lifecycle(f.get("scripts") or {})
    if risky:  # the repo's own install hook looks like it fetches or hides code: do not run it without the user choosing to
        install += ["--mode=skip-build"] if f["berry"] else ["--ignore-scripts"]
        b.warn(f"package.json runs `{risky[0][0]}: {risky[0][1][:120]}` during install, which downloads or hides code. "
               "I install without running install scripts; if the app then fails to start, it may have needed them.")
    gyp = set(f["native_deps"]) & NODE_GYP_NEEDS
    if gyp and not host.win:
        b.need("toolchain", "python", "make")
    elif gyp:
        b.need("toolchain", "python")
    if f["electron"] and host.os == "linux":
        b.need("electron-libs")
        b.warn("Electron apps need the Chromium sandbox. If it fails to start, Nimbus will not turn the sandbox off; it will ask you what to do.")
    b.step(b.deps, "node-install" + sfx, f"Install dependencies ({pm})", _wrap_node(pre + install, env, b), root, timeout_s=1800,
           writes=[join_rel(root, "node_modules")], verify=Check("file", {"path": join_rel(root, "node_modules")}, 30) if pm != "yarn" or not f["berry"] else None)
    b.dl_mb, b.disk_mb = b.dl_mb + (350 if f["electron"] else 150), b.disk_mb + (700 if f["electron"] else 400)
    b.uninstall.append(join_rel(root, "node_modules"))
    e = f.get("entry")
    if tauri is not None:
        return _tauri_route(hit, tauri, b, env, pre)
    if not e:
        b.warn("Could not find how this Node project starts. It is installed, but there is no run command yet.")
        return
    if e.get("build"):
        b.step(b.build, "node-build" + sfx, "Build the app", _wrap_node(pre + ["run", "build"], env, b), root, stage=Stage.BUILD, timeout_s=1800)
        b.disk_mb += 300
    if e["type"] == "script":
        argv_cmd = _wrap_node(pre + ["run", e["value"]], env, b)
    elif e["type"] in ("bin", "main"):
        argv_cmd = _wrap_node(["node", e["value"]], env, b)
    else:
        return
    lenv = {"BROWSER": "none"} if e["port"] else {}
    port = e["port"] if e["kind"] == "server" else 0
    chk = _port_check(port) if port else (Check("cmd", {"argv": cmd_argv(argv_cmd, host) + ["--help"]}, 30) if e["type"] == "bin" and argv_cmd.argv else None)
    b.launches.append((SERVER_PRIORITY.index("node") if e["kind"] != "gui" else -1,
                       LaunchSpec(argv=cmd_argv(argv_cmd, host), cwd=root, env=lenv, kind=e["kind"], port=port, url=f"http://127.0.0.1:{port}/" if port else "", check=chk)))


def _tauri_route(node: StackHit, rust: StackHit, b: B, env: NodeEnv, pre: list[str]) -> None:
    host = b.host
    nf, rf, root = node.facts, rust.facts, node.root
    _rust_system(b, rf)
    b.need("rustup")
    _rustup_step(b, rust, "stable")
    if host.os == "linux":
        b.need("tauri-libs")
    elif host.win:
        b.need("tauri-libs")
    if nf["tauri_major"] == 1:
        b.warn("This is a Tauri v1 app. It needs the older webkit2gtk-4.0 library, which current distros may not provide.")
    script = "tauri" in nf["scripts"]
    nobundle = ["--no-bundle"] if nf["tauri_major"] != 1 else []
    args = (pre + ["run", "tauri", "build", "--"] + nobundle) if script else (["npx", "--yes", "tauri", "build"] + nobundle)
    b.step(b.build, "tauri-build", "Build the Tauri app (no installer)", _wrap_node(args, env, b), root, stage=Stage.BUILD, timeout_s=3600,
           writes=[join_rel(rust.root, "target")], network=True)
    b.dl_mb, b.disk_mb = b.dl_mb + 500, b.disk_mb + 4000
    b.uninstall.append(join_rel(rust.root, "target"))
    bin_name = rf.get("bin") or rf.get("name")
    if bin_name:
        exe = f"target/release/{bin_name}" + (".exe" if host.win else "")
        b.launches.append((-1, LaunchSpec(argv=run_rel(host, _rel_to(rust.root, join_rel(rust.root, exe))), cwd=rust.root, kind="gui",
                                          check=None)))
        b.build[-1].verify = Check("file", {"path": join_rel(rust.root, exe)}, 30)


# ---------------------------------------------------------------- rust / go
def _rust_system(b: B, f: dict) -> None:
    b.need("toolchain")
    if not b.host.win:
        b.need("pkgconf")
        if f.get("openssl"):
            b.need("openssl-dev")


def _rustup_step(b: B, hit: StackHit, default_channel: str) -> None:
    host = b.host
    chan = hit.facts.get("channel") or default_channel
    if host.has("cargo") and not host.has("rustup") and not hit.facts.get("channel"):
        b.add_runtime("rust (system cargo)")
        return
    b.need("rustup")
    b.add_runtime(f"rust {chan} (rustup, kept inside this app)")
    b.step(b.runtime, "rust-toolchain" + _suffix(hit.root), f"Get the Rust {chan} toolchain (rustup, user-local)",
           Cmd(["rustup", "default", chan]), ".", timeout_s=1800, writes=["~/.rustup (app home)"])
    b.dl_mb, b.disk_mb = b.dl_mb + 250, b.disk_mb + 900


def rust_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    _rust_system(b, f)
    _rustup_step(b, hit, "stable")
    b.step(b.build, "rust-build" + _suffix(root), "Build in release mode (cargo)", Cmd(["cargo", "build", "--release"], ), root, stage=Stage.BUILD,
           timeout_s=3600, env={"CARGO_TERM_COLOR": "never"}, writes=[join_rel(root, "target")])
    b.dl_mb, b.disk_mb = b.dl_mb + 300, b.disk_mb + 2500
    b.uninstall.append(join_rel(root, "target"))
    if f["library_only"] or not f["bin"]:
        b.warn("This Rust project builds a library, not a program, so there is nothing to run yet.")
        return
    exe = f"target/release/{f['bin']}" + (".exe" if host.win else "")
    b.build[-1].verify = Check("file", {"path": join_rel(root, exe)}, 30)
    rel = _rel_to(root, join_rel(root, exe))
    chk = Check("cmd", {"argv": run_rel(host, rel, ["--help"])}, 30) if f["cli"] else None
    b.launches.append((SERVER_PRIORITY.index("rust"), LaunchSpec(argv=run_rel(host, rel), cwd=root, kind="cli" if f["cli"] else "gui", check=chk)))


def go_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    b.need("go")
    if f["cgo"]:
        b.need("toolchain")
    want = f["toolchain"] or f["version"]
    hv = host.version("go")
    if want and hv and vtuple(want)[:2] > vtuple(hv)[:2] and vtuple(hv)[:2] < (1, 21):
        b.warn(f"This project needs Go {want} and this PC has Go {hv}, which cannot fetch newer toolchains by itself.")
    b.add_runtime(f"go {want or 'system'} (modules and cache kept inside this app)")
    if not f["main"] and not f["mains"]:
        b.warn("This Go module has no main package, so there is nothing to run. Nimbus will only build it.")
        b.step(b.build, "go-build" + _suffix(root), "Build all packages", Cmd(["go", "build", "./..."]), root, stage=Stage.BUILD, timeout_s=1800)
        return
    out = f".nimbus/bin/{f['binary']}" + (".exe" if host.win else "")
    b.step(b.build, "go-build" + _suffix(root), "Build the program (go build)", Cmd(["go", "build", "-o", out, "./" + f["main"] if f["main"] != "." else "."]), root,
           stage=Stage.BUILD, timeout_s=1800, writes=[join_rel(root, ".nimbus")], verify=Check("file", {"path": join_rel(root, out)}, 30))
    b.dl_mb, b.disk_mb = b.dl_mb + 250, b.disk_mb + 800
    b.uninstall.append(join_rel(root, ".nimbus"))
    chk = Check("cmd", {"argv": run_rel(host, _rel_to(root, join_rel(root, out)), ["--help"])}, 30) if f["cli"] else None
    b.launches.append((SERVER_PRIORITY.index("go"), LaunchSpec(argv=run_rel(host, out), cwd=root, kind="cli", check=chk)))


# ---------------------------------------------------------------- dotnet / java
def dotnet_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    if f["windows_only"] and not host.win:
        b.platform_notes.append("This is a Windows-only .NET app (WPF or Windows Forms) and cannot run on Linux.")
        return
    need = f["sdk_major"]
    hv = host.version("dotnet")
    if not (hv and vtuple(hv)[0] >= need):
        b.need(f"dotnet-{need}")
    b.add_runtime(f"dotnet SDK {need}")
    env = {"DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1", "DOTNET_SKIP_FIRST_TIME_EXPERIENCE": "1"}
    target = f["solution"] or f["launch"]
    tgt = [target] if target else []
    b.step(b.deps, "dotnet-restore" + _suffix(root), "Restore packages (dotnet)", Cmd(["dotnet", "restore"] + tgt), root, timeout_s=1800, env=env)
    b.step(b.build, "dotnet-build" + _suffix(root), "Build in release mode (dotnet)", Cmd(["dotnet", "build", "-c", "Release", "--no-restore"] + tgt), root,
           stage=Stage.BUILD, timeout_s=1800, env=env)
    b.dl_mb, b.disk_mb = b.dl_mb + 300, b.disk_mb + 900
    b.uninstall += [join_rel(root, "bin"), join_rel(root, "obj")]
    if f["launch"]:
        port = f["port"]
        b.launches.append((SERVER_PRIORITY.index("dotnet"), LaunchSpec(
            argv=["dotnet", "run", "-c", "Release", "--no-build", "--project", f["launch"]], cwd=root, env=env, kind="server" if f["web"] else "cli",
            port=port if f["web"] else 0, url=f"http://127.0.0.1:{port}/" if f["web"] and port else "",
            check=_port_check(port) if f["web"] and port else None)))
    else:
        b.warn("Built the .NET solution, but found no runnable project.")


def java_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    need = lts_java(f["version"] or 17)
    hv = host.version("java")
    if not (host.has("javac") and hv and vtuple(hv)[0] >= need):
        b.need(f"jdk-{need}")
    b.add_runtime(f"java {need}+ (JDK)")
    if f["build"] == "maven":
        tool = (["cmd", "/c", "mvnw.cmd"] if host.win else ["sh", "mvnw"]) if f["wrapper"] else ["mvn"]
        if not f["wrapper"]:
            b.need("maven")
        args = ["-B", "-DskipTests", "package"]
        launch = tool + ["spring-boot:run"] if f["spring_boot"] else None
    else:
        tool = (["cmd", "/c", "gradlew.bat"] if host.win else ["sh", "gradlew"]) if f["wrapper"] else ["gradle"]
        if not f["wrapper"]:
            b.need("gradle")
        args = ["build", "-x", "test", "--no-daemon"]
        launch = tool + (["bootRun"] if f["spring_boot"] else ["run"] if f["application_plugin"] else [])
        launch = launch if len(launch) > len(tool) else None
    b.step(b.build, "java-build" + _suffix(root), f"Build ({f['build']})", Cmd(tool + args), root, stage=Stage.BUILD, timeout_s=3600)
    b.dl_mb, b.disk_mb = b.dl_mb + 300, b.disk_mb + 1200
    b.uninstall += [join_rel(root, "target"), join_rel(root, "build"), join_rel(root, ".gradle")]
    if launch is None and f["build"] == "maven":
        jar = Cmd(shell='java -jar "$(ls target/*.jar | grep -v original | head -1)"') if not host.win else \
            Cmd(shell="java -jar (Get-ChildItem target\\*.jar | Where-Object Name -notlike '*original*' | Select-Object -First 1).FullName")
        argv = ["sh", "-c", jar.shell] if not host.win else ["powershell", "-NoProfile", "-Command", jar.shell]
        b.launches.append((SERVER_PRIORITY.index("java"), LaunchSpec(argv=argv, cwd=root, kind="cli")))
    elif launch:
        port = f["port"]
        b.launches.append((SERVER_PRIORITY.index("java"), LaunchSpec(argv=launch, cwd=root, kind="server" if port else "cli", port=port,
                                                                    url=f"http://127.0.0.1:{port}/" if port else "", check=_port_check(port, 180) if port else None)))
    else:
        b.warn("Built the Java project, but found no run task.")


# ---------------------------------------------------------------- c / c++ and generic build tools
def _map_libs(names, b: B, table=sysdeps.CMAKE_NEEDS) -> list[str]:
    unmapped = []
    for n in names:
        key = re.sub(r"[-_ ]?(dev|devel)$", "", n.lower())
        logical = table.get(key) or table.get(re.sub(r"[\d.]+$", "", key))
        if logical:
            b.need(logical)
        elif key not in BENIGN_CMAKE:
            unmapped.append(n)
    return unmapped


def cmake_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    b.need("toolchain", "cmake")
    use_ninja = not host.win
    if use_ninja:
        b.need("ninja", "pkgconf")
    unmapped = [] if host.win else _map_libs(f["find_packages"] + [m for m in f["pkg_modules"]], b)
    if unmapped:
        b.warn("This project uses libraries Nimbus could not map to packages: " + ", ".join(sorted(set(unmapped))[:8]) + ". If configure fails, install them and retry.")
    flags = ["-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_RUNTIME_OUTPUT_DIRECTORY=bin"]
    if f["cuda_options"]:
        opt = f["cuda_options"][0]
        if host.gpu == "nvidia" and host.has("nvcc"):
            flags.append(f"-D{opt}=ON")
            b.add_runtime("CUDA build (nvcc found)")
        elif host.gpu == "nvidia":
            b.warn(f"This PC has an NVIDIA GPU but no CUDA toolkit (nvcc), so the build is CPU-only. Install the CUDA toolkit and rebuild to enable {opt}.")
    b.step(b.build, "cmake-configure" + _suffix(root), "Configure (cmake)", Cmd(["cmake", "-S", ".", "-B", "build"] + (["-G", "Ninja"] if use_ninja else []) + flags),
           root, stage=Stage.BUILD, timeout_s=900, writes=[join_rel(root, "build")])
    build_cmd = ["cmake", "--build", "build", "--parallel"] + (["--config", "Release"] if host.win else [])
    b.step(b.build, "cmake-build" + _suffix(root), "Compile (cmake --build)", Cmd(build_cmd), root, stage=Stage.BUILD, timeout_s=3600)
    b.dl_mb, b.disk_mb = b.dl_mb + 100, b.disk_mb + 1500
    b.uninstall.append(join_rel(root, "build"))
    _native_launch(b, root, f["executables"], f["project"], "cmake")


def meson_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    b.need("toolchain", "meson", "ninja")
    if not host.win:
        b.need("pkgconf")
    unmapped = _map_libs(f["deps"], b)
    if unmapped:
        b.warn("This project uses libraries Nimbus could not map to packages: " + ", ".join(sorted(set(unmapped))[:8]) + ".")
    b.step(b.build, "meson-setup" + _suffix(root), "Configure (meson)", Cmd(["meson", "setup", "build", "--buildtype=release"]), root, stage=Stage.BUILD, timeout_s=900)
    b.step(b.build, "meson-build" + _suffix(root), "Compile (meson)", Cmd(["meson", "compile", "-C", "build"]), root, stage=Stage.BUILD, timeout_s=3600)
    b.disk_mb += 1000
    b.uninstall.append(join_rel(root, "build"))
    exes = f["executables"]
    if exes:
        name = next((e for e in exes if e == f["project"]), exes[0])
        out = f"build/{name}" + (".exe" if host.win else "")
        b.build[-1].verify = Check("file", {"path": join_rel(root, out)}, 30)
        b.launches.append((SERVER_PRIORITY.index("cmake"), LaunchSpec(argv=run_rel(host, out), cwd=root, kind="cli")))


def autotools_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    if host.win:
        b.platform_notes.append("This project builds with autotools (configure and make), which needs a Unix shell. Use WSL or the project's Windows build.")
        return
    b.need("toolchain", "make", "pkgconf")
    if not f["configure"]:
        b.need("autotools")
        gen = Cmd(shell="sh autogen.sh" if f["autogen"] else "autoreconf -fi")
        b.step(b.build, "autotools-gen" + _suffix(root), "Generate the configure script", gen, root, stage=Stage.BUILD, timeout_s=900)
    b.step(b.build, "autotools-configure" + _suffix(root), "Configure (installs only into the project folder)", Cmd(shell='./configure --prefix="$PWD/.nimbus/prefix"'), root,
           stage=Stage.BUILD, timeout_s=900)
    b.step(b.build, "autotools-make" + _suffix(root), "Compile and install into the project folder", Cmd(shell='make -j"$(nproc)" && make install'), root,
           stage=Stage.BUILD, timeout_s=3600, writes=[join_rel(root, ".nimbus/prefix")])
    b.disk_mb += 500
    b.uninstall.append(join_rel(root, ".nimbus"))
    exe = join_rel(root, ".nimbus/prefix/bin", re.sub(r"[^\w.+-]", "", b.ref.name.lower()))
    b.launches.append((SERVER_PRIORITY.index("make"), LaunchSpec(argv=run_rel(host, exe), cwd=root, kind="cli", check=Check("file", {"path": exe}, 30))))
    b.warn(f"Built with autotools into .nimbus/prefix. Nimbus guesses the program is {exe}; check .nimbus/prefix/bin if it is not.")


def _native_launch(b: B, root: str, exes: list[str], project: str, kind: str) -> None:
    host = b.host
    if not exes:
        b.warn("Built the project, but found no executable target to run.")
        return
    name = next((e for e in exes if e == project), exes[0])
    out = "build/bin/" + (f"Release/{name}.exe" if host.win else name)
    b.build[-1].verify = Check("file", {"path": join_rel(root, out)}, 30)
    b.launches.append((SERVER_PRIORITY.index("cmake"), LaunchSpec(argv=run_rel(host, out), cwd=root, kind="cli")))


def make_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    tools = {"make": ["make"], "just": ["just"], "task": ["task"]}[hit.id]
    if hit.id == "make":
        b.need("toolchain", "make")
        if host.win:
            b.warn("A plain Makefile on Windows usually needs a Unix toolchain; the build may not work.")
    else:
        b.need(hit.id)
    t = f["targets"]
    prep = next((x for x in ("install-deps", "deps", "setup", "bootstrap", "build", "all", "release") if x in t), "")
    if hit.id == "make" and "install" in t and not prep:
        b.warn("The Makefile has an install target; Nimbus does not run it because it writes to system folders.")
    unsafe_first = bool(t) and t[0] in ("install", "uninstall", "clean", "distclean", "deploy", "release-upload", "publish")
    if prep or (hit.id == "make" and not unsafe_first):
        cmd = tools + ([prep] if prep else [])
        b.step(b.build, f"{hit.id}-build" + _suffix(root), f"Build ({' '.join(cmd)})", Cmd(cmd), root, stage=Stage.BUILD, timeout_s=3600)
    run = next((x for x in ("run", "start", "dev", "serve") if x in t), "")
    if run:
        b.launches.append((len(SERVER_PRIORITY), LaunchSpec(argv=tools + [run], cwd=root, kind="cli")))
    else:
        b.warn(f"Found a {hit.id} file but no run target; it is built, but there is no run command yet.")
    b.warn(f"Nimbus found only a {hit.id} file and guessed the steps. Check the README if it fails.")


def flatpak_route(hit: StackHit, b: B) -> None:
    f, host, root = hit.facts, b.host, hit.root
    if host.os != "linux":
        b.platform_notes.append("This project only ships a Flatpak recipe, which needs Linux.")
        return
    b.need("flatpak", "flatpak-builder")
    b.step(b.runtime, "flatpak-remote", "Add Flathub for your user", Cmd(["flatpak", "remote-add", "--user", "--if-not-exists", "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo"]),
           ".", timeout_s=120)
    if f["runtime"]:
        sdk = f["runtime"].replace("Platform", "Sdk")
        for ref in (f["runtime"], sdk):
            b.step(b.runtime, "flatpak-rt-" + ref.split(".")[-1].lower(), f"Get {ref} (Flatpak, user-level)",
                   Cmd(["flatpak", "install", "--user", "-y", "flathub", f"{ref}//{f['runtime_version']}" if f["runtime_version"] else ref]), ".", timeout_s=1800)
        b.dl_mb, b.disk_mb = b.dl_mb + 800, b.disk_mb + 2500
    b.step(b.build, "flatpak-build", "Build and install the Flatpak for your user",
           Cmd(["flatpak-builder", "--user", "--install", "--force-clean", "--install-deps-from=flathub", ".nimbus/flatpak-build", f["manifest"]]),
           root, stage=Stage.BUILD, timeout_s=3600, writes=[join_rel(root, ".nimbus")])
    b.uninstall += [join_rel(root, ".nimbus"), f"flatpak:{f['app_id']}"]
    b.launches.append((SERVER_PRIORITY.index("cmake") + 1, LaunchSpec(argv=["flatpak", "run", f["app_id"]], cwd=root, kind="gui")))


# ---------------------------------------------------------------- containers
def _docker(b: B) -> None:
    host = b.host
    if host.has("docker"):
        return
    b.need("docker")
    if not host.win and host.pkg:
        b.step(b.runtime, "docker-start", "Start the Docker service", Cmd(["systemctl", "start", "docker"]), ".", tier=Tier.SYSTEM, needs_elevation=True,
               timeout_s=120, network=False, writes=["system"])
        b.warn("Docker needs your user to be in the 'docker' group. Run `sudo usermod -aG docker $USER` yourself, then log out and back in. Nimbus never runs sudo.")


def compose_route(hit: StackHit, b: B, slug: str) -> None:
    f, host, root = hit.facts, b.host, hit.root
    _docker(b)
    proj = f"nimbus-{slug}"[:60]
    base = ["docker", "compose", "-p", proj, "-f", f["file"]]
    b.step(b.deps, "compose-images" + _suffix(root), "Build the images" if f["has_build"] else "Download the images",
           Cmd(base + (["build"] if f["has_build"] else ["pull"])), root, timeout_s=3600, tier=Tier.CONTAINER)
    b.unknown_size = True
    b.dl_mb, b.disk_mb = b.dl_mb + 300, b.disk_mb + 1500
    b.uninstall.append(f"docker:project:{proj}")
    port = f["ports"][0] if f["ports"] else 0
    if f["privileged"]:
        b.warn("This compose file asks for privileged mode or the Docker socket, which gives containers control of the host. Check it before saying yes.")
    b.launches.append((-2, LaunchSpec(argv=base + ["up", "-d"], cwd=root, kind="compose", port=port, url=f"http://127.0.0.1:{port}/" if port else "",
                                      check=_port_check(port, 240) if port else None)))
    b.tier = Tier.CONTAINER
    b.ports_extra = list(f["ports"])


def dockerfile_route(hit: StackHit, b: B, slug: str) -> None:
    f, root = hit.facts, hit.root
    _docker(b)
    name = f"nimbus-{slug}"[:60]
    b.step(b.deps, "docker-build" + _suffix(root), "Build the image", Cmd(["docker", "build", "-t", name, "."]), root, timeout_s=3600, tier=Tier.CONTAINER)
    b.dl_mb, b.disk_mb = b.dl_mb + 300, b.disk_mb + 1500
    b.unknown_size = True
    port = f["ports"][0] if f["ports"] else 0
    run = ["docker", "run", "--rm", "--name", name, "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    if port:
        run += ["-p", f"127.0.0.1:{port}:{port}"]
    run += [name]
    b.uninstall.append(f"docker:image:{name}")
    b.launches.append((-2, LaunchSpec(argv=run, cwd=root, kind="server" if port else "cli", port=port, url=f"http://127.0.0.1:{port}/" if port else "",
                                      check=_port_check(port, 240) if port else None)))
    b.tier = Tier.CONTAINER


def static_route(hit: StackHit, b: B) -> None:
    """A plain website: nothing to install. Serve the folder on localhost with the Python standard library."""
    host, d = b.host, hit.facts.get("dir", ".")
    py = "python" if host.win else "python3"
    b.need("python")
    port = next((p for p in range(8080, 8180) if port_is_free(p)), 8080)
    index = join_rel(hit.root, d, "index.html")
    b.step(b.build, "static-check", "Check the site files are there", Cmd([py, "-c", "print('static site, nothing to install')"]), hit.root,
           stage=Stage.BUILD, timeout_s=30, verify=Check("file", {"path": index}, 10))
    b.disk_mb += 5
    b.ports_extra.append(port)
    argv = [py, "-m", "http.server", str(port), "--bind", "127.0.0.1"] + (["--directory", d] if d != "." else [])
    b.launches.append((len(SERVER_PRIORITY), LaunchSpec(argv=argv, cwd=hit.root, kind="server", port=port,
                                                       url=f"http://127.0.0.1:{port}/", check=_port_check(port))))
    b.warn("This is a plain website with no build step. Nimbus serves the folder on localhost.")


ROUTES = {"python": python_route, "node": node_route, "rust": rust_route, "go": go_route, "dotnet": dotnet_route, "java": java_route,
          "cmake": cmake_route, "meson": meson_route, "autotools": autotools_route, "make": make_route, "just": make_route, "task": make_route, "static": static_route}


# ---------------------------------------------------------------- alternatives
def alt_routes(det: Detection, ref: RepoRef, host: Host, chosen_container: bool, has_source: bool) -> list[dict]:
    out: list[dict] = []
    if chosen_container and has_source:
        out.append({"kind": "source", "title": "Build from source instead", "tier": 1, "note": "installs into the project folder, no container"})
    if not chosen_container and (det.has("compose") or det.has("dockerfile")):
        out.append({"kind": "container", "title": "Use the project's Docker setup instead", "tier": 2,
                    "note": "runs isolated in containers named nimbus-" + ref.slug})
    name = ref.name.lower()
    if host.family == "arch":
        out.append({"kind": "aur", "title": f"Look for an AUR package named {name}", "command": f"yay -Ss ^{name}$" if host.has("yay") or host.has("paru") else f"pacman -Ss ^{name}$",
                    "note": "AUR packages run build scripts as you; Nimbus shows the PKGBUILD before anything installs"})
    if host.os == "linux" and not det.has("flatpak"):
        out.append({"kind": "flatpak", "title": f"Search Flathub for {name}", "command": f"flatpak search {name}", "note": "read-only search"})
    if host.win:
        out.append({"kind": "winget", "title": f"Search winget for {name}", "command": f"winget search {name}", "note": "read-only search"})
    pk = det.get("pinokio")
    if pk:
        out.append({"kind": "pinokio", "title": "This is a Pinokio app: open it in Pinokio", "note": "Nimbus does not install Pinokio apps itself"})
    return out


# ---------------------------------------------------------------- assemble
def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _free_bytes(path) -> int:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return 0


def build(det: Detection, ref: RepoRef, trust: TrustReport, settings, host: Host, port_free=port_is_free, free_bytes=None) -> Plan:
    b = B(host, ref, settings)
    b.root = det.root
    slug = ref.slug or re.sub(r"[^a-z0-9]+", "-", ref.name.lower())
    prefer = getattr(settings, "prefer_route", "") or ""
    threshold = getattr(settings, "auto_container_below_trust", 40)
    root_langs = [s for s in det.stacks if s.id in LANG_STACKS and s.root == "."]
    langs = root_langs or [s for s in det.stacks if s.id in LANG_STACKS]
    if not langs:
        langs = [s for s in det.stacks if s.id in FALLBACK_STACKS and s.root == "."][:1]
    container = det.get("compose") or det.get("dockerfile")
    flat = det.get("flatpak")
    low_trust = trust.score < threshold or any(f.severity == "block" for f in trust.flags)
    use_container = False
    if container:
        if prefer == "container" or (prefer != "source" and (not langs or low_trust or not root_langs)):
            # no app at the top, only pieces in folders (a desktop app, a catalog) next to a Docker setup: the
            # container is how the author meant it to run (live 2026-12-21: onepacedownloader)
            use_container = True
    if not langs and flat and not container:
        langs = [flat]
    elif low_trust and not use_container:
        b.warn("This repo scores low on trust and ships no Docker setup, so Nimbus cannot run it in a container. Everything installs into its own folder, but build scripts still run as you. Say no if unsure.")
    # ---- routes
    if use_container:
        hit = det.get("compose") or det.get("dockerfile")
        (compose_route if hit.id == "compose" else dockerfile_route)(hit, b, slug)
        b.stack.append(hit.id)
    else:
        node_hits = [s for s in langs if s.id == "node"]
        tauri_rust = next((s for s in det.stacks if s.id == "rust" and (s.root.endswith("src-tauri") or s.facts.get("tauri"))), None)
        used_tauri = False
        for hit in langs:
            if hit.id == "node" and hit.facts["tauri"] and tauri_rust is not None:
                node_route(hit, b, tauri=tauri_rust)
                b.stack += ["node", "tauri"]
                used_tauri = True
                continue
            if hit.id == "rust" and used_tauri:
                continue
            fn = ROUTES.get(hit.id)
            if hit.id == "flatpak":
                fn = flatpak_route
            if fn:
                fn(hit, b)
                b.stack.append(hit.id)
        if det.has("swift") and not langs:
            b.platform_notes.append("This is an Apple (Swift/Xcode) project and needs macOS.")
        if not b.stack and det.get("pinokio"):
            b.warn("This is a Pinokio app. Open it in Pinokio.")
    # extra info stacks
    if det.get("devcontainer") and not use_container:
        b.warn("The repo has a dev container definition; Nimbus ignores it and installs natively.")
    # ---- env
    b.env = list(det.env_keys)
    for hit in det.stacks:
        if hit.id == "compose":
            for v in hit.facts["required_vars"]:
                if not any(k.name == v for k in b.env):
                    b.env.append(EnvKey(v, "ask", "", True, "required by the compose file"))
    # ---- system steps first
    sys_steps, sys_warn, _missing = sysdeps.system_steps(b.sys, host, ref.name)
    for w in sys_warn:
        b.warn(w)
    ordered = sys_steps + b.runtime + b.deps + b.build
    # ---- guard the commands
    kept: list[Step] = []
    for st in ordered:
        verdict, why = safety.check(st.command_text(), tainted=False)
        if verdict == safety.DENY:
            b.warn(f"Dropped step '{st.title}': {why}.")
            continue
        kept.append(st)
    # ---- launch
    launch = LaunchSpec()
    if b.launches:
        b.launches.sort(key=lambda x: x[0])
        launch = b.launches[0][1]
        for _p, other in b.launches[1:]:
            if other.kind == "server" and other.port and other.port != launch.port:
                b.warn(f"Also found something that serves on port {other.port}; Nimbus starts only the main one.")
                break
    ports = sorted({p for p in ([launch.port] if launch.port else []) + b.ports_extra if p})
    for p in ports:
        if not port_free(p):
            b.warn(f"Port {p} is in use right now. Stop what is using it before starting the app, or it will not start.")
    # ---- platform
    usable = bool(kept) or bool(launch.argv)
    platform_ok = usable or not b.platform_notes
    if b.platform_notes and not usable:
        for n in b.platform_notes:
            b.warn(n)
    # ---- disk
    free = (free_bytes or _free_bytes)(getattr(settings, "projects_dir", Path.home()))
    if free and b.disk_mb * 1024 * 1024 > 0.8 * free:
        b.warn(f"This needs about {b.disk_mb} MB and only {free // (1024 * 1024)} MB is free where it would be installed.")
    if host.gpu != "none":
        b.add_runtime(f"GPU: {host.gpu}" + (f" (CUDA {host.cuda})" if host.cuda else ""))
    if b.unknown_size:
        b.warn("Docker image sizes are not known until they are pulled.")
    if host.win and any(s.argv[:1] == ["winget"] for s in kept):
        b.warn("After Windows installs new tools, Nimbus may need a restart before it can find them.")
    uninstall = []
    for p in b.uninstall + [".nimbus"]:
        if p not in uninstall:
            uninstall.append(p)
    return Plan(repo=ref, trust=trust, tier=b.tier, stack=b.stack, steps=kept, ports=ports, env_keys=b.env, est_download_mb=b.dl_mb,
                est_disk_mb=b.disk_mb, runtimes=b.runtimes, launch=launch, uninstall_paths=uninstall, warnings=b.warnings,
                platform_ok=platform_ok, alt_routes=alt_routes(det, ref, host, use_container, bool(langs) and not use_container or bool(langs)))


def plan(ref: RepoRef, root, trust: TrustReport, settings, host: Host | None = None, **kw) -> Plan:
    """Services.plan hook: read the tree at `root`, describe this PC, return the Plan."""
    det = detect(root, ref.name)
    return build(det, ref, trust, settings, host or probe(), **kw)
