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
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

import win_store

ROOT = Path(__file__).resolve().parent
REPO = "Nicolaslahri/Nimbus"
BRANCH = "main"
VERSION_FILE = ROOT / ".version"
MANIFEST = ROOT / ".files"      # files the last update wrote, so files deleted upstream can be deleted here
KEEP = ("windows/fonts/",)      # downloaded at install time, not in the repository
SKIP = ("docs/", "design/", ".github/")  # web page images and build files: not needed by an installed copy
UA = {"User-Agent": "nimbus-updater"}
WIN = os.name == "nt"
BACKUP = ".update-backup"      # originals of the files an update is replacing; restored if it fails half way


def version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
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


def _sync_packages() -> bool:
    """Windows: install what windows/requirements*.txt now lists into the venv the installer made.
    False when pip failed, so the caller can roll the update back instead of running new code on old packages."""
    if not WIN:
        return True
    data = Path(win_store.data_root() or (Path(os.environ.get("LOCALAPPDATA", "")) / "nimbus"))
    uv, py = data / "uv" / "uv.exe", data / "venv" / "Scripts" / "python.exe"
    if not (uv.exists() and py.exists()):
        return True
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    files = [ROOT / "windows" / "requirements.txt"]
    voice = subprocess.run([str(py), "-c", "import faster_whisper"], capture_output=True, creationflags=flags).returncode == 0
    if voice:
        files.append(ROOT / "windows" / "requirements-voice.txt")
    for f in files:
        if f.exists():
            try:
                r = subprocess.run([str(uv), "pip", "install", "--python", str(py), "-r", str(f)],
                                   capture_output=True, timeout=1800, creationflags=flags)
            except (OSError, subprocess.TimeoutExpired):
                return False
            if r.returncode != 0:
                return False
    return True


def _writable(p: Path) -> None:
    try:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _replace(src: Path, dst: Path, tries: int = 6) -> None:
    """os.replace that copes with Windows: a file that is open (antivirus, indexer, a running Python) or read-only
    refuses to be overwritten. Retry a few times; as a last resort move the old file aside (a loaded DLL or exe
    can be renamed even when it cannot be overwritten) and put the new one in its place."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not WIN:
                raise
            if i == 0:
                _writable(dst)
            time.sleep(0.2 * (i + 1))
    aside = dst.with_name(dst.name + ".old")
    try:
        aside.unlink()
    except OSError:
        pass
    os.replace(dst, aside)  # may raise: the caller rolls back
    os.replace(src, dst)


def _write_text(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".new")
    tmp.write_text(text, encoding="utf-8")
    _replace(tmp, p)


def _manifest_files() -> set[str]:
    try:
        return {x for x in MANIFEST.read_text(encoding="utf-8").split("\n") if x}
    except (OSError, ValueError):  # ValueError: a manifest an older build wrote in the Windows ANSI code page
        return set()


def _restore(backup: Path) -> None:
    """Put every file saved in the backup folder back, then delete it. Also repairs an update that was killed
    half way (power cut, daemon killed): the next run finds the folder and undoes the half-done swap."""
    for src in sorted(backup.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(backup).as_posix()
        if rel == ".created":
            continue
        dst = ROOT / rel
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".new")
            shutil.copyfile(src, tmp)
            _replace(tmp, dst)
        except OSError:
            pass
    try:  # files the failed update created that did not exist before
        for rel in (backup / ".created").read_text(encoding="utf-8").split("\n"):
            if rel:
                try:
                    (ROOT / rel).unlink()
                except OSError:
                    pass
    except OSError:
        pass
    shutil.rmtree(backup, ignore_errors=True)


def _cleanup() -> None:
    """Undo a half-finished earlier update and remove leftovers (.new staging files, .old files moved aside)."""
    backup = ROOT / BACKUP
    if backup.exists():
        _restore(backup)
    for rel in _manifest_files():
        for suffix in (".old", ".new"):
            try:
                (ROOT / (rel + suffix)).unlink()
            except OSError:
                pass


def _check_python(path: Path) -> None:
    """A downloaded .py file that does not even compile (truncated download, bad commit) must never go live."""
    if path.suffix == ".py":
        compile(path.read_bytes(), str(path), "exec")


def _config_path() -> Path:
    """Where the daemon keeps config.json: %APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus elsewhere."""
    if win_store.data_root() or os.environ.get("NIMBUS_CONFIG", "").strip():
        return Path(win_store.config_dir()) / "config.json"
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "nimbus" / "config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "nimbus" / "config.json"


def _apply_copy(sha: str, repo: str) -> None:
    """Download the commit and swap it in. Two phases so a failure never leaves a mix of old and new:
    1. everything is downloaded, unpacked and checked in a temp folder (nothing live is touched);
    2. each file is copied next to its target and moved over it; originals are saved first, and any failure
       (a locked file, a failed package install) puts them all back and re-raises, leaving .version unchanged."""
    _cleanup()
    req = urllib.request.Request(f"https://codeload.github.com/{repo}/zip/{sha}", headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        blob = r.read()
    reqs_before = {p: _sha(ROOT / p) for p in ("windows/requirements.txt", "windows/requirements-voice.txt")}
    old = _manifest_files()
    new: set[str] = set()
    backup = ROOT / BACKUP
    created: list[str] = []
    staged: list[tuple[Path, Path, str]] = []
    with zipfile.ZipFile(io.BytesIO(blob)) as z, tempfile.TemporaryDirectory() as tmp:
        if z.testzip() is not None:
            raise OSError("the downloaded update is damaged")
        z.extractall(tmp)
        top = next(Path(tmp).iterdir())  # <repo>-<sha>/
        for src in top.rglob("*"):
            if not src.is_file():
                continue
            rel = src.relative_to(top).as_posix()
            if rel.startswith(KEEP + SKIP):
                continue
            _check_python(src)
            staged.append((src, ROOT / rel, rel))
        try:
            for src, dst, rel in staged:
                existed = dst.exists()
                if existed:
                    (backup / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dst, backup / rel)
                else:
                    created.append(rel)
                    backup.mkdir(exist_ok=True)
                    (backup / ".created").write_text("\n".join(created), encoding="utf-8")
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp_dst = dst.with_name(dst.name + ".new")
                shutil.copyfile(src, tmp_dst)
                _replace(tmp_dst, dst)  # atomic per file: a running reader sees the old or the new file, never half
                new.add(rel)
            if any(_sha(ROOT / p) != h for p, h in reqs_before.items()) and not _sync_packages():
                raise OSError("the new packages could not be installed")
        except BaseException:
            _restore(backup)
            raise
    shutil.rmtree(backup, ignore_errors=True)
    for rel in old - new:  # deleted upstream
        if rel and not rel.startswith(KEEP):
            try:
                (ROOT / rel).unlink()
            except OSError:
                pass
    _write_text(MANIFEST, "\n".join(sorted(new)))
    _write_text(VERSION_FILE, sha + "\n")  # last: until it is written the next check simply tries again


def _apply_git(branch: str) -> bool:
    g = ["git", "-C", str(ROOT)]
    if subprocess.run(g + ["status", "--porcelain"], capture_output=True, text=True).stdout.strip():
        return False  # local changes: never touch them
    if subprocess.run(g + ["rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip() != branch:
        return False
    before = subprocess.run(g + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    subprocess.run(g + ["pull", "--ff-only", "--quiet"], capture_output=True, timeout=120)
    return subprocess.run(g + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip() != before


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
        cfg = json.loads(_config_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    if "--check" in sys.argv:
        print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "| latest:", latest()[:7])
    else:
        print(check_and_apply(cfg) or "up to date")
