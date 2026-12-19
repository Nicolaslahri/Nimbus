"""System packages a stack needs, by logical name, mapped per distro family and to winget ids on Windows.

`system_steps()` turns a set of logical names into elevated install Steps for THIS host, skipping what is already
there. Nothing here runs a command. Steps are Tier.SYSTEM + needs_elevation: the pipeline never hands them to the
runner, it shows the exact command and goes through the elevation handoff (pkexec / UAC / user runs it)."""
from __future__ import annotations

import re

from .host import Host
from .model import Check, Stage, Step, Tier

NONE = None
# logical -> {family: [packages], "win": [(winget id, extra args)], "tool": binary that proves it's there}
_VS = ("Microsoft.VisualStudio.2022.BuildTools",
       ["--override", "--wait --quiet --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"])
DEPS: dict[str, dict] = {
    "toolchain": {"arch": ["base-devel"], "debian": ["build-essential"], "rhel": ["gcc", "gcc-c++", "make"],
                  "suse": ["gcc", "gcc-c++", "make"], "alpine": ["build-base"], "win": [_VS], "tool": "cc", "tool_win": "cl",
                  "note": "C/C++ compiler and linker"},
    "git": {"arch": ["git"], "debian": ["git"], "rhel": ["git"], "suse": ["git"], "alpine": ["git"], "win": [("Git.Git", [])], "tool": "git"},
    "make": {"arch": ["make"], "debian": ["make"], "rhel": ["make"], "suse": ["make"], "alpine": ["make"],
             "win": [("GnuWin32.Make", [])], "tool": "make"},
    "cmake": {"arch": ["cmake"], "debian": ["cmake"], "rhel": ["cmake"], "suse": ["cmake"], "alpine": ["cmake"],
              "win": [("Kitware.CMake", [])], "tool": "cmake"},
    "ninja": {"arch": ["ninja"], "debian": ["ninja-build"], "rhel": ["ninja-build"], "suse": ["ninja"], "alpine": ["samurai"],
              "win": [("Ninja-build.Ninja", [])], "tool": "ninja"},
    "meson": {"arch": ["meson"], "debian": ["meson"], "rhel": ["meson"], "suse": ["meson"], "alpine": ["meson"],
              "win": [("mesonbuild.meson", [])], "tool": "meson"},
    "autotools": {"arch": ["autoconf", "automake", "libtool"], "debian": ["autoconf", "automake", "libtool"],
                  "rhel": ["autoconf", "automake", "libtool"], "suse": ["autoconf", "automake", "libtool"],
                  "alpine": ["autoconf", "automake", "libtool"], "win": NONE, "tool": "autoreconf"},
    "pkgconf": {"arch": ["pkgconf"], "debian": ["pkg-config"], "rhel": ["pkgconf-pkg-config"], "suse": ["pkg-config"],
                "alpine": ["pkgconf"], "win": NONE, "tool": "pkg-config"},
    "python": {"arch": ["python"], "debian": ["python3"], "rhel": ["python3"], "suse": ["python3"], "alpine": ["python3"],
               "win": [("Python.Python.3.12", [])], "tool": "python3", "tool_win": "python"},
    "python-venv": {"arch": NONE, "debian": ["python3-venv"], "rhel": NONE, "suse": NONE, "alpine": NONE, "win": NONE},
    "python-dev": {"arch": NONE, "debian": ["python3-dev"], "rhel": ["python3-devel"], "suse": ["python3-devel"],
                   "alpine": ["python3-dev"], "win": NONE},
    "uv": {"arch": ["uv"], "debian": NONE, "rhel": ["uv"], "suse": NONE, "alpine": ["uv"], "win": [("astral-sh.uv", [])], "tool": "uv"},
    "nodejs": {"arch": ["nodejs", "npm"], "debian": ["nodejs", "npm"], "rhel": ["nodejs", "npm"], "suse": ["nodejs-default", "npm-default"],
               "alpine": ["nodejs", "npm"], "win": [("OpenJS.NodeJS.LTS", [])], "tool": "node"},
    "go": {"arch": ["go"], "debian": ["golang-go"], "rhel": ["golang"], "suse": ["go"], "alpine": ["go"],
           "win": [("GoLang.Go", [])], "tool": "go"},
    "rustup": {"arch": ["rustup"], "debian": ["rustup"], "rhel": ["rustup"], "suse": ["rustup"], "alpine": ["rustup"],
               "win": [("Rustlang.Rustup", [])], "tool": "rustup"},
    "docker": {"arch": ["docker", "docker-compose"], "debian": ["docker.io", "docker-compose-v2"], "rhel": ["docker", "docker-compose"],
               "suse": ["docker", "docker-compose"], "alpine": ["docker", "docker-cli-compose"],
               "win": [("Docker.DockerDesktop", [])], "tool": "docker"},
    "podman": {"arch": ["podman"], "debian": ["podman"], "rhel": ["podman"], "suse": ["podman"], "alpine": ["podman"],
               "win": [("RedHat.Podman", [])], "tool": "podman"},
    "flatpak": {"arch": ["flatpak"], "debian": ["flatpak"], "rhel": ["flatpak"], "suse": ["flatpak"], "alpine": ["flatpak"], "win": NONE, "tool": "flatpak"},
    "flatpak-builder": {"arch": ["flatpak-builder"], "debian": ["flatpak-builder"], "rhel": ["flatpak-builder"], "suse": ["flatpak-builder"],
                        "alpine": ["flatpak-builder"], "win": NONE, "tool": "flatpak-builder"},
    "just": {"arch": ["just"], "debian": ["just"], "rhel": ["just"], "suse": ["just"], "alpine": ["just"], "win": [("Casey.Just", [])], "tool": "just"},
    "task": {"arch": ["go-task"], "debian": NONE, "rhel": NONE, "suse": NONE, "alpine": ["go-task"], "win": [("Task.Task", [])], "tool": "task"},
    "maven": {"arch": ["maven"], "debian": ["maven"], "rhel": ["maven"], "suse": ["maven"], "alpine": ["maven"], "win": [("Apache.Maven", [])], "tool": "mvn"},
    "gradle": {"arch": ["gradle"], "debian": ["gradle"], "rhel": ["gradle"], "suse": ["gradle"], "alpine": ["gradle"], "win": [("Gradle.Gradle", [])], "tool": "gradle"},
    "ffmpeg": {"arch": ["ffmpeg"], "debian": ["ffmpeg"], "rhel": ["ffmpeg-free"], "suse": ["ffmpeg"], "alpine": ["ffmpeg"],
               "win": [("Gyan.FFmpeg", [])], "tool": "ffmpeg"},
    # libraries (development headers); Windows rarely needs these, wheels and vcpkg-free builds cover it
    "openssl-dev": {"arch": ["openssl"], "debian": ["libssl-dev"], "rhel": ["openssl-devel"], "suse": ["libopenssl-devel"], "alpine": ["openssl-dev"], "win": NONE},
    "libffi-dev": {"arch": ["libffi"], "debian": ["libffi-dev"], "rhel": ["libffi-devel"], "suse": ["libffi-devel"], "alpine": ["libffi-dev"], "win": NONE},
    "zlib-dev": {"arch": ["zlib"], "debian": ["zlib1g-dev"], "rhel": ["zlib-devel"], "suse": ["zlib-devel"], "alpine": ["zlib-dev"], "win": NONE},
    "sqlite-dev": {"arch": ["sqlite"], "debian": ["libsqlite3-dev"], "rhel": ["sqlite-devel"], "suse": ["sqlite3-devel"], "alpine": ["sqlite-dev"], "win": NONE},
    "curl-dev": {"arch": ["curl"], "debian": ["libcurl4-openssl-dev"], "rhel": ["libcurl-devel"], "suse": ["libcurl-devel"], "alpine": ["curl-dev"], "win": NONE},
    "libpq-dev": {"arch": ["postgresql-libs"], "debian": ["libpq-dev"], "rhel": ["libpq-devel"], "suse": ["postgresql-devel"], "alpine": ["postgresql-dev"], "win": NONE},
    "mysql-dev": {"arch": ["mariadb-libs"], "debian": ["libmariadb-dev"], "rhel": ["mariadb-connector-c-devel"], "suse": ["libmariadb-devel"], "alpine": ["mariadb-dev"], "win": NONE},
    "portaudio-dev": {"arch": ["portaudio"], "debian": ["portaudio19-dev"], "rhel": ["portaudio-devel"], "suse": ["portaudio-devel"], "alpine": ["portaudio-dev"], "win": NONE},
    "sndfile-dev": {"arch": ["libsndfile"], "debian": ["libsndfile1"], "rhel": ["libsndfile"], "suse": ["libsndfile1"], "alpine": ["libsndfile"], "win": NONE},
    "unixodbc-dev": {"arch": ["unixodbc"], "debian": ["unixodbc-dev"], "rhel": ["unixODBC-devel"], "suse": ["unixODBC-devel"], "alpine": ["unixodbc-dev"], "win": NONE},
    "ldap-dev": {"arch": ["libldap"], "debian": ["libldap2-dev", "libsasl2-dev"], "rhel": ["openldap-devel"], "suse": ["openldap2-devel"], "alpine": ["openldap-dev"], "win": NONE},
    "cairo-dev": {"arch": ["cairo"], "debian": ["libcairo2-dev"], "rhel": ["cairo-devel"], "suse": ["cairo-devel"], "alpine": ["cairo-dev"], "win": NONE},
    "gobject-dev": {"arch": ["gobject-introspection"], "debian": ["libgirepository1.0-dev"], "rhel": ["gobject-introspection-devel"], "suse": ["gobject-introspection-devel"], "alpine": ["gobject-introspection-dev"], "win": NONE},
    "gtk3-dev": {"arch": ["gtk3"], "debian": ["libgtk-3-dev"], "rhel": ["gtk3-devel"], "suse": ["gtk3-devel"], "alpine": ["gtk+3.0-dev"], "win": NONE},
    "sdl2-dev": {"arch": ["sdl2"], "debian": ["libsdl2-dev"], "rhel": ["SDL2-devel"], "suse": ["SDL2-devel"], "alpine": ["sdl2-dev"], "win": NONE},
    "glfw-dev": {"arch": ["glfw"], "debian": ["libglfw3-dev"], "rhel": ["glfw-devel"], "suse": ["glfw-devel"], "alpine": ["glfw-dev"], "win": NONE},
    "opengl-dev": {"arch": ["mesa", "glu"], "debian": ["libgl1-mesa-dev", "libglu1-mesa-dev"], "rhel": ["mesa-libGL-devel", "mesa-libGLU-devel"], "suse": ["Mesa-libGL-devel", "glu-devel"], "alpine": ["mesa-dev", "glu-dev"], "win": NONE},
    "vulkan-dev": {"arch": ["vulkan-headers", "vulkan-icd-loader", "shaderc"], "debian": ["libvulkan-dev", "glslc"], "rhel": ["vulkan-headers", "vulkan-loader-devel", "glslc"], "suse": ["vulkan-devel", "shaderc"], "alpine": ["vulkan-headers", "vulkan-loader-dev", "shaderc"], "win": NONE},
    "x11-dev": {"arch": ["libx11", "libxext"], "debian": ["libx11-dev", "libxext-dev"], "rhel": ["libX11-devel", "libXext-devel"], "suse": ["libX11-devel", "libXext-devel"], "alpine": ["libx11-dev", "libxext-dev"], "win": NONE},
    "png-dev": {"arch": ["libpng"], "debian": ["libpng-dev"], "rhel": ["libpng-devel"], "suse": ["libpng16-devel"], "alpine": ["libpng-dev"], "win": NONE},
    "jpeg-dev": {"arch": ["libjpeg-turbo"], "debian": ["libjpeg-dev"], "rhel": ["libjpeg-turbo-devel"], "suse": ["libjpeg8-devel"], "alpine": ["libjpeg-turbo-dev"], "win": NONE},
    "boost-dev": {"arch": ["boost"], "debian": ["libboost-all-dev"], "rhel": ["boost-devel"], "suse": ["boost-devel"], "alpine": ["boost-dev"], "win": NONE},
    "qt5-dev": {"arch": ["qt5-base"], "debian": ["qtbase5-dev"], "rhel": ["qt5-qtbase-devel"], "suse": ["libqt5-qtbase-devel"], "alpine": ["qt5-qtbase-dev"], "win": NONE},
    "qt6-dev": {"arch": ["qt6-base"], "debian": ["qt6-base-dev"], "rhel": ["qt6-qtbase-devel"], "suse": ["qt6-base-devel"], "alpine": ["qt6-qtbase-dev"], "win": NONE},
    "opencv-dev": {"arch": ["opencv"], "debian": ["libopencv-dev"], "rhel": ["opencv-devel"], "suse": ["opencv-devel"], "alpine": ["opencv-dev"], "win": NONE},
    "protobuf-dev": {"arch": ["protobuf"], "debian": ["libprotobuf-dev", "protobuf-compiler"], "rhel": ["protobuf-devel", "protobuf-compiler"], "suse": ["protobuf-devel"], "alpine": ["protobuf-dev"], "win": NONE},
    "fmt-dev": {"arch": ["fmt"], "debian": ["libfmt-dev"], "rhel": ["fmt-devel"], "suse": ["fmt-devel"], "alpine": ["fmt-dev"], "win": NONE},
    "spdlog-dev": {"arch": ["spdlog"], "debian": ["libspdlog-dev"], "rhel": ["spdlog-devel"], "suse": ["spdlog-devel"], "alpine": ["spdlog-dev"], "win": NONE},
    # Tauri v2 on Linux (the WebKitGTK stack) and its Windows runtime
    "tauri-libs": {"arch": ["webkit2gtk-4.1", "libappindicator-gtk3", "librsvg", "libsoup3", "patchelf", "xdotool", "file"],
                   "debian": ["libwebkit2gtk-4.1-dev", "libayatana-appindicator3-dev", "librsvg2-dev", "libsoup-3.0-dev", "patchelf", "libxdo-dev", "file"],
                   "rhel": ["webkit2gtk4.1-devel", "libappindicator-gtk3-devel", "librsvg2-devel", "libsoup3-devel", "patchelf", "libxdo-devel", "file"],
                   "suse": ["webkit2gtk3-devel", "libappindicator3-devel", "librsvg-devel", "libsoup-devel", "patchelf", "xdotool", "file"],
                   "alpine": ["webkit2gtk-4.1-dev", "libappindicator-dev", "librsvg-dev", "libsoup3-dev", "patchelf", "xdotool", "file"],
                   "win": [("Microsoft.EdgeWebView2Runtime", [])]},
    "electron-libs": {"arch": ["nss", "gtk3", "alsa-lib"], "debian": ["libnss3", "libgtk-3-0", "libgbm1", "libasound2"],
                      "rhel": ["nss", "gtk3", "alsa-lib", "mesa-libgbm"], "suse": ["mozilla-nss", "gtk3", "alsa", "libgbm1"],
                      "alpine": ["nss", "gtk+3.0", "alsa-lib", "mesa-gbm"], "win": NONE},
}

