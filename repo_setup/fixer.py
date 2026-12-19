"""Self-repair for a failed step: read the error, change the plan a little, never repeat yourself.

`Fixer` is `Services.repair`: `(step, tail, attempt, lessons, plan) -> Step | None`. The pipeline caps attempts
(3 per step) and total commands; this decides WHAT to try.

1. A table of known failures (no model cost) produces a concrete next step.
2. If the table has nothing new, a read-only advisor (the Claude CLI in the repo folder) is asked, at most 3 times per step.
3. None means "give up": the pipeline reports stuck, and `diagnosis.json` in the app folder holds the likely cause
   and the exact commands the user can run themselves.

A returned step with an id starting `fix:` runs first and the pipeline then runs the original again. Any other
step replaces the original (same command with a changed flag, port, environment)."""
from __future__ import annotations

import dataclasses
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import advisor as adv
from . import isolation, safety
from .model import Check, Step, Tier

WIN = sys.platform.startswith("win")
FIX_PREFIX = "fix:"
CPU_TORCH = "https://download.pytorch.org/whl/cpu"
NETWORK_RETRIES = 2
ADVISOR_CALLS_PER_STEP = 3


@dataclass
class Diagnosis:
    category: str = "other"
    text: str = ""
    candidates: list[Step] = field(default_factory=list)  # best first
    manual: list[str] = field(default_factory=list)       # what the user can run themselves
    fatal: bool = False                                    # no automatic fix makes sense
    retry_same: bool = False                               # same command again after a pause


