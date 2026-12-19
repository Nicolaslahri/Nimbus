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
import re
import shutil
import subprocess
import sys
import tempfile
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
MAX_ZIP = 60 * 1024 * 1024        # the repository is a few MB; refuse anything wildly bigger
MAX_UNPACKED = 250 * 1024 * 1024  # zip-bomb guard
MAX_FILES = 5000
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,100}$")


class UpdateError(Exception):
    pass


def check_inputs(repo: str, branch: str, sha: str = "") -> None:
    """The repo, branch and commit end up in URLs and paths: only plain characters, and a commit is 40 hex digits."""
    if not REPO_RE.match(repo or "") or ".." in repo:
        raise UpdateError(f"bad repository name {repo!r}")
    if not BRANCH_RE.match(branch or "") or ".." in branch or branch.startswith("-"):
        raise UpdateError(f"bad branch name {branch!r}")
    if sha and not SHA_RE.match(sha):
        raise UpdateError("GitHub did not answer with a commit id")


def safe_member(name: str) -> bool:
    """A zip entry may only land inside the folder it is unpacked to."""
    n = name.replace("\\", "/")
    return bool(n) and not n.startswith("/") and not re.match(r"^[A-Za-z]:", n) and ".." not in n.split("/") and "\0" not in n


def inside(root: Path, p: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def verify_zip(z: zipfile.ZipFile, repo: str, sha: str) -> str:
    """Check the archive is the one asked for and cannot write outside its folder. Returns the top folder name."""
    infos = z.infolist()
    if not infos or len(infos) > MAX_FILES:
        raise UpdateError("the download is empty or has too many files")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise UpdateError("the download unpacks to far too much data")
    tops = set()
    for i in infos:
        if not safe_member(i.filename):
            raise UpdateError(f"unsafe path in the download: {i.filename!r}")
        if (i.external_attr >> 16) & 0o170000 == 0o120000:
            raise UpdateError(f"the download contains a link: {i.filename!r}")
        tops.add(i.filename.replace("\\", "/").split("/")[0])
    if len(tops) != 1:
        raise UpdateError("the download is not a single project folder")
    top = tops.pop()
    if top.lower() != f"{repo.split('/')[1]}-{sha}".lower():  # codeload names it <repo>-<full commit id>
        raise UpdateError("the download is not the commit that was asked for")
    return top


def compiles(root: Path) -> None:
    """Never install Python that does not even parse: a broken update would leave the assistant dead."""
    for f in root.rglob("*.py"):
        try:
            compile(f.read_bytes(), str(f), "exec")
        except (SyntaxError, ValueError) as e:
            raise UpdateError(f"the new code does not compile ({f.name}); update skipped") from e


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


def _apply_copy(sha: str, repo: str) -> None:
    check_inputs(repo, BRANCH, sha)
    req = urllib.request.Request(f"https://codeload.github.com/{repo}/zip/{sha}", headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        blob = r.read(MAX_ZIP + 1)
    if len(blob) > MAX_ZIP:
        raise UpdateError("the download is far bigger than Nimbus")
    reqs_before = {p: _sha(ROOT / p) for p in ("windows/requirements.txt", "windows/requirements-voice.txt")}
    old = set(MANIFEST.read_text().split("\n")) if MANIFEST.exists() else set()
    new: set[str] = set()
    with zipfile.ZipFile(io.BytesIO(blob)) as z, tempfile.TemporaryDirectory() as tmp:
        top_name = verify_zip(z, repo, sha)
        z.extractall(tmp)
        top = Path(tmp) / top_name  # <repo>-<sha>/
        compiles(top)
        for src in top.rglob("*"):
            if src.is_symlink() or not src.is_file():
                continue
            rel = src.relative_to(top).as_posix()
            if rel.startswith(KEEP + SKIP):
                continue
            dst = ROOT / rel
            if not inside(ROOT, dst):
                raise UpdateError(f"unsafe path {rel!r}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst.with_name(dst.name + ".new")
            shutil.copyfile(src, tmp_dst)
            os.replace(tmp_dst, dst)  # atomic per file: a running reader sees the old or the new file, never half
            new.add(rel)
    for rel in old - new:  # deleted upstream
        if rel and not rel.startswith(KEEP) and safe_member(rel) and inside(ROOT, ROOT / rel):
            try:
                (ROOT / rel).unlink()
            except OSError:
                pass
    MANIFEST.write_text("\n".join(sorted(new)))
    VERSION_FILE.write_text(sha + "\n")
    if any(_sha(ROOT / p) != h for p, h in reqs_before.items()):
        _sync_packages()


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
    check_inputs(repo, branch)
    sha = latest(repo, branch)
    if not sha or sha == version():
        return ""
    _apply_copy(sha, repo)
    return sha[:7]


if __name__ == "__main__":  # python updater.py [--check]
    cfg = {}
    try:
        cfg = json.loads((Path.home() / ".config" / "nimbus" / "config.json").read_text())
    except (OSError, ValueError):
        pass
    if "--check" in sys.argv:
        print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "| latest:", latest()[:7])
    else:
        print(check_and_apply(cfg) or "up to date")