_FAMILIES = ("arch", "debian", "rhel", "suse", "alpine")


def jdk_entry(version: int) -> dict:
    v = str(version)
    return {"arch": [f"jdk{v}-openjdk"], "debian": [f"openjdk-{v}-jdk"], "rhel": [f"java-{v}-openjdk-devel"],
            "suse": [f"java-{v}-openjdk-devel"], "alpine": [f"openjdk{v}-jdk" if v != "8" else "openjdk8"],
            "win": [(f"EclipseAdoptium.Temurin.{v}.JDK", [])], "tool": "javac"}


def dotnet_entry(version: int) -> dict:
    v = str(version)
    return {"arch": [f"dotnet-sdk-{v}.0" if version != 8 else "dotnet-sdk-8.0"], "debian": [f"dotnet-sdk-{v}.0"],
            "rhel": [f"dotnet-sdk-{v}.0"], "suse": [f"dotnet-sdk-{v}.0"], "alpine": [f"dotnet{v}-sdk"],
            "win": [(f"Microsoft.DotNet.SDK.{v}", [])], "tool": "dotnet"}


def entry(name: str) -> dict | None:
    if name in DEPS:
        return DEPS[name]
    m = re.fullmatch(r"jdk-(\d+)", name)
    if m:
        return jdk_entry(int(m.group(1)))
    m = re.fullmatch(r"dotnet-(\d+)", name)
    if m:
        return dotnet_entry(int(m.group(1)))
    return None