# ---- package knowledge: tool -> (pacman, apt, dnf, winget id, binary to check)
TOOLS = {
    "git": ("git", "git", "git", "Git.Git", "git"), "curl": ("curl", "curl", "curl", "cURL.cURL", "curl"),
    "unzip": ("unzip", "unzip", "unzip", "", "unzip"), "ffmpeg": ("ffmpeg", "ffmpeg", "ffmpeg", "Gyan.FFmpeg", "ffmpeg"),
    "make": ("base-devel", "build-essential", "make", "", "make"), "gcc": ("base-devel", "build-essential", "gcc", "", "gcc"),
    "g++": ("base-devel", "build-essential", "gcc-c++", "", "g++"), "cc": ("base-devel", "build-essential", "gcc", "", "cc"),
    "cmake": ("cmake", "cmake", "cmake", "Kitware.CMake", "cmake"), "ninja": ("ninja", "ninja-build", "ninja-build", "", "ninja"),
    "pkg-config": ("pkgconf", "pkg-config", "pkgconf-pkg-config", "", "pkg-config"),
    "node": ("nodejs npm", "nodejs npm", "nodejs npm", "OpenJS.NodeJS.LTS", "node"),
    "npm": ("nodejs npm", "nodejs npm", "nodejs npm", "OpenJS.NodeJS.LTS", "npm"),
    "python": ("python", "python3", "python3", "Python.Python.3.12", "python3"),
    "python3": ("python", "python3", "python3", "Python.Python.3.12", "python3"),
    "pip": ("python-pip", "python3-pip", "python3-pip", "", "pip"), "pip3": ("python-pip", "python3-pip", "python3-pip", "", "pip3"),
    "cargo": ("rust", "cargo", "cargo", "Rustlang.Rustup", "cargo"), "rustc": ("rust", "rustc", "rust", "Rustlang.Rustup", "rustc"),
    "go": ("go", "golang", "golang", "GoLang.Go", "go"), "java": ("jdk-openjdk", "default-jdk", "java-latest-openjdk-devel", "", "java"),
    "mvn": ("maven", "maven", "maven", "", "mvn"), "gradle": ("gradle", "gradle", "gradle", "", "gradle"),
    "dotnet": ("dotnet-sdk", "dotnet-sdk-8.0", "dotnet-sdk-8.0", "Microsoft.DotNet.SDK.8", "dotnet"),
    "docker": ("docker docker-compose", "docker.io docker-compose-v2", "docker docker-compose", "Docker.DockerDesktop", "docker"),
    "podman": ("podman", "podman", "podman", "", "podman"), "flatpak": ("flatpak", "flatpak", "flatpak", "", "flatpak"),
    "yarn": ("yarn", "yarnpkg", "yarnpkg", "Yarn.Yarn", "yarn"), "pnpm": ("pnpm", "", "", "pnpm.pnpm", "pnpm"),
    "bun": ("", "", "", "Oven-sh.Bun", "bun"), "uv": ("uv", "", "", "astral-sh.uv", "uv"),
}
# C headers and pkg-config names -> (pacman, apt)
LIBS = {
    "zlib": ("zlib", "zlib1g-dev"), "openssl": ("openssl", "libssl-dev"), "ffi": ("libffi", "libffi-dev"),
    "png": ("libpng", "libpng-dev"), "jpeglib": ("libjpeg-turbo", "libjpeg-dev"), "jpeg": ("libjpeg-turbo", "libjpeg-dev"),
    "sqlite3": ("sqlite", "libsqlite3-dev"), "curl": ("curl", "libcurl4-openssl-dev"), "bz2": ("bzip2", "libbz2-dev"),
    "lzma": ("xz", "liblzma-dev"), "readline": ("readline", "libreadline-dev"), "ncurses": ("ncurses", "libncurses-dev"),
    "curses": ("ncurses", "libncurses-dev"), "uuid": ("util-linux-libs", "uuid-dev"), "xml2": ("libxml2", "libxml2-dev"),
    "xslt": ("libxslt", "libxslt1-dev"), "gtk": ("gtk3", "libgtk-3-dev"), "gtk-3": ("gtk3", "libgtk-3-dev"),
    "x11": ("libx11", "libx11-dev"), "gl": ("mesa", "libgl1-mesa-dev"), "alsa": ("alsa-lib", "libasound2-dev"),
    "asoundlib": ("alsa-lib", "libasound2-dev"), "portaudio": ("portaudio", "portaudio19-dev"), "sdl2": ("sdl2", "libsdl2-dev"),
    "glib-2.0": ("glib2", "libglib2.0-dev"), "cairo": ("cairo", "libcairo2-dev"), "pango": ("pango", "libpango1.0-dev"),
    "python": ("python", "python3-dev"), "openblas": ("openblas", "libopenblas-dev"), "hdf5": ("hdf5", "libhdf5-dev"),
    "libudev": ("systemd-libs", "libudev-dev"), "dbus-1": ("dbus", "libdbus-1-dev"), "webkit2gtk-4.1": ("webkit2gtk-4.1", "libwebkit2gtk-4.1-dev"),
    "fontconfig": ("fontconfig", "libfontconfig-dev"), "freetype2": ("freetype2", "libfreetype-dev"), "tiff": ("libtiff", "libtiff-dev"),
}
PY_NAMES = {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn", "bs4": "beautifulsoup4",
            "dotenv": "python-dotenv", "dateutil": "python-dateutil", "skimage": "scikit-image", "serial": "pyserial",
            "Crypto": "pycryptodome", "jwt": "pyjwt", "OpenSSL": "pyopenssl", "attr": "attrs", "magic": "python-magic",
            "usb": "pyusb", "git": "gitpython", "google": "protobuf", "zmq": "pyzmq", "fitz": "pymupdf"}


def detect_manager(which=shutil.which, win: bool = WIN) -> str | None:
    if win:
        return "winget" if which("winget") else None
    for exe, name in (("pacman", "pacman"), ("apt-get", "apt"), ("dnf", "dnf"), ("zypper", "zypper"), ("brew", "brew")):
        if which(exe):
            return name
    return None


def _tail_text(tail: list[str], n: int = 150) -> str:
    return "\n".join(tail[-n:])


