"""Keeps an installed Nimbus up to date with the GitHub repository.

An installed copy (made by windows/setup or windows/get.ps1) has a `.version` file holding the commit it came from.
Every hour the daemon asks GitHub for the newest commit on the branch; when it differs, the new files are
downloaded and copied over the old ones, packages are synced if the package list changed, and the daemon restarts
when it is idle (the bar host restarts it; Quickshell reloads changed QML by itself, the Windows bar restarts itself).

A git checkout (a developer's) is left alone unless the config says "auto_update": true; then it only fast-forwards
a clean checkout of the branch, so local work is never touched. "auto_update": false turns updating off everywhere.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = "Nicolaslahri/Nimbus"
BRANCH = "main"
VERSION_FILE = ROOT / ".version"
MANIFEST = ROOT / ".files"      # files the last update wrote, so files deleted upstream can be deleted here
KEEP = ("windows/fonts/",)      # downloaded at install time, not in the repository
SKIP = ("docs/", "design/", ".github/")  # web page images and build files: not needed by an installed copy
UA = {"User-Agent": "nimbus-updater"}


def version() -> str:
    try:
        return VERSION_FILE.read_text("utf-8").strip()
    except OSError:
        return ""


def mode(cfg: dict) -> str:
    """'copy' (installed), 'git' (a checkout that opted in) or '' (no updating)."""
    setting = cfg.get("auto_update")
    if setting is False:
        return ""
    if (ROOT / ".git").exists():
        return "git" if setting is True else ""
    return "copy" if version() else ""


def latest(repo: str = REPO, branch: str = BRANCH) -> str:
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/commits/{branch}",
                                 headers={**UA, "Accept": "application/vnd.github.sha"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode().strip()


def _sha(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def _sync_packages() -> None:
    """Windows: install what windows/requirements*.txt now lists into the venv the installer made."""
    if os.name != "nt":
        return
    data = Path(os.environ.get("LOCALAPPDATA", "")) / "nimbus"
    uv, py = data / "uv" / "uv.exe", data / "venv" / "Scripts" / "python.exe"
    if not (uv.exists() and py.exists()):
        return
    files = [ROOT / "windows" / "requirements.txt"]
    voice = subprocess.run([str(py), "-c", "import faster_whisper"], capture_output=True).returncode == 0
    if voice:
        files.append(ROOT / "windows" / "requirements-voice.txt")
    for f in files:
        if f.exists():
            subprocess.run([str(uv), "pip", "install", "--python", str(py), "-r", str(f)],
                           capture_output=True, timeout=1800, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _config_path() -> Path:
    """Where the daemon keeps config.json: %APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus elsewhere."""
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "nimbus" / "config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "nimbus" / "config.json"


def _replace(src: Path, dst: Path, tries: int = 6) -> None:
    """os.replace, retried: on Windows an antivirus scan or a running reader can hold the target for a moment."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.25 * (i + 1))


def _apply_copy(sha: str, repo: str) -> None:
    req = urllib.request.Request(f"https://codeload.github.com/{repo}/zip/{sha}", headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        blob = r.read()
    reqs_before = {p: _sha(ROOT / p) for p in ("windows/requirements.txt", "windows/requirements-voice.txt")}
    old = {x.strip() for x in MANIFEST.read_text("utf-8", "replace").splitlines()} if MANIFEST.exists() else set()
    new: set[str] = set()
    with zipfile.ZipFile(io.BytesIO(blob)) as z, tempfile.TemporaryDirectory() as tmp:
        z.extractall(tmp)
        top = next(Path(tmp).iterdir())  # <repo>-<sha>/
        for src in top.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(top).as_posix()
            if rel.startswith(KEEP + SKIP):
                continue
            dst = ROOT / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst.with_name(dst.name + ".new")
            shutil.copyfile(src, tmp_dst)
            _replace(tmp_dst, dst)  # atomic per file: a running reader sees the old or the new file, never half
            new.add(rel)
    for rel in old - new:  # deleted upstream
        if rel and not rel.startswith(KEEP):
            try:
                (ROOT / rel).unlink()
            except OSError:
                pass
    MANIFEST.write_text("\n".join(sorted(new)), "utf-8")
    VERSION_FILE.write_text(sha + "\n", "utf-8")  # last: a half-applied update is retried, not mistaken for done
    if any(_sha(ROOT / p) != h for p, h in reqs_before.items()):
        _sync_packages()


def _apply_git(branch: str) -> bool:
    g = ["git", "-C", str(ROOT)]
    if subprocess.run(g + ["status", "--porcelain"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip():
        return False  # local changes: never touch them
    if subprocess.run(g + ["rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip() != branch:
        return False
    before = subprocess.run(g + ["rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip()
    subprocess.run(g + ["pull", "--ff-only", "--quiet"], capture_output=True, timeout=120)
    return subprocess.run(g + ["rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout.strip() != before


def check_and_apply(cfg: dict) -> str:
    """Update if there is something newer. Returns the new short version, or '' when nothing changed."""
    m = mode(cfg)
    repo, branch = cfg.get("update_repo", REPO), cfg.get("update_branch", BRANCH)
    if m == "git":
        return "git" if _apply_git(branch) else ""
    if m != "copy":
        return ""
    sha = latest(repo, branch)
    if not sha or sha == version():
        return ""
    _apply_copy(sha, repo)
    return sha[:7]


if __name__ == "__main__":  # python updater.py [--check]
    cfg = {}
    try:
        cfg = json.loads(_config_path().read_text("utf-8-sig"))
    except (OSError, ValueError):
        pass
    if "--check" in sys.argv:
        print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "| latest:", latest()[:7])
    else:
        print(check_and_apply(cfg) or "up to date")