# Python packages that usually have no wheel on some platforms and need system headers to build from source
PY_NEEDS = {
    "psycopg2": ["toolchain", "libpq-dev", "python-dev"], "mysqlclient": ["toolchain", "mysql-dev", "pkgconf", "python-dev"],
    "dlib": ["toolchain", "cmake", "python-dev"], "pyaudio": ["toolchain", "portaudio-dev", "python-dev"],
    "pygobject": ["toolchain", "gobject-dev", "cairo-dev", "pkgconf", "python-dev"], "pycairo": ["toolchain", "cairo-dev", "pkgconf", "python-dev"],
    "pyodbc": ["toolchain", "unixodbc-dev", "python-dev"], "python-ldap": ["toolchain", "ldap-dev", "python-dev"],
    "soundfile": ["sndfile-dev"], "pygame": ["sdl2-dev"], "pyqt5": [], "wxpython": ["toolchain", "gtk3-dev"],
}
# CMake find_package(X) / pkg_check_modules(X) names -> logical deps
CMAKE_NEEDS = {
    "openssl": "openssl-dev", "zlib": "zlib-dev", "curl": "curl-dev", "sdl2": "sdl2-dev", "glfw3": "glfw-dev", "glfw": "glfw-dev",
    "opengl": "opengl-dev", "glut": "opengl-dev", "glew": "opengl-dev", "vulkan": "vulkan-dev", "x11": "x11-dev", "png": "png-dev",
    "jpeg": "jpeg-dev", "boost": "boost-dev", "qt5": "qt5-dev", "qt6": "qt6-dev", "gtk3": "gtk3-dev", "gtk+-3.0": "gtk3-dev",
    "opencv": "opencv-dev", "opencv4": "opencv-dev", "protobuf": "protobuf-dev", "sqlite3": "sqlite-dev", "fmt": "fmt-dev",
    "spdlog": "spdlog-dev", "libffi": "libffi-dev",
}
# command that was "not found" in a log -> logical dep (used by the repair step)
TOOL_TO_DEP = {"cc": "toolchain", "gcc": "toolchain", "g++": "toolchain", "c++": "toolchain", "make": "make", "cmake": "cmake",
               "ninja": "ninja", "meson": "meson", "pkg-config": "pkgconf", "autoreconf": "autotools", "node": "nodejs", "npm": "nodejs",
               "go": "go", "cargo": "rustup", "rustc": "rustup", "rustup": "rustup", "git": "git", "docker": "docker", "podman": "podman",
               "uv": "uv", "python3": "python", "python": "python", "ffmpeg": "ffmpeg", "mvn": "maven", "gradle": "gradle", "javac": "jdk-21",
               "java": "jdk-21", "dotnet": "dotnet-8", "flatpak": "flatpak", "flatpak-builder": "flatpak-builder", "just": "just"}


