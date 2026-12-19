"""Keeps installs inside the project: tool caches and prefixes in the app's own home, container wrappers,
rollback of what a failed step wrote, free-port picking.

Everything here is data in, data out. Nothing runs a command except `container_state` (read-only)."""
from __future__ import annotations

import dataclasses
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from . import safety
from .model import Step, Tier

WIN = sys.platform.startswith("win")

# only these are ever deleted by a rollback, and only when a step declared them in `writes`
ROLLBACK_NAMES = {".venv", "venv", "node_modules", "target", "build", "dist", "out", ".next", ".nuxt", "__pycache__",
                  ".cache", "_build", "obj", "bin", ".gradle", ".pytest_cache", ".tox", ".nimbus"}
NEVER_REMOVE = {".git", ".env", ".gitignore", "README.md", "LICENSE"}


def local_env(home, strict: bool = True) -> dict:
    """Environment that sends every toolchain's caches, prefixes and global installs into `home`.
    `home` is the per-app folder (apps/<slug>/home), so uninstall removes all of it."""
    h = Path(home)
    real = Path(os.path.expanduser("~"))
    env = {
        "XDG_CACHE_HOME": str(h / ".cache"), "XDG_DATA_HOME": str(h / ".local/share"),
        "XDG_CONFIG_HOME": str(h / ".config"),
        "PIP_CACHE_DIR": str(h / ".cache/pip"), "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "UV_CACHE_DIR": str(h / ".cache/uv"), "UV_PYTHON_INSTALL_DIR": str(h / ".local/share/uv-python"),
        "POETRY_VIRTUALENVS_IN_PROJECT": "1", "PIPENV_VENV_IN_PROJECT": "1", "POETRY_CACHE_DIR": str(h / ".cache/poetry"),
        "npm_config_cache": str(h / ".cache/npm"), "npm_config_prefix": str(h / ".npm-global"),
        "npm_config_update_notifier": "false", "npm_config_fund": "false",
        "PNPM_HOME": str(h / ".local/share/pnpm"), "BUN_INSTALL": str(h / ".bun"),
        "COREPACK_HOME": str(h / ".cache/corepack"), "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
        "CARGO_HOME": str(h / ".cargo"), "GOPATH": str(h / "go"), "GOMODCACHE": str(h / "go/pkg/mod"),
        "GOCACHE": str(h / ".cache/go-build"), "GRADLE_USER_HOME": str(h / ".gradle"),
        "DOTNET_CLI_HOME": str(h / ".dotnet"), "NUGET_PACKAGES": str(h / ".nuget/packages"),
        "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1",
        "CI": "1", "DEBIAN_FRONTEND": "noninteractive", "GIT_TERMINAL_PROMPT": "0",
    }
    # toolchains the user already installed in their real home stay usable: the compilers are shared, the
    # packages and caches are not
    for var, rel in (("RUSTUP_HOME", ".rustup"),):
        if (real / rel).is_dir():
            env[var] = str(real / rel)
    if strict:
        env["PIP_REQUIRE_VIRTUALENV"] = "1"  # a bare `pip install` fails instead of touching the system Python
    return env


def isolate(step: Step, home, strict: bool = True) -> Step:
    """Copy of `step` with the isolation environment merged in (the step's own env wins).
    Changes the step hash, so do it when the plan is built, before the user approves it."""
    if step.tier != Tier.LOCAL or step.needs_elevation:
        return step
    return dataclasses.replace(step, env={**local_env(home, strict), **step.env})


def venv_python(root=".") -> str:
    """Relative path of the project venv's python, for argv built into a step."""
    return str(Path(root) / ".venv" / ("Scripts/python.exe" if WIN else "bin/python"))


# ---- rollback
def rollback(root, step: Step) -> list[str]:
    """Remove what a failed step created, so the retry starts clean. Only paths the step declared in `writes`,
    only inside the project, only well-known artifact names, never .git or .env. Returns what was removed."""
    removed = []
    for rel in step.writes or []:
        target = Path(root) / step.cwd / rel
        name = target.name
        if name in NEVER_REMOVE or name not in ROLLBACK_NAMES:
            continue
        if target.is_symlink() or not target.exists() or not safety.inside(root, target):
            continue
        if os.path.realpath(target) == os.path.realpath(root):
            continue
        shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink(missing_ok=True)
        removed.append(str(target))
    return removed


