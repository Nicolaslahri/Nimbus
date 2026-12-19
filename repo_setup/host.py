"""What this PC looks like to the planner: OS, distro and package manager, which tools exist and at what version,
which GPU. Everything that touches the real machine goes through one injectable object so tests can describe any PC."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

WIN = sys.platform.startswith("win")

_FAMILY = {  # distro id -> (family, package manager)
    "arch": ("arch", "pacman"), "cachyos": ("arch", "pacman"), "manjaro": ("arch", "pacman"), "endeavouros": ("arch", "pacman"),
    "debian": ("debian", "apt"), "ubuntu": ("debian", "apt"), "linuxmint": ("debian", "apt"), "pop": ("debian", "apt"),
    "fedora": ("rhel", "dnf"), "rhel": ("rhel", "dnf"), "centos": ("rhel", "dnf"), "rocky": ("rhel", "dnf"), "almalinux": ("rhel", "dnf"),
    "opensuse-tumbleweed": ("suse", "zypper"), "opensuse-leap": ("suse", "zypper"), "opensuse": ("suse", "zypper"), "sles": ("suse", "zypper"),
    "alpine": ("alpine", "apk"),
}
_TOOLS = ("python3", "python", "pip", "uv", "node", "npm", "corepack", "pnpm", "yarn", "bun", "fnm", "mise", "cargo", "rustc",
          "rustup", "go", "gcc", "cc", "make", "cmake", "ninja", "meson", "pkg-config", "git", "docker", "podman", "java", "javac",
          "mvn", "gradle", "dotnet", "flatpak", "flatpak-builder", "nvcc", "nvidia-smi", "just", "task", "autoreconf", "winget",
          "yay", "paru", "ffmpeg", "cl", "msbuild", "conda", "mamba", "micromamba", "npx")
_VERSION_ARGS = {"python3": ["--version"], "python": ["--version"], "node": ["--version"], "go": ["version"], "rustc": ["--version"],
                 "java": ["-version"], "dotnet": ["--version"], "uv": ["--version"], "cmake": ["--version"], "docker": ["--version"]}


@dataclass
class Host:
    os: str = "linux"          # linux | windows | darwin
    distro: str = ""           # arch | debian | ubuntu | fedora | ...
    family: str = ""           # arch | debian | rhel | suse | alpine | "" (windows, mac)
    pkg: str = ""              # pacman | apt | dnf | zypper | apk | winget | brew
    arch: str = "x86_64"
    tools: set = field(default_factory=set)       # names found on PATH
    versions: dict = field(default_factory=dict)  # tool -> "3.14.1" (only the ones we asked)
    gpu: str = "none"          # nvidia | amd | none
    cuda: str = ""             # "12.4" from nvidia-smi
    installed: set | None = None  # package names known installed; None = ask the package manager
    _ask: object = None        # callable(pkg)->bool override (tests / lazy)

    @property
    def win(self) -> bool:
        return self.os == "windows"

    def has(self, tool: str) -> bool:
        return tool in self.tools

    def version(self, tool: str) -> str:
        return self.versions.get(tool, "")

    def pkg_installed(self, name: str) -> bool:
        if self.installed is not None:
            return name in self.installed
        if callable(self._ask):
            return bool(self._ask(name))
        cmd = {"pacman": ["pacman", "-Qq", name], "apt": ["dpkg", "-s", name], "dnf": ["rpm", "-q", name],
               "zypper": ["rpm", "-q", name], "apk": ["apk", "info", "-e", name]}.get(self.pkg)
        if not cmd or not shutil.which(cmd[0]):
            return False
        try:
            return subprocess.run(cmd, capture_output=True, timeout=10, stdin=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


def _os_release(path="/etc/os-release") -> dict:
    out = {}
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"')
    except OSError:
        pass
    return out


def _version_of(tool: str, run) -> str:
    try:
        p = run([tool] + _VERSION_ARGS.get(tool, ["--version"]), capture_output=True, text=True, timeout=8, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"(\d+(?:\.\d+){1,3})", (p.stdout or "") + (p.stderr or ""))
    return m.group(1) if m else ""


def probe(which=shutil.which, run=subprocess.run, platform: str | None = None, os_release=None) -> Host:
    """Look at the real machine. Read-only: version flags and nvidia-smi."""
    plat = platform or sys.platform
    h = Host(os="windows" if plat.startswith("win") else "darwin" if plat == "darwin" else "linux")
    h.arch = os.uname().machine if hasattr(os, "uname") else os.environ.get("PROCESSOR_ARCHITECTURE", "x86_64").lower()
    h.tools = {t for t in _TOOLS if which(t)}
    if h.os == "linux":
        rel = os_release if os_release is not None else _os_release()
        ids = [rel.get("ID", "").lower()] + rel.get("ID_LIKE", "").lower().split()
        for i in ids:
            if i in _FAMILY:
                h.distro = rel.get("ID", "").lower() or i
                h.family, h.pkg = _FAMILY[i]
                break
        else:
            h.distro = rel.get("ID", "").lower()
    elif h.os == "windows":
        h.pkg = "winget" if "winget" in h.tools else ""
    else:
        h.pkg = "brew" if which("brew") else ""
    for t in ("python3", "python", "node", "go", "rustc", "java", "dotnet", "uv", "cmake"):
        if t in h.tools:
            h.versions[t] = _version_of(t, run)
    if "nvidia-smi" in h.tools:
        try:
            out = run(["nvidia-smi"], capture_output=True, text=True, timeout=8, stdin=subprocess.DEVNULL).stdout
            if "NVIDIA" in out:
                h.gpu = "nvidia"
                m = re.search(r"CUDA Version:\s*(\d+\.\d+)", out)
                h.cuda = m.group(1) if m else ""
        except (OSError, subprocess.SubprocessError):
            pass
    if h.gpu == "none" and h.os == "linux" and which("lspci"):
        try:
            out = run(["lspci"], capture_output=True, text=True, timeout=8, stdin=subprocess.DEVNULL).stdout
            if re.search(r"(VGA|3D).*(AMD|ATI|Radeon)", out):
                h.gpu = "amd"
        except (OSError, subprocess.SubprocessError):
            pass
    return h