def _install_argv(host: Host, pkgs: list[str]) -> tuple[list[str], str | None]:
    """(argv, shell) for installing packages with this host's manager."""
    m = host.pkg
    if m == "pacman":
        return ["pacman", "-S", "--needed", "--noconfirm"] + pkgs, None
    if m == "apt":
        return ["apt-get", "install", "-y"] + pkgs, None  # a plain command: an admin step can never be a shell line
    if m == "dnf":
        return ["dnf", "install", "-y"] + pkgs, None
    if m == "zypper":
        return ["zypper", "--non-interactive", "install"] + pkgs, None
    if m == "apk":
        return ["apk", "add"] + pkgs, None
    return [], None


def _verify_pkg(host: Host, pkg: str) -> Check:
    argv = {"pacman": ["pacman", "-Q", pkg], "apt": ["dpkg", "-s", pkg], "dnf": ["rpm", "-q", pkg], "zypper": ["rpm", "-q", pkg],
            "apk": ["apk", "info", "-e", pkg]}.get(host.pkg, [])
    return Check("cmd", {"argv": argv}, 30) if argv else Check("cmd", {"argv": []}, 30)


def tool_present(host: Host, e: dict) -> bool:
    t = e.get("tool_win") if host.win and e.get("tool_win") else e.get("tool")
    return bool(t) and host.has(t)