# ---- ports
def port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick_free_port(after: int = 0, taken: set[int] | None = None) -> int:
    """First free port above `after` (or any free port)."""
    taken = taken or set()
    if after:
        for p in range(after + 1, min(after + 200, 65535)):
            if p not in taken and port_free(p):
                return p
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---- containers (tier 2)
IMAGES = {"python": "python:3.12-slim", "uv": "python:3.12-slim", "node": "node:22-slim", "npm": "node:22-slim",
          "pnpm": "node:22-slim", "bun": "oven/bun:slim", "rust": "rust:slim", "go": "golang:1.23",
          "dotnet": "mcr.microsoft.com/dotnet/sdk:8.0", "java": "eclipse-temurin:21", "make": "gcc:14"}


def container_runtime(which=shutil.which) -> str | None:
    """docker or podman, whichever is installed (podman first: rootless by default)."""
    for name in ("podman", "docker"):
        if which(name):
            return name
    return None


def container_state(runtime: str, run=subprocess.run) -> tuple[bool, str]:
    """Can this user talk to the container engine? Says what to do when not. Read-only."""
    try:
        p = run([runtime, "info"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"{runtime} did not answer: {e}"
    if p.returncode == 0:
        return True, "ready"
    err = (p.stderr or "").lower()
    if "permission denied" in err:
        return False, f"{runtime} needs your user in the docker group, or use podman (rootless)."
    if "cannot connect" in err or "is the docker daemon running" in err:
        return False, f"{runtime} is installed but not running; starting it needs admin approval."
    return False, (p.stderr or "container engine unavailable").strip()[-160:]


def container_argv(step: Step, root, image: str = "", runtime: str = "docker", publish: list[int] | None = None,
                   uid: int | None = None, gid: int | None = None) -> list[str]:
    """Wrap a step's argv in a locked-down `run`: project mounted, no extra capabilities, no privilege gain,
    non-root user. Install steps get network, run steps get none unless a port is published."""
    if step.shell:
        inner = ["/bin/sh", "-c", step.shell]
    else:
        inner = list(step.argv)
    tool = os.path.basename(inner[0]).split("-")[0].split(".")[0] if inner else ""
    img = image or IMAGES.get(tool, "debian:stable-slim")
    uid = os.getuid() if uid is None and not WIN else (uid if uid is not None else 1000)
    gid = os.getgid() if gid is None and not WIN else (gid if gid is not None else 1000)
    work = str((Path(root) / step.cwd).resolve())
    out = [runtime, "run", "--rm", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "--user", f"{uid}:{gid}", "-v", f"{Path(root).resolve()}:/work", "-w", "/work" + _rel(root, work),
           "-e", "HOME=/work/.nimbus/home"]
    if runtime == "podman":
        out += ["--userns", "keep-id"]
    if publish:
        for p in publish:
            out += ["-p", f"127.0.0.1:{p}:{p}"]
    elif not step.network:
        out += ["--network", "none"]
    for k, v in sorted(step.env.items()):
        out += ["-e", f"{k}={v}"]
    return out + [img] + inner


def _rel(root, work) -> str:
    rel = os.path.relpath(work, str(Path(root).resolve()))
    return "" if rel == "." else "/" + rel.replace(os.sep, "/")


def compose_argv(slug: str, root, override: str | None = None, runtime: str = "docker") -> list[str]:
    """`docker compose -p nimbus-<slug> up -d` (a plan card line, never restart-always unless the user ticked it)."""
    cmd = [runtime, "compose", "-p", f"nimbus-{slug}"]
    for f in _compose_files(root):
        cmd += ["-f", f]
    if override:
        cmd += ["-f", override]
    return cmd + ["up", "-d", "--build"]


def _compose_files(root) -> list[str]:
    for name in ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"):
        if (Path(root) / name).is_file():
            return [name]
    return []


def compose_override(services: list[str], restart: bool = False) -> str:
    """Override file text: drops capabilities and blocks privilege gain on each service. Written to app data."""
    lines = ["services:"]
    for name in services:
        lines += [f"  {name}:", "    cap_drop: [ALL]", "    security_opt: [no-new-privileges:true]"]
        if restart:
            lines.append("    restart: unless-stopped")
    return "\n".join(lines) + "\n"