def pip_args(argv: list[str]) -> list[str] | None:
    """Arguments after `pip` for `pip ...` and `python -m pip ...`; None for anything else (including `uv pip`)."""
    if not argv:
        return None
    base = os.path.basename(argv[0]).lower().removesuffix(".exe")
    if base in ("pip", "pip3") or re.fullmatch(r"pip\d[\d.]*", base):
        return argv[1:]
    if re.fullmatch(r"python[\d.]*", base) and argv[1:3] == ["-m", "pip"]:
        return argv[3:]
    return None


class Fixer:
    def __init__(self, settings, advisor: adv.Advisor | None = None, which=shutil.which, sleep=time.sleep,
                 manager: str | None = None, lookup=None, win: bool = WIN, clone_dir=None):
        self._settings = settings
        self.advisor = advisor or adv.NullAdvisor()
        self.which, self.sleep, self.win = which, sleep, win
        self.manager = manager if manager is not None else detect_manager(which, win)
        self.lookup = lookup if lookup is not None else self._default_lookup
        self.clone_dir = clone_dir  # (plan) -> Path ; default reads state.json
        self.tried: dict[tuple, set[str]] = {}
        self.counts: dict[tuple, int] = {}
        self.notes: dict[tuple, list[str]] = {}

    # ---- plumbing
    def settings(self):
        return self._settings() if callable(self._settings) else self._settings

    def _slug(self, plan) -> str:
        return getattr(getattr(plan, "repo", None), "slug", "") or "app"

    def _clone(self, plan) -> Path | None:
        if self.clone_dir:
            return Path(self.clone_dir(plan))
        try:
            st = json.loads((self.settings().app_dir(self._slug(plan)) / "state.json").read_text(encoding="utf-8"))
            return Path(st["clone"])
        except (OSError, ValueError, KeyError):
            return None

    def _count(self, key, what: str, bump: bool = False) -> int:
        k = key + (what,)
        if bump:
            self.counts[k] = self.counts.get(k, 0) + 1
        return self.counts.get(k, 0)

    def _remember(self, plan, step: Step, diag: Diagnosis, tail: list[str]) -> None:
        try:
            d = self.settings().app_dir(self._slug(plan))
            d.mkdir(parents=True, exist_ok=True)
            red = safety.Redactor()
            (d / "diagnosis.json").write_text(json.dumps({
                "step": step.title or step.id, "command": step.command_text(), "category": diag.category,
                "diagnosis": diag.text, "manual": diag.manual, "tail": [red(x) for x in tail[-30:]],
                "at": time.time()}), encoding="utf-8")
        except OSError:
            pass

    # ---- Services.repair
    def __call__(self, step: Step, tail: list[str], attempt: int, lessons: list[str], plan) -> Step | None:
        base = step.id[len(FIX_PREFIX):].split(":")[0] if step.id.startswith(FIX_PREFIX) else step.id
        key = (self._slug(plan), base)
        clone = self._clone(plan)
        diag = self.classify(step, tail, plan, clone, key)
        self._remember(plan, step, diag, tail)
        if diag.fatal and not diag.candidates:
            return None
        tried = self.tried.setdefault(key, set())
        if step.id.startswith(FIX_PREFIX) and not diag.retry_same:
            tried.add(step.sha())
            return None  # a fix that itself failed: report, do not stack fixes on fixes
        if diag.retry_same:
            if self._count(key, "net") >= NETWORK_RETRIES:
                diag.fatal = True
                diag.text = "The network kept failing. Check your connection (or the site's status) and run the setup again."
                self._remember(plan, step, diag, tail)
                return None
            n = self._count(key, "net", bump=True)
            self.sleep(min(5 * n, 15))
            return dataclasses.replace(step)
        for cand in diag.candidates:
            if cand.sha() in tried:
                continue
            tried.add(cand.sha())
            if clone:
                isolation.rollback(clone, step)
            return cand
        return self._ask_advisor(step, tail, lessons, plan, clone, key, diag)

    # ---- the advisor, bounded
    def _ask_advisor(self, step, tail, lessons, plan, clone, key, diag: Diagnosis) -> Step | None:
        if isinstance(self.advisor, adv.NullAdvisor) or clone is None:
            return None
        if self._count(key, "advisor") >= ADVISOR_CALLS_PER_STEP:
            return None
        self._count(key, "advisor", bump=True)
        facts = {"platform": sys.platform, "stack": list(getattr(plan, "stack", []) or [])}
        notes = list(lessons) + self.notes.get(key, [])
        fix = self.advisor.diagnose(clone, step, tail, notes, facts)
        if fix.lesson:
            self.notes.setdefault(key, []).append(fix.lesson)
        if fix.diagnosis:
            self.notes.setdefault(key, []).append(f"advisor said: {fix.diagnosis[:160]}")
            diag.text, diag.category = fix.diagnosis, fix.category
            self._remember(plan, step, diag, tail)
        if fix.give_up or not fix.steps:
            return None
        tried = self.tried.setdefault(key, set())
        out = self._combine(fix.steps, base=key[1])
        if out is None or out.sha() in tried:
            return None
        tried.add(out.sha())
        isolation.rollback(clone, step)
        if not out.needs_elevation and out.tier == Tier.LOCAL:
            out = dataclasses.replace(out, env={**isolation.local_env(self.settings().app_dir(self._slug(plan)) / "home"), **out.env})
        return out

    def _combine(self, steps: list[Step], base: str) -> Step | None:
        """One step out of the advisor's list: an admin step on its own, else the local steps chained."""
        sysx = [s for s in steps if s.needs_elevation or s.tier == Tier.SYSTEM]
        if sysx:
            s = dataclasses.replace(sysx[0], id=f"{FIX_PREFIX}{base}:adv")
            return s
        first = steps[0]
        same = [s for s in steps if s.cwd == first.cwd]
        if len(same) == 1 or self.win:
            return dataclasses.replace(first, id=f"{FIX_PREFIX}{base}:adv")
        line = " && ".join(safety.quote(s.argv) for s in same)
        return Step(id=f"{FIX_PREFIX}{base}:adv", stage=first.stage, title="; ".join(s.title for s in same)[:100],
                    shell=line, cwd=first.cwd, timeout_s=max(s.timeout_s for s in same), source="advisor",
                    network=any(s.network for s in same))

    # ---- the table
    def classify(self, step: Step, tail: list[str], plan, clone: Path | None, key: tuple) -> Diagnosis:
        text = _tail_text(tail)
        for fn in (self._disk, self._ssl, self._pip_env, self._perm, self._oom, self._port, self._network, self._cuda,
                   self._py_too_new, self._header, self._tool, self._module):
            d = fn(step, text, plan, clone, key)
            if d:
                return d
        return Diagnosis("other", "No known cause in the output.")

    def _disk(self, step, text, *a) -> Diagnosis | None:
        if re.search(r"No space left on device|Disk quota exceeded|ENOSPC", text):
            return Diagnosis("other", "The disk is full.", fatal=True,
                             manual=["Free some space (df -h shows where), then run the setup again."])

    def _ssl(self, step, text, *a) -> Diagnosis | None:
        if re.search(r"CERTIFICATE_VERIFY_FAILED|SSL certificate problem|unable to verify the first certificate|self[- ]signed certificate", text, re.I):
            return Diagnosis("network", "A certificate check failed. Nimbus never turns certificate checks off; "
                             "this is usually a proxy, antivirus or wrong system clock.", fatal=True,
                             manual=["Check the system date and any proxy or VPN, then run the setup again."])

    def _pip_env(self, step, text, plan, clone, key) -> Diagnosis | None:
        if not re.search(r"externally-managed-environment|Could not find an activated virtualenv|PIP_REQUIRE_VIRTUALENV", text):
            return None
        args = pip_args(step.argv)
        if args is None:
            return None
        py = self.which("python3") and "python3" or ("python" if self.which("python") else "py")
        venv_py = isolation.venv_python(".")
        if self.win:
            q = " ".join(safety.ps_quote(a) for a in args)
            line = f"{py} -m venv .venv; if ($LASTEXITCODE -eq 0) {{ & '{venv_py}' -m pip {q} }}"
        else:
            line = f"{shlex.quote(py)} -m venv .venv && {shlex.quote('./' + venv_py)} -m pip {shlex.join(args)}"
        cand = dataclasses.replace(step, shell=line, argv=[], writes=sorted(set(step.writes) | {".venv"}))
        return Diagnosis("python_dep_conflict", "pip must run inside a project virtualenv; creating .venv.", [cand])

    def _perm(self, step, text, plan, clone, key) -> Diagnosis | None:
        if not re.search(r"EACCES|EPERM|Permission denied|PermissionError", text):
            return None
        if clone and not self.win:
            for m in re.finditer(r"(?:^|[\s:'\"])(\./[\w./+-]+|(?:[\w.+-]+/)+[\w.+-]+)(?:: Permission denied|')", text):
                p = (Path(clone) / step.cwd / m.group(1)).resolve()
                if p.is_file() and safety.inside(clone, p) and not os.access(p, os.X_OK) and not p.suffix in (".json", ".md", ".txt"):
                    cand = Step(id=f"{FIX_PREFIX}{step.id}:chmod", stage=step.stage, title=f"Make {m.group(1)} executable",
                                argv=["chmod", "u+x", os.path.relpath(p, Path(clone) / step.cwd)], cwd=step.cwd,
                                timeout_s=30, network=False, source="advisor")
                    return Diagnosis("permission", f"{m.group(1)} is not executable.", [cand])
        args = step.argv
        if len(args) > 2 and os.path.basename(args[0]) in ("npm", "pnpm", "yarn") and ("-g" in args or "--global" in args) \
                and "npm_config_prefix" not in step.env:
            prefix = str(self.settings().app_dir(self._slug(plan)) / "home" / ".npm-global")
            cand = dataclasses.replace(step, env={**step.env, "npm_config_prefix": prefix})
            return Diagnosis("permission", "The global install needed admin rights; using a private folder instead.", [cand])
        return Diagnosis("permission", "A file or folder is not writable. Nimbus will not change permissions broadly or use admin "
                         "rights for this.", fatal=True,
                         manual=["Check who owns the project folder (ls -ld), fix just that, and run the setup again."])

    def _oom(self, step, text, plan, clone, key) -> Diagnosis | None:
        if not re.search(r"(?m)^Killed\b|\bKilled\s+\S|std::bad_alloc|JavaScript heap out of memory|Cannot allocate memory|"
                         r"out of memory|\bOOM\b|signal: 9|SIGKILL|Segmentation fault \(core dumped\)\s*$", text):
            return None
        level = self._count(key, "oom", bump=True)
        jobs = "2" if level <= 1 else "1"
        env = {**step.env, "MAKEFLAGS": f"-j{jobs}", "CMAKE_BUILD_PARALLEL_LEVEL": jobs, "CARGO_BUILD_JOBS": jobs,
               "NODE_OPTIONS": f"--max-old-space-size={2048 if level <= 1 else 1536}", "UV_CONCURRENT_BUILDS": jobs}
        argv = [re.sub(r"^-j\d*$", f"-j{jobs}", a) for a in step.argv]
        cand = dataclasses.replace(step, env=env, argv=argv)
        if jobs == "1" and level > 2:
            return Diagnosis("oom", "Out of memory even with one job. Close other programs or add swap.", fatal=True,
                             manual=["Free memory (close browsers), or add swap, then run the setup again."])
        return Diagnosis("oom", f"Ran out of memory; retrying with {jobs} parallel job(s).", [cand])

    def _port(self, step, text, plan, clone, key) -> Diagnosis | None:
        m = re.search(r"EADDRINUSE\D{0,40}?(\d{2,5})|[Aa]ddress already in use\D{0,40}?(\d{2,5})|[Pp]ort (\d{2,5}) is (?:already )?in use", text)
        if not m and not re.search(r"EADDRINUSE|Address already in use", text):
            return None
        old = int(next((g for g in (m.groups() if m else ()) if g), 0) or 0)
        taken = set(getattr(plan, "ports", []) or [])
        new = isolation.pick_free_port(old or 8000, taken)
        argv = list(step.argv)
        swapped = False
        for i, a in enumerate(argv):
            if old and a in (str(old),) and i and argv[i - 1] in ("--port", "-p", "--listen-port", "--server-port"):
                argv[i], swapped = str(new), True
            elif old and re.fullmatch(rf"--port={old}", a):
                argv[i], swapped = f"--port={new}", True
        env = {**step.env, "PORT": str(new)}
        cand = dataclasses.replace(step, argv=argv, env=env)
        launch = getattr(plan, "launch", None)
        if launch and old and launch.port == old:  # keep the verify check and the launcher pointing at the new port
            launch.port = new
            launch.url = launch.url.replace(f":{old}", f":{new}") if launch.url else launch.url
            launch.argv = [f"--port={new}" if a == f"--port={old}" else (str(new) if a == str(old) else a) for a in launch.argv]
            if launch.check and launch.check.spec.get("port") == old:
                launch.check.spec["port"] = new
            if launch.check and launch.check.spec.get("url"):
                launch.check.spec["url"] = launch.check.spec["url"].replace(f":{old}", f":{new}")
        why = f"Port {old or 'in use'} is taken; using {new}" + ("" if swapped else " (PORT variable)") + "."
        return Diagnosis("port_in_use", why, [cand])

    def _network(self, step, text, *a) -> Diagnosis | None:
        if re.search(r"Connection (?:reset|refused|aborted)|Temporary failure in name resolution|Could not resolve host|"
                     r"Read timed out|ETIMEDOUT|ECONNRESET|ENOTFOUND|EAI_AGAIN|Network is unreachable|\b429\b.*(?:Too Many|rate)|"
                     r"[Rr]ate limit|503 Service|Failed to connect|ConnectTimeout|[Tt]imed out", text):
            return Diagnosis("network", "The network failed; trying again after a pause.", retry_same=True)

    def _cuda(self, step, text, *a) -> Diagnosis | None:
        if not re.search(r"CUDA|libcudart|libcuda\.so|NVIDIA driver|No CUDA GPUs|torch\.cuda\.is_available\(\)", text, re.I):
            return None
        args = pip_args(step.argv)
        if args is None or "install" not in args or CPU_TORCH in step.command_text():
            return Diagnosis("other", "GPU libraries failed to load; no automatic CPU fallback for this step.")
        extra = ["--index-url", CPU_TORCH, "--extra-index-url", "https://pypi.org/simple"]
        cand = dataclasses.replace(step, argv=[*step.argv, *extra])
        return Diagnosis("extras_flag", "No usable GPU for the CUDA build; using the CPU build of PyTorch.", [cand])

    def _py_too_new(self, step, text, plan, clone, key) -> Diagnosis | None:
        """A pinned package has no wheel for this very new Python and cannot compile: rebuild the venv on an older Python."""
        if not (step.argv[:2] == ["uv", "pip"] or pip_args(step.argv) is not None):
            return None
        if not re.search(r"Failed to build|Could not build wheels|Building wheel for \S+ .*(?:failed|did not run)|maturin failed|"
                         r"subprocess-exited-with-error|error: could not compile", text):
            return None
        if not self.which("uv"):
            return None
        level = self._count(key, "pyold", bump=True)
        if level > 2:
            return None
        ver = ("3.12", "3.11")[level - 1]
        cfg = Path(clone or ".") / step.cwd / ".venv" / "pyvenv.cfg"
        try:
            m = re.search(r"^version(?:_info)?\s*=\s*(\d+)\.(\d+)", cfg.read_text(encoding="utf-8"), re.M)
            if m and (int(m[1]), int(m[2])) <= tuple(int(x) for x in ver.split(".")):
                return None  # already that old: the failure is something else
        except OSError:
            pass
        cand = Step(id=f"{FIX_PREFIX}{step.id}:py{ver.replace('.', '')}", stage=step.stage, title=f"Use Python {ver} (a package has no build for the newest)",
                    argv=["uv", "venv", "--python", ver, "--clear", ".venv"], cwd=step.cwd, timeout_s=600, network=True,
                    source="advisor", writes=[".venv"], env=dict(step.env))
        return Diagnosis("python_version", f"A dependency does not build on the newest Python; rebuilding the virtualenv with Python {ver}.", [cand])

    def _header(self, step, text, plan, clone, key) -> Diagnosis | None:
        names: list[tuple[str, str]] = []
        for m in re.finditer(r"fatal error: ([\w/.+-]+\.h)(?:pp)?: No such file", text):
            names.append(("header", m.group(1)))
        for m in re.finditer(r"Package '([\w.+-]+)'(?:,| was)|Package ([\w.+-]+) was not found in the pkg-config|"
                             r"(?:cannot find|library not found for) -l([\w.+-]+)|Could not find (?:system )?(?:library )?['\"]?(lib[\w.+-]+)", text):
            names.append(("lib", next(g for g in m.groups() if g)))
        if not names:
            return None
        kind, name = names[0]
        pkgs, label = self._lib_packages(kind, name)
        if not pkgs or not self.manager:
            hint = f"a development package that provides {name}"
            return Diagnosis("missing_compiler", f"The build needs {hint}, and I could not tell which package.", fatal=True,
                             manual=[f"Install the development package for {name} with your package manager, then run the setup again."])
        cand = self._system_step(step, pkgs, f"Install {label}")
        return Diagnosis("missing_pkg", f"The build needs {label}.", [cand], manual=[safety.quote(cand.argv)])

    def _lib_packages(self, kind: str, name: str) -> tuple[list[str], str]:
        stem = re.sub(r"\.h(pp)?$", "", name.split("/")[0] if kind == "header" and "/" in name and name.split("/")[0] != "" else name)
        full, stem = stem.lower(), stem.lower().removeprefix("lib")
        mi = {"pacman": 0, "apt": 1}.get(self.manager or "", None)
        for k in (full, stem, stem.split("-")[0], stem.rstrip("0123456789.")):
            if k in LIBS and mi is not None:
                return [LIBS[k][mi]], LIBS[k][mi]
        if self.manager == "pacman" and kind == "header":
            found = self.lookup(self.manager, "/usr/include/" + name)
            if found:
                return [found], found
        return [], name

    def _tool(self, step, text, plan, clone, key) -> Diagnosis | None:
        pats = (r"(?m)(?:^|[\s:'\"(])([\w.+-]+): (?:command )?not found", r"No such file or directory: '([^']+)'",
                r"spawn (\S+) ENOENT", r"'([\w.+-]+)' is not recognized", r"cannot start: .*?'([^']+)'",
                r"linker `([\w.+-]+)` not found", r"No (CMAKE_C(?:XX)?_COMPILER) could be found|Could not find compiler")
        name = ""
        for p in pats:
            m = re.search(p, text)
            if m:
                name = (m.group(1) or "").strip() if m.groups() else "cc"
                break
        if re.search(r"No CMAKE_CXX_COMPILER could be found", text):
            name = "g++"
        elif re.search(r"No CMAKE_C_COMPILER could be found|Could not find compiler", text):
            name = "gcc"
        name = os.path.basename(name).removesuffix(".exe")
        if not name:
            return None
        # a project-local program is never installed from a package manager
        if clone and (Path(clone) / step.cwd / name).exists():
            return None
        if self.which(name):
            return None
        entry = TOOLS.get(name)
        if not entry:
            return None
        # a user-local route first, when its tool is here: no admin rights
        if name in ("cargo", "rustc") and self.which("rustup"):
            cand = Step(id=f"{FIX_PREFIX}{step.id}:rustup", stage=step.stage, title="Install the Rust toolchain (rustup, user-local)",
                        argv=["rustup", "default", "stable"], timeout_s=1200, source="advisor",
                        verify=Check("cmd", {"argv": ["cargo", "--version"]}, 60))
            return Diagnosis("missing_pkg", "Rust is not set up; rustup can install it without admin rights.", [cand])
        if not self.manager:
            return Diagnosis("missing_pkg", f"'{name}' is missing and no supported package manager was found.", fatal=True,
                             manual=[f"Install {name}, then run the setup again."])
        col = {"pacman": 0, "apt": 1, "dnf": 2, "winget": 3}.get(self.manager)
        pkgs = (entry[col].split() if col is not None and entry[col] else [])
        if not pkgs:
            return Diagnosis("missing_pkg", f"'{name}' is missing; {self.manager} has no package for it that I know of.", fatal=True,
                             manual=[f"Install {name} manually, then run the setup again."])
        cand = self._system_step(step, pkgs, f"Install {name}", check=entry[4])
        return Diagnosis("missing_pkg", f"'{name}' is missing; it needs a system package ({' '.join(pkgs)}).", [cand],
                         manual=[safety.quote(cand.argv)])

    def _module(self, step, text, plan, clone, key) -> Diagnosis | None:
        m = re.search(r"(?:ModuleNotFoundError|ImportError): No module named '?([\w.]+)", text)
        if not m or clone is None:
            return None
        venv = Path(clone) / step.cwd / isolation.venv_python(".")
        if not venv.exists():
            return None
        top = m.group(1).split(".")[0]
        pkg = PY_NAMES.get(top, top.replace("_", "-"))
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", pkg):
            return None
        cand = Step(id=f"{FIX_PREFIX}{step.id}:pip", stage=step.stage, title=f"Install the Python package {pkg}",
                    argv=[isolation.venv_python("."), "-m", "pip", "install", pkg], cwd=step.cwd, timeout_s=600, source="advisor")
        return Diagnosis("missing_pkg", f"Python package {pkg} was not installed; adding it to the project's virtualenv.", [cand])

    # ---- helpers
    def _system_step(self, step: Step, pkgs: list[str], title: str, check: str = "") -> Step:
        s = adv.system_install_step(self.manager, pkgs[0], step_id=f"{FIX_PREFIX}{step.id}:sys")
        s.argv = s.argv[:-1] + pkgs
        s.title = title
        if check:
            s.verify = Check("cmd", {"argv": [check, "--version"]}, 60)
        s.stage = step.stage
        return s

    def _default_lookup(self, manager: str, path: str) -> str | None:
        """Read-only file-to-package search (pacman -F). Needs the file database; unknown otherwise."""
        if manager != "pacman" or not self.which("pacman"):
            return None
        try:
            p = subprocess.run(["pacman", "-F", "--machinereadable", path], capture_output=True, text=True, timeout=30,
                               stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):
            return None
        for line in p.stdout.splitlines():
            parts = line.split("\0")
            if len(parts) >= 2 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9+._-]*", parts[1]):
                return parts[1]
        return None


def repair_services(settings, advisor=None, **kw):
    """(Fixer, Elevator) ready to drop into `Services(repair=..., elevate=...)`."""
    from .elevate import Elevator
    return Fixer(settings, advisor, **kw), Elevator()