def system_steps(names, host: Host, why: str = "") -> tuple[list[Step], list[str], list[str]]:
    """-> (steps, warnings, missing). `missing` names logical deps this PC cannot get from its package manager."""
    steps: list[Step] = []
    warns: list[str] = []
    missing: list[str] = []
    pkgs: list[str] = []
    seen: set[str] = set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        e = entry(name)
        if e is None:
            missing.append(name)
            continue
        if tool_present(host, e):
            continue
        if host.win:
            items = e.get("win")
            if not items:
                continue  # nothing to install on Windows for libs
            for pid, extra in items:
                steps.append(Step(
                    id=f"sys-{re.sub(r'[^a-z0-9]+', '-', pid.lower())}", stage=Stage.INSTALL, title=f"Install {pid} (winget)",
                    argv=["winget", "install", "--id", pid, "-e", "--source", "winget", "--accept-package-agreements",
                          "--accept-source-agreements"] + extra, tier=Tier.SYSTEM, needs_elevation=True, timeout_s=1800,
                    writes=["system"], source="detector",
                    verify=Check("cmd", {"argv": ["winget", "list", "--id", pid, "-e"]}, 60)))
            continue
        fam = host.family
        if fam not in _FAMILIES or not host.pkg:
            missing.append(name)
            continue
        want = e.get(fam)
        if want is None:
            missing.append(name)
            continue
        pkgs += [p for p in want if p not in pkgs and not host.pkg_installed(p)]
    if pkgs and not host.win:
        argv, shell = _install_argv(host, pkgs)
        if host.pkg == "apt":  # its own step, so each admin step stays one plain command
            steps.append(Step(id="sys-apt-update", stage=Stage.INSTALL, title="Refresh the apt package lists", argv=["apt-get", "update"],
                              tier=Tier.SYSTEM, needs_elevation=True, timeout_s=600, writes=["system"], source="detector"))
        steps.append(Step(
            id=f"sys-{host.pkg}", stage=Stage.INSTALL, title=f"Install system packages ({host.pkg}): {', '.join(pkgs)}",
            argv=argv, shell=shell, tier=Tier.SYSTEM, needs_elevation=True, timeout_s=1800, writes=["system"], source="detector",
            verify=_verify_pkg(host, pkgs[0])))
    if missing:
        warns.append("Not available from this PC's package manager: " + ", ".join(sorted(set(missing))) +
                     ". Install them yourself if a step fails" + (f" ({why})." if why else "."))
    return steps, warns, missing
