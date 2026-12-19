"""Launchers for an installed app: menu entry, command-line shortcut, and a starter script. Also their clean removal.

`create(ctx, plan, rec)` is the `Services.launcher` hook. Per app it writes, under <data>/<slug>/launcher/:
  launch.json      argv, cwd, env (non-secret), kind, port, url
  app_runner.py    stdlib starter (loads <clone>/.env at run time, puts the app's venv on PATH, starts/stops/opens)
  run.sh / run.cmd the wrapper everything else points at
and outside the app folder only:
  Linux    ~/.local/share/applications/nimbus-<slug>.desktop, and for CLI tools ~/.local/bin/<cmd> -> run.sh
  Windows  Start Menu\\Programs\\Nimbus\\<name>.lnk, and for CLI tools %LOCALAPPDATA%\\nimbus\\bin\\<cmd>.cmd
Every file outside the app folder is listed in `rec.paths["launcher_files"]`, and `remove_files` deletes only those."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from . import safety

WIN = sys.platform.startswith("win")
_RUNNER_SRC = Path(__file__).with_name("app_runner.py")


@dataclass
class Paths:
    applications: Path  # .desktop entries (Linux)
    bin: Path  # command-line shortcuts
    start_menu: Path  # Windows Start Menu folder for Nimbus

    @classmethod
    def default(cls, windows: bool | None = None) -> "Paths":
        windows = WIN if windows is None else windows
        home = Path.home()
        if windows:
            appdata = Path(os.environ.get("APPDATA", home / "AppData/Roaming"))
            local = Path(os.environ.get("LOCALAPPDATA", home / "AppData/Local"))
            return cls(local / "nimbus" / "unused", local / "nimbus" / "bin",
                       appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Nimbus")
        data = Path(os.environ.get("XDG_DATA_HOME", home / ".local/share"))
        return cls(data / "applications", home / ".local" / "bin", data / "nimbus" / "unused")


def command_name(name: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-.") or "app"


def _clean(text: str, n: int = 200) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()[:n]


def exec_quote(path: str) -> str:
    """One path as a Desktop Entry Exec argument."""
    p = path.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$").replace("%", "%%")
    return f'"{p}"'


def categories(plan, rec) -> str:
    blob = " ".join([plan.repo.description or "", " ".join(plan.repo.topics or []), rec.name]).lower()
    for words, cat in ((("video", "audio", "music", "media", "podcast"), "AudioVideo;"), (("game", "emulator"), "Game;"),
                       (("chat", "llm", "ai ", "web", "browser", "server", "proxy"), "Network;"),
                       (("editor", "ide", "compiler", "debug", "devtool", "code"), "Development;")):
        if any(w in blob for w in words):
            return cat
    return "ConsoleOnly;Utility;" if rec.launch.kind == "cli" else "Utility;"


def find_icon(clone, dest_dir: Path, windows: bool = False) -> str:
    """Copy a repo icon into the launcher folder; '' when none usable. Linux wants png/svg, Windows shortcuts ico."""
    clone = Path(clone)
    exts = (".ico",) if windows else (".png", ".svg", ".xpm")
    names = ("icon", "logo", "favicon", "app-icon", "appicon")
    dirs = [clone] + [clone / d for d in ("assets", "static", "public", "images", "img", "resources", "res", "icons", "docs")]
    for d in dirs:
        for n in names:
            for ext in exts:
                p = d / (n + ext)
                try:
                    if p.is_file() and not p.is_symlink() and safety.inside(clone, p) and p.stat().st_size <= 2_000_000:
                        dest_dir.mkdir(parents=True, exist_ok=True)
                        out = dest_dir / ("icon" + ext)
                        shutil.copyfile(p, out)
                        return str(out)
                except OSError:
                    continue
    return ""


class Launcher:
    def __init__(self, paths: Paths | None = None, windows: bool | None = None, which=shutil.which, run=None,
                 opener=None, open_browser: bool = True, python: str | None = None):
        self.windows = WIN if windows is None else windows
        self.paths = paths or Paths.default(self.windows)
        self.which = which
        self.run = run or (lambda argv, **kw: subprocess.run(argv, capture_output=True, text=True, timeout=30,
                                                            stdin=subprocess.DEVNULL, **kw))
        self.opener = opener
        self.open_browser = open_browser
        self.python = python or sys.executable or "python3"

    # ---- the hook
    def create(self, ctx, plan, rec) -> list[str]:
        say = lambda t: ctx.step(log=t)  # noqa: E731
        app = Path(rec.paths.get("data") or ctx.app_dir)
        clone = Path(rec.paths["clone"])
        ldir = app / "launcher"
        ldir.mkdir(parents=True, exist_ok=True)
        launch = rec.launch
        spec = {"slug": rec.slug, "name": rec.name, "clone": str(clone), "data": str(app), "argv": list(launch.argv),
                "cwd": launch.cwd, "env": dict(launch.env or {}), "kind": launch.kind, "port": launch.port, "url": launch.url}
        (ldir / "launch.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
        shutil.copyfile(_RUNNER_SRC, ldir / "app_runner.py")
        files: list[str] = []
        if not launch.argv:
            say("launcher: this app has no start command, so no menu entry was made")
            return files
        script = self._wrapper(ldir)
        files.append(str(script))
        icon = find_icon(clone, ldir, self.windows)
        if self.windows:
            files += self._windows(rec, plan, script, icon, say)
        else:
            files += self._linux(rec, plan, script, icon, say)
        if launch.kind == "cli":
            files += self._cli_link(rec, script, say)
        self._maybe_open(ctx, rec)
        return files

    __call__ = create

    # ---- wrapper
    def _wrapper(self, ldir: Path) -> Path:
        runner = ldir / "app_runner.py"
        if self.windows:
            out = ldir / "run.cmd"
            out.write_text('@echo off\r\nset "PY=%s"\r\nif not exist "%%PY%%" set "PY=python"\r\n"%%PY%%" "%s" run %%*\r\n'
                           % (self.python, runner), newline="", encoding="utf-8")
            return out
        out = ldir / "run.sh"
        q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"  # noqa: E731
        out.write_text("#!/bin/sh\n# Written by Nimbus. Starts the app through app_runner.py.\n"
                       f"PY={q(self.python)}\n[ -x \"$PY\" ] || PY=$(command -v python3 || command -v python)\n"
                       f"exec \"$PY\" {q(runner)} run \"$@\"\n", encoding="utf-8")
        out.chmod(0o755)
        return out

    # ---- linux
    def _linux(self, rec, plan, script: Path, icon: str, say) -> list[str]:
        apps = self.paths.applications
        apps.mkdir(parents=True, exist_ok=True)
        kind = rec.launch.kind
        generic = {"cli": "utilities-terminal", "server": "applications-internet"}.get(kind, "application-x-executable")
        lines = ["[Desktop Entry]", "Type=Application", "Version=1.0", f"Name={_clean(rec.name, 80)}",
                 f"Comment={_clean(plan.repo.description or ('Installed by Nimbus from ' + rec.repo_url))}",
                 f"Exec={exec_quote(str(script))}", f"Icon={icon or generic}",
                 f"Terminal={'true' if kind == 'cli' else 'false'}", f"Categories={categories(plan, rec)}",
                 "StartupNotify=true", f"X-Nimbus-Slug={rec.slug}"]
        entry = apps / f"nimbus-{rec.slug}.desktop"
        entry.write_text("\n".join(lines) + "\n", encoding="utf-8")
        entry.chmod(0o644)
        for argv in (["desktop-file-validate", str(entry)], ["update-desktop-database", str(apps)]):
            if self.which(argv[0]):
                try:
                    p = self.run(argv)
                    if argv[0] == "desktop-file-validate" and p.returncode != 0:
                        say("launcher: menu entry warning: " + _clean((p.stdout + p.stderr), 120))
                except (OSError, subprocess.SubprocessError):
                    pass
        return [str(entry)]

    # ---- windows
    def _windows(self, rec, plan, script: Path, icon: str, say) -> list[str]:
        menu = self.paths.start_menu
        menu.mkdir(parents=True, exist_ok=True)
        lnk = menu / (re.sub(r'[<>:"/\\|?*]+', " ", rec.name).strip() + ".lnk")
        ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:NIMBUS_LNK);"
              "$s.TargetPath=$env:NIMBUS_TARGET;$s.WorkingDirectory=$env:NIMBUS_CWD;"
              "$s.WindowStyle=7;if($env:NIMBUS_ICON){$s.IconLocation=$env:NIMBUS_ICON};$s.Save()")
        env = dict(os.environ, NIMBUS_LNK=str(lnk), NIMBUS_TARGET=str(script), NIMBUS_CWD=rec.paths["clone"], NIMBUS_ICON=icon)
        try:
            p = self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env)
            if p.returncode != 0:
                say("launcher: could not make the Start Menu shortcut: " + _clean(p.stderr, 120))
                return []
        except (OSError, subprocess.SubprocessError) as e:
            say(f"launcher: could not make the Start Menu shortcut: {e}")
            return []
        return [str(lnk)]

    # ---- command-line shortcut
    def _cli_link(self, rec, script: Path, say) -> list[str]:
        cmd = command_name(rec.name)
        bindir = self.paths.bin
        bindir.mkdir(parents=True, exist_ok=True)
        target = bindir / (cmd + (".cmd" if self.windows else ""))
        mine = False
        if target.is_symlink():
            mine = os.path.realpath(target) == os.path.realpath(script)
        elif target.exists() and self.windows:
            mine = str(script) in target.read_text(errors="replace", encoding="utf-8")
        other = self.which(cmd)
        if (target.exists() or target.is_symlink()) and not mine:
            say(f"launcher: the command '{cmd}' already exists, so I did not add a shortcut for it")
            return []
        if other and not mine and Path(other).resolve() != target.resolve():
            say(f"launcher: '{cmd}' is already a command on this PC ({other}), so I did not shadow it")
            return []
        if self.windows:
            target.write_text(f'@echo off\r\n"{script}" %*\r\n', newline="", encoding="utf-8")
        else:
            if target.is_symlink():
                target.unlink()
            target.symlink_to(script)
        if str(bindir) not in os.environ.get("PATH", "").split(os.pathsep):
            say(f"launcher: add {bindir} to your PATH to type '{cmd}' in a terminal (I did not change PATH)")
        return [str(target)]

    # ---- open the page once, right after a verified setup
    def _maybe_open(self, ctx, rec) -> None:
        launch = rec.launch
        if not (self.open_browser and launch.kind == "server" and launch.url and rec.status == "verified"):
            return
        opener = self.opener
        if opener is None:
            owner = getattr(getattr(ctx, "progress", None), "__self__", None)
            emit = getattr(getattr(owner, "owner", None), "emit", None)  # the job's owner: same path as "open <app>"
            opener = (lambda u: emit("open_url", {"url": u})) if callable(emit) else webbrowser.open
        try:
            opener(launch.url)
        except Exception:  # noqa: BLE001 - never fail a setup because the browser would not open
            pass

    # ---- removal (the uninstall part)
    def allowed_roots(self, rec) -> list[Path]:
        roots = [self.paths.applications, self.paths.bin, self.paths.start_menu]
        if rec.paths.get("data"):
            roots.append(Path(rec.paths["data"]) / "launcher")
        return roots

    def remove_files(self, rec) -> tuple[list[str], list[str]]:
        """Delete the launcher files recorded for this app. Returns (removed, kept). Never recursive, never outside
        the launcher locations, and a symlink only when it points into this app's launcher folder."""
        removed, kept = [], []
        roots = [os.path.realpath(r) for r in self.allowed_roots(rec)]
        ldir = os.path.realpath(Path(rec.paths.get("data", "")) / "launcher")
        for f in rec.paths.get("launcher_files", []):
            p = Path(f)
            real_parent = os.path.realpath(p.parent)
            ok = any(real_parent == r or real_parent.startswith(r + os.sep) for r in roots)
            if ok and p.is_symlink():
                ok = os.path.realpath(p) == ldir or os.path.realpath(p).startswith(ldir + os.sep)
            if not ok or not (p.is_symlink() or p.is_file()):
                kept.append(f)
                continue
            try:
                p.unlink()
                removed.append(f)
            except OSError:
                kept.append(f)
        if self.windows:
            try:
                self.paths.start_menu.rmdir()  # only when empty
            except OSError:
                pass
        elif removed and self.which("update-desktop-database") and self.paths.applications.is_dir():
            try:
                self.run(["update-desktop-database", str(self.paths.applications)])
            except (OSError, subprocess.SubprocessError):
                pass
        return removed, kept


def create(ctx, plan, rec) -> list[str]:
    """Services.launcher with the platform's real locations."""
    return Launcher().create(ctx, plan, rec)


def remove_files(rec) -> tuple[list[str], list[str]]:
    return Launcher().remove_files(rec)
