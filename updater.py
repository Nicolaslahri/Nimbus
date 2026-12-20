"""Keeps an installed Nimbus up to date with the GitHub repository.

An installed copy (made by windows/setup or windows/get.ps1) has a `.version` file holding the commit it came from.
Every hour the daemon asks GitHub for the newest commit on the branch; when it differs, the new files are
downloaded and copied over the old ones, packages are synced if the package list changed, and the daemon restarts
when it is idle (the bar host restarts it; Quickshell reloads changed QML by itself, the Windows bar restarts itself).

Safety of a copy update: the zip is checked against the commit's git tree hash from the GitHub API, every .py file is
syntax-checked, package lists are diffed and installed before any file is touched, files are swapped one atomic
replace at a time with the originals backed up, and any failure (or a crash, found at the next start) rolls back.
`python updater.py --rollback` restores the last backup. Files the user edited are saved to .update/local/ first.

A git checkout (a developer's) is left alone unless the config says "auto_update": true; then it only fast-forwards
a clean checkout of the branch, so local work is never touched.

Pinning: "auto_update": false (Settings > Behaviour > Install updates automatically), NIMBUS_NO_AUTO_UPDATE=1 in the
environment, or a pin file (update.pin: %LOCALAPPDATA%\\nimbus\\update.pin on Windows, $XDG_STATE_HOME/nimbus/update.pin
elsewhere) all keep the installed build as it is: Nimbus still looks for a newer version and shows an "Update available"
card, but installs nothing until the user presses Update now (check_and_apply(cfg, manual=True)).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:  # winfix-r3:updater  `python -I updater.py` leaves the script dir off sys.path
    sys.path.insert(0, str(ROOT))
import win_store  # noqa: E402
REPO = "Nicolaslahri/Nimbus"
BRANCH = "main"
VERSION_FILE = ROOT / ".version"
BRANCH_FILE = ROOT / ".branch"  # winfix-r6:updater  the branch this build was made from; updates only follow that branch
MANIFEST = ROOT / ".files"      # files the last update wrote, so files deleted upstream can be deleted here
KEEP = ("windows/fonts/",)      # downloaded at install time, not in the repository
SKIP = ("docs/", "design/", ".github/")  # web page images and build files: not needed by an installed copy
UA = {"User-Agent": "nimbus-updater"}
STATE = ROOT / ".update"        # backups, lock, journal: everything the updater needs to undo an update
HASHES = ROOT / ".filehashes"   # sha256 of each file as the updater wrote it: tells local edits from upstream ones
REQ_FILES = ("requirements.txt", "requirements-voice.txt", "windows/requirements.txt", "windows/requirements-voice.txt", "windows/requirements-camera.txt",
             "voice/requirements.txt")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_ZIP = 60 * 1024 * 1024        # the repository is a few MB; refuse anything wildly bigger
MAX_UNPACKED = 250 * 1024 * 1024  # zip-bomb guard
MAX_FILES = 5000
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,100}$")
LAST: dict = {}                 # outcome of the latest check_and_apply, for the daemon's cards (see card())
CHECKED: dict = {}              # {"at": epoch seconds, "ok": bool, "message": str}: the latest look at GitHub (check_and_apply or check)


class UpdateError(Exception):
    """An update that was refused or undone; the installed copy is unchanged."""


def _api() -> str:
    return os.environ.get("NIMBUS_UPDATE_API", "https://api.github.com").rstrip("/")


def _codeload() -> str:
    return os.environ.get("NIMBUS_UPDATE_CODELOAD", "https://codeload.github.com").rstrip("/")


def _get(url: str, headers: dict | None = None, timeout: int = 60, tries: int = 3) -> bytes:
    """GET with a few retries on network errors and 5xx; a rate limit (403/429) is reported as such."""
    err: Exception | None = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **(headers or {})}), timeout=timeout) as r:
                data = r.read()
                want = r.headers.get("Content-Length")
                if want and want.isdigit() and int(want) != len(data):
                    raise OSError(f"short download ({len(data)} of {want} bytes)")
                return data
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (403, 429):
                raise UpdateError("GitHub is rate limiting this machine; will try again later") from e
            if e.code < 500:
                raise UpdateError(f"GitHub answered {e.code} for {url.split('?')[0]}") from e
            err = e
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            err = e
        time.sleep(min(2 ** i, 4) * float(os.environ.get("NIMBUS_UPDATE_BACKOFF", 1)))
    raise UpdateError(f"download failed: {err}")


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
WIN = os.name == "nt"


def version() -> str:
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def build_branch() -> str:  # winfix-r6:updater
    """The branch stamped into this build ('' for an older install that has no stamp)."""
    try:
        b = BRANCH_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return b if BRANCH_RE.match(b) and ".." not in b and not b.startswith("-") else ""


def descends(repo: str, base: str, head: str) -> bool:  # winfix-r6:updater
    """True only when `head` is a strict descendant of `base` (GitHub's compare says "ahead").
    Equal, behind (a downgrade) and diverged (a sidegrade to another line of work) are all False."""
    check_inputs(repo, BRANCH, base)
    check_inputs(repo, BRANCH, head)
    raw = _get(f"{_api()}/repos/{repo}/compare/{base}...{head}?per_page=1", {"Accept": "application/vnd.github+json"}, 20)
    try:
        return json.loads(raw.decode("utf-8")).get("status") == "ahead"
    except ValueError as e:
        raise UpdateError("GitHub did not answer the comparison") from e


def mode(cfg: dict) -> str:
    """'copy' (installed), 'git' (a checkout that opted in) or '' (not an updatable copy). Turning "auto_update" off
    does not change this: the copy is still checked, it just is not installed (see pin_reason)."""
    setting = cfg.get("auto_update")
    if (ROOT / ".git").exists():
        return "git" if setting is True else ""
    return "copy" if version() else ""


def pin_path() -> Path:
    """update.pin: its presence keeps this build as it is (nothing is installed on its own)."""
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "nimbus" / "update.pin"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "nimbus" / "update.pin"


def pin_reason(cfg: dict) -> str:
    """'' when updates may install on their own, else why they may not (shown to the user)."""
    if os.environ.get("NIMBUS_NO_AUTO_UPDATE", "").strip().lower() not in ("", "0", "false", "no", "off"):
        return "NIMBUS_NO_AUTO_UPDATE is set"
    try:
        if pin_path().exists():
            return f"this build is pinned ({pin_path()} exists)"
    except OSError:
        pass
    if cfg.get("auto_update") is False:
        return "Install updates automatically is off"
    return ""


def auto_install(cfg: dict) -> bool:
    """Would a newer version be installed without asking? (what the Behaviour toggle shows)"""
    return bool(mode(cfg)) and not pin_reason(cfg)


def latest(repo: str = REPO, branch: str = BRANCH) -> str:
    sha = _get(f"{_api()}/repos/{repo}/commits/{branch}", {"Accept": "application/vnd.github.sha"}, 15).decode().strip()
    if not SHA_RE.match(sha):
        raise UpdateError("GitHub did not answer with a commit id")
    return sha




# ---------------------------------------------------------------- helpers
def _sha(p: Path) -> str:
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def _data_dir() -> Path:
    return Path(win_store.data_root() or (Path(os.environ.get("LOCALAPPDATA", "")) / "nimbus"))


def _venv_dir() -> Path:
    """The venv the installer made: NIMBUS_VENV, else <NIMBUS_DATA>/venv, else %LOCALAPPDATA%\\nimbus\\venv."""
    return Path(win_store.venv_dir() or (_data_dir() / "venv"))


def _venv_python(v: Path) -> Path:
    return v / "Scripts" / "python.exe" if WIN else v / "bin" / "python"


def _venv_side(v: Path) -> Path:
    return v.with_name(v.name + ".new")


def _venv_marker(v: Path) -> Path:
    return v.with_name(v.name + ".pending")


def _under(p: str | os.PathLike, root: Path) -> bool:
    try:
        a, b = os.path.normcase(os.path.abspath(str(p))), os.path.normcase(os.path.abspath(str(root)))
    except (OSError, ValueError):
        return False
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _own_pids() -> set:  # winfix-r4:updater
    """This pid and its parent's (getppid raises on Windows once the parent is gone, as it is for the detached swapper)."""
    out = {os.getpid()}
    try:
        out.add(os.getppid())
    except OSError:
        pass
    return out


def _log(line: str) -> None:  # winfix-r4:updater
    try:
        with open(win_store.log_path(), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%m-%d %H:%M:%S')} updater: {line}\n")
    except OSError:
        pass


def _venv_in_use(v: Path) -> bool:  # winfix-r2:updater
    """True when this process, or any other one, runs from venv `v` (its python.exe / pythonw.exe, or an argv[0] in
    it). Windows lets os.replace rename a venv whose DLLs are loaded, which breaks the running Python's lazy imports,
    so the swap must only happen when nothing is using it."""
    if _under(sys.prefix, v) or _under(sys.executable, v):
        return True
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        mine = _own_pids()  # winfix-r4:updater
        for p in psutil.process_iter(["pid", "exe", "cmdline"]):
            try:
                if p.info["pid"] in mine:
                    continue
                cmd = p.info.get("cmdline") or []
                if _under(p.info.get("exe") or "", v) or (cmd and _under(cmd[0], v)):
                    return True
            except (psutil.Error, OSError, ValueError):
                continue
        return False
    try:  # no psutil: ask PowerShell for every process path  (winfix-r4:updater ExecutablePath only: a CommandLine
        # holds the venv path of the swapper itself / its relaunch argv; skip own and parent pid)
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)|$($_.ExecutablePath)\" }"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return _paths_use_venv(r.stdout, v)
    except (OSError, subprocess.TimeoutExpired):
        return True  # cannot tell: do not swap


def _paths_use_venv(out: str, v: Path) -> bool:  # winfix-r4:updater
    """`pid|exe` lines (PowerShell fallback): True when another process's exe is inside venv `v`."""
    mine = {str(x) for x in _own_pids()}
    for line in (out or "").splitlines():
        pid, _, exe = line.strip().partition("|")
        if pid in mine or not exe:
            continue
        if _under(exe, v):
            return True
    return False


class _VenvLock:  # r23:updater
    """Cross-process lock around building / swapping the side venv. On Windows the launcher's venv python and the base
    python can both run the updater: two _sync_packages (or a sync and an --apply-pending) must never rmtree or
    rename each other's side venv. O_EXCL lock file holding the pid; a lock older than 40 minutes (longer than the
    slowest install) or of a dead pid is stale. `wait` seconds to wait for it (0: give up at once)."""

    def __init__(self, v: Path, wait: float = 0.0):
        self.path, self.wait, self.held = v.with_name(v.name + ".lock"), wait, False

    def _stale(self) -> bool:
        try:
            if time.time() - self.path.stat().st_mtime > 2400:
                return True
            pid = int(self.path.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            return False
        if not pid or pid == os.getpid():
            return False
        try:
            import psutil
            return not psutil.pid_exists(pid)
        except ImportError:
            return False

    def __enter__(self):
        end = time.time() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(str(os.getpid()))
                self.held = True
                return self
            except FileExistsError:
                if self._stale():
                    _unlink(self.path)
                    continue
            except OSError:
                pass
            if time.time() >= end:
                return self
            time.sleep(0.5)

    def __exit__(self, *a):
        if self.held:
            _unlink(self.path)
            self.held = False


LOCK_WAIT = 1800  # seconds a package sync waits for another one's venv lock
CORE_MODULES = ("PySide6", "psutil", "PIL", "numpy", "yaml", "cryptography", "dateutil", "send2trash")  # windows/requirements.txt


def _verify_venv(py: Path, mods, flags: int = 0) -> bool:  # r23:updater
    """True when the venv python `py` imports every module in `mods`: a side venv that fails this is never swapped in."""
    code = "import importlib,sys\nfor m in sys.argv[1:]: importlib.import_module(m)"
    try:
        r = subprocess.run([str(py), "-c", code, *mods], capture_output=True, timeout=300, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def apply_pending_venv() -> bool:
    """Swap in the side venv a package update built (see _sync_packages). Only from a process that does not run from
    that venv and only while no Nimbus process does (winfix-r2:updater): the daemon/bar never swaps its own venv, the
    launcher does it before starting Python (`python updater.py --apply-pending`, see prelaunch()). When it cannot,
    the swap stays pending and the next call tries again. True when swapped."""
    if not WIN:
        return False
    v = _venv_dir()
    with _VenvLock(v) as lk:  # r23:updater  a build or another swap is running: leave the marker alone
        if not lk.held:
            _log("venv swap deferred: another updater process holds the venv lock")
            return False
        return _apply_pending_venv_locked(v)


def _apply_pending_venv_locked(v: Path) -> bool:
    marker, side, old = _venv_marker(v), _venv_side(v), v.with_name(v.name + ".old")
    if old.exists() and not _venv_in_use(old):
        shutil.rmtree(old, ignore_errors=True)  # leftover of an earlier swap
    if not marker.exists():
        return False
    if not side.exists():
        _unlink(marker)
        return False
    if _venv_in_use(v):
        _log(f"venv swap deferred: {v} still in use")  # winfix-r4:updater
        return False
    if not _verify_venv(_venv_python(side), CORE_MODULES, getattr(subprocess, "CREATE_NO_WINDOW", 0)):  # r23:updater
        _log(f"venv swap refused: {side} fails the import check; keeping {v}")
        shutil.rmtree(side, ignore_errors=True)
        _unlink(marker)
        return False
    shutil.rmtree(old, ignore_errors=True)
    moved = False
    try:
        if v.exists():
            os.replace(v, old)
            moved = True
        os.replace(side, v)
    except OSError:
        if moved and not v.exists():
            try:
                os.replace(old, v)
            except OSError:
                pass
        return False
    _unlink(marker)
    shutil.rmtree(old, ignore_errors=True)
    return True


def _base_python(v: Path) -> str:  # winfix-r2:updater
    """An interpreter that is not inside venv `v`: the `home` of its pyvenv.cfg, else the first python on PATH."""
    try:
        for line in (v / "pyvenv.cfg").read_text(encoding="utf-8-sig").splitlines():
            k, _, val = line.partition("=")
            if k.strip().lower() == "home":
                for n in ("python.exe", "python"):
                    if (Path(val.strip()) / n).exists():
                        return str(Path(val.strip()) / n)
    except OSError:
        pass
    return shutil.which("python") or shutil.which("py") or ""


def prelaunch(run=None, relaunch: list[str] | None = None) -> bool:  # winfix-r2:updater
    """For the launcher (bar.py start, the shortcut): run the pending venv swap from a base interpreter, before the
    venv's Python is started. True when a swap ran. Never raises.
    With `relaunch` (the launcher's own argv, when it itself runs from the venv and so cannot be swapped under):
    a detached base Python waits for this process to exit, swaps, then starts `relaunch`; True means the caller
    must exit now. winfix-r3:updater"""
    if not WIN:
        return False
    v = _venv_dir()
    if not _venv_marker(v).exists():
        return False
    if os.environ.get("NIMBUS_NO_PRELAUNCH"):  # winfix-r4:updater
        _log("prelaunch skipped: NIMBUS_NO_PRELAUNCH is set, venv swap stays pending")
        return False
    py = _base_python(v)
    if not py:
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if relaunch:
            env = dict(os.environ, NIMBUS_NO_PRELAUNCH="1")  # a swap that keeps failing must not loop
            (run or subprocess.Popen)([py, "-I", str(Path(__file__).resolve()), "--apply-pending",
                                       "--wait-pid", str(os.getpid()), "--"] + list(relaunch), env=env,
                                      creationflags=flags | getattr(subprocess, "DETACHED_PROCESS", 0), close_fds=True)
            return True
        r = (run or subprocess.run)([py, "-I", str(Path(__file__).resolve()), "--apply-pending"], capture_output=True, text=True,
                                    timeout=120, creationflags=flags)
        return "venv: True" in (r.stdout or "")
    except (OSError, subprocess.TimeoutExpired):
        return False


def _wait_pid(pid: int, timeout: float = 60.0) -> None:  # winfix-r3:updater
    try:
        import psutil
    except ImportError:
        time.sleep(3)
        return
    end = time.time() + timeout
    while time.time() < end and psutil.pid_exists(pid):
        time.sleep(0.2)


# Optional parts (optional_parts.py, the installer's options): one requirements file each, kept current only when that
# part is already installed in the venv (its marker module is importable), so declining an option stays declined.
PART_REQS = (("windows/requirements-natural-voice.txt", "kokoro"), ("windows/requirements-wakeword.txt", "openwakeword"),
             ("windows/requirements-translate.txt", "argostranslate"), ("windows/requirements-ocr.txt", "pytesseract"),
             ("windows/requirements-extras.txt", "ytmusicapi"))
REQ_FILES = REQ_FILES + tuple(f for f, _ in PART_REQS)


def _part_requirements(py: Path, root: Path, flags: int) -> list:
    """The optional-part requirement files (in `root`) whose part is installed in the venv `py`."""
    mods = [m for _, m in PART_REQS]
    try:
        r = subprocess.run([str(py), "-c", "import importlib.util as u,sys;print(' '.join(m for m in sys.argv[1:] if u.find_spec(m)))", *mods],
                           capture_output=True, text=True, timeout=60, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = r.stdout if isinstance(r.stdout, str) else ""
    have = set(out.split()) if r.returncode == 0 else set()
    return [root / f for f, m in PART_REQS if m in have]


def _unlink(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


def _sync_packages(root: Path | None = None) -> bool:
    """Windows: install what windows/requirements*.txt (in `root`, the unpacked update; default the live copy) now
    lists. Installing into the live venv fails while Python has PySide6's DLLs loaded, so a fresh side venv
    (<venv>.new) is built and filled instead, then swapped in by the launcher before Python starts (prelaunch).
    False when that failed, so the caller can abort instead of running new code on old packages; the live venv
    is never touched."""
    if not WIN:
        return True
    root = root or ROOT
    v = _venv_dir()
    uv, py = _data_dir() / "uv" / "uv.exe", _venv_python(v)
    if not (uv.exists() and py.exists()):
        return True
    with _VenvLock(v, wait=LOCK_WAIT) as lk:  # r23:updater  one builder at a time, across processes
        if not lk.held:
            _log("package sync: could not take the venv lock")
            return False
        ok = _sync_packages_locked(root, v, uv, py)
    if ok:
        apply_pending_venv()  # no-op while anything runs from the venv (always, from the daemon); the launcher's prelaunch() swaps
    return ok


def _resolve_req(root: Path, rel: str) -> Path:  # r23:updater
    """A requirements file: the staged copy when the update changed it, else the installed one. The stage only holds
    the lists that changed, so windows/requirements.txt (core: PySide6 ...) is normally NOT in it."""
    p = root / rel
    return p if p.exists() else ROOT / rel


def _sync_packages_locked(root: Path, v: Path, uv: Path, py: Path) -> bool:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    core = _resolve_req(root, "windows/requirements.txt")
    if not core.exists():  # never build a venv without the core list: it would lack PySide6
        _log("package sync: windows/requirements.txt not found; update not applied")
        return False
    files = [core]
    mods = list(CORE_MODULES)
    have = {p.name for p in _part_requirements(py, ROOT, flags)}   # Natural voice, Wake word ... the installed options
    for f, m in PART_REQS:
        if Path(f).name in have:
            files.append(_resolve_req(root, f))
            mods.append(m)
    voice = subprocess.run([str(py), "-c", "import faster_whisper"], capture_output=True, creationflags=flags).returncode == 0
    if voice:
        files.append(_resolve_req(root, "windows/requirements-voice.txt"))
        mods.append("faster_whisper")
    cam = subprocess.run([str(py), "-c", "import cv2"], capture_output=True, creationflags=flags).returncode == 0
    if cam:   # camera features were installed (or added from Settings): keep them current
        files.append(_resolve_req(root, "windows/requirements-camera.txt"))
        mods.append("cv2")
    files = [f for f in files if f.exists()]
    side, marker = _venv_side(v), _venv_marker(v)
    tmp = v.with_name(f"{v.name}.build-{os.getpid()}-{int(time.time())}")  # unique: nobody else rmtrees it
    for stale in v.parent.glob(v.name + ".build-*"):  # dead builds (we hold the lock)
        shutil.rmtree(stale, ignore_errors=True)
    _unlink(marker)
    shutil.rmtree(side, ignore_errors=True)
    tmp_py = _venv_python(tmp)
    try:
        r = subprocess.run([str(uv), "venv", "--python", str(py), "--seed", str(tmp)],
                           capture_output=True, timeout=600, creationflags=flags)
        ok = r.returncode == 0
        for f in files if ok else ():
            r = subprocess.run([str(uv), "pip", "install", "--python", str(tmp_py), "-r", str(f)],
                               capture_output=True, timeout=1800, creationflags=flags)
            if r.returncode != 0:
                ok = False
                break
        if ok and not _verify_venv(tmp_py, mods, flags):  # never mark a venv pending that cannot start Nimbus
            _log(f"package sync: the new venv fails the import check ({', '.join(mods)}); live venv kept")
            ok = False
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    try:
        os.replace(tmp, side)  # atomic: <venv>.new is complete or absent
        marker.write_text(side.name + "\n", encoding="utf-8")
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(side, ignore_errors=True)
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
    os.replace(dst, aside)  # may raise: the caller defers the file to the next start or rolls back
    try:
        os.replace(src, dst)
    except OSError:
        try:
            os.replace(aside, dst)  # never leave the target missing
        except OSError:
            pass
        raise


PENDING = ".update-pending"           # new copies of files that were locked, applied by apply_pending_files()


def _pending_registry() -> Path:
    return ROOT / (PENDING + ".json")


def _pending_list() -> list[str]:
    try:
        v = json.loads(_pending_registry().read_text(encoding="utf-8"))
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    except (OSError, ValueError):
        return []


def _pending_save(rels: list[str]) -> None:
    if rels:
        _pending_registry().write_text(json.dumps(rels), encoding="utf-8")
    else:
        _unlink(_pending_registry())


def _clear_pending() -> None:
    """Forget deferred files (an update that is being rolled back)."""
    shutil.rmtree(ROOT / PENDING, ignore_errors=True)
    _unlink(_pending_registry())


def _replace_or_defer(src: Path, dst: Path) -> None:
    """_replace; on Windows a file that stays locked (even rename fails) is not an error: the new copy is parked in
    PENDING and swapped in by apply_pending_files() at the next start, when the old process no longer holds it."""
    try:
        _replace(src, dst)
        return
    except OSError:
        if not WIN:
            raise
    rel = dst.relative_to(ROOT).as_posix()
    stage = ROOT / PENDING / rel
    stage.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, stage)
    rels = _pending_list()
    if rel not in rels:
        rels.append(rel)
    _pending_save(rels)


def apply_pending_files() -> int:
    """Swap in files that were locked during an update. Returns how many were applied; the rest stay pending."""
    rels, left, done = _pending_list(), [], 0
    for rel in rels:
        stage = ROOT / PENDING / rel
        if not stage.exists():
            continue
        try:
            _replace(stage, ROOT / rel)
            done += 1
        except OSError:
            left.append(rel)
    _pending_save(left)
    if not left:
        shutil.rmtree(ROOT / PENDING, ignore_errors=True)
    return done


def _manifest_files() -> set[str]:
    try:
        return {x for x in MANIFEST.read_text(encoding="utf-8-sig").split("\n") if x}
    except (OSError, ValueError):  # ValueError: a manifest an older build wrote in the Windows ANSI code page
        return set()


def _cleanup_leftovers() -> None:
    """Remove what an earlier update left beside the files it replaced (.new staging files, .old files moved aside)."""
    for rel in _manifest_files():
        for suffix in (".old", ".new"):
            _unlink(ROOT / (rel + suffix))


def _write_atomic(p: Path, data: bytes, executable: bool = False) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".new")
    tmp.write_bytes(data)
    if executable:
        tmp.chmod(tmp.stat().st_mode | 0o111)
    _replace(tmp, p)  # a running reader sees the old or the new file, never half


def _write_or_defer(p: Path, data: bytes, executable: bool = False) -> None:
    """_write_atomic; on Windows a file that stays locked (even rename fails) is not an error: the new copy is parked in
    PENDING and swapped in by apply_pending_files() at the next start, when the old process no longer holds it."""
    try:
        _write_atomic(p, data, executable)
        return
    except OSError:
        if not WIN:
            raise
    rel = p.relative_to(ROOT).as_posix()
    stage = ROOT / PENDING / rel
    stage.parent.mkdir(parents=True, exist_ok=True)
    stage.write_bytes(data)
    rels = _pending_list()
    if rel not in rels:
        rels.append(rel)
    _pending_save(rels)


def _skipped(rel: str) -> bool:
    return rel.startswith(KEEP + SKIP)


def _read_json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def _git_blob(data: bytes) -> bytes:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).digest()


def _git_tree(node: dict) -> bytes:
    """Git's tree object id of a nested {name: bytes-or-dict} layout (leaf = (mode, blob id))."""
    ents = []
    for name, v in node.items():
        if isinstance(v, dict):
            ents.append((name + "/", b"40000", _git_tree(v), name))
        else:
            ents.append((name, v[0], v[1], name))
    body = b"".join(m + b" " + n.encode() + b"\0" + h for _, m, h, n in sorted(ents, key=lambda e: e[0].encode()))
    return hashlib.sha1(b"tree %d\0" % len(body) + body).digest()


def read_archive(blob: bytes, sha: str) -> tuple[dict[str, tuple[bytes, bool]], str]:
    """Unpack a GitHub zip into {path: (bytes, executable)} and the git tree id of its content.
    Refuses a corrupt zip, paths that escape the folder, and an archive made for another commit."""
    try:
        z = zipfile.ZipFile(io.BytesIO(blob))
        bad = z.testzip()
    except zipfile.BadZipFile as e:
        raise UpdateError(f"the download is not a valid zip ({e})") from e
    if bad:
        raise UpdateError(f"the download is corrupt ({bad})")
    infos = z.infolist()
    if not infos or len(infos) > MAX_FILES:
        raise UpdateError("the download is empty or has too many files")
    if sum(i.file_size for i in infos) > MAX_UNPACKED:
        raise UpdateError("the download unpacks to far too much data")
    files: dict[str, tuple[bytes, bool]] = {}
    tree: dict = {}
    tops = set()
    for info in infos:
        name = info.filename
        parts = name.split("/")
        if name.startswith("/") or ".." in parts or "\\" in name or ":" in parts[0]:
            raise UpdateError(f"unsafe path in the download: {name}")
        tops.add(parts[0])
        if name.endswith("/") or len(parts) < 2 or name == "pax_global_header":
            continue
        rel = "/".join(parts[1:])
        unix = info.external_attr >> 16
        if stat.S_ISLNK(unix):
            mode_s, ex = b"120000", False
        else:
            ex = bool(unix & 0o111)
            mode_s = b"100755" if ex else b"100644"
        data = z.read(info)
        node = tree
        for d in parts[1:-1]:
            node = node.setdefault(d, {})
        node[parts[-1]] = (mode_s, _git_blob(data))
        if mode_s != b"120000":
            files[rel] = (data, ex)
    if len(tops) != 1 or not next(iter(tops)).endswith(sha):
        raise UpdateError("the download is not the commit that was asked for")
    return files, _git_tree(tree).hex()


def verify_tree(repo: str, sha: str, tree: str) -> None:
    """The commit's tree id from the GitHub API must equal the one computed from the downloaded files."""
    meta = json.loads(_get(f"{_api()}/repos/{repo}/git/commits/{sha}", {"Accept": "application/vnd.github+json"}, 20))
    want = (meta.get("tree") or {}).get("sha", "")
    if not SHA_RE.match(want):
        raise UpdateError("could not read the commit's checksum from GitHub; update not applied")
    if want != tree:
        raise UpdateError("the download does not match GitHub's checksum for this commit; update not applied")


def _requirements(text: str) -> set[str]:
    out = set()
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line.lower())
    return out


def changed_requirements(files: dict[str, tuple[bytes, bool]]) -> dict[str, list[str]]:
    """{requirements file: [added or changed lines]} for package lists whose content differs from the installed copy."""
    out = {}
    for rel in REQ_FILES:
        if rel not in files:
            continue
        try:
            cur = _requirements((ROOT / rel).read_text(encoding="utf-8-sig"))
        except OSError:
            cur = set()
        new = _requirements(files[rel][0].decode("utf-8", "replace"))
        if new - cur or (cur - new):
            out[rel] = sorted(new - cur)
    return out


def _pip_command() -> list[str] | None:
    """The installer-made environment to install into: uv + venv on Windows, the voice venv on Linux; None if absent."""
    if os.name == "nt":
        data = Path(os.environ.get("LOCALAPPDATA", "")) / "nimbus"
        uv, py = data / "uv" / "uv.exe", data / "venv" / "Scripts" / "python.exe"
        return [str(uv), "pip", "install", "--python", str(py)] if uv.exists() and py.exists() else None
    py = Path(os.environ.get("NIMBUS_VENV", Path.home() / ".local/share/nimbus/venv")) / "bin" / "python"
    return [str(py), "-m", "pip", "install", "-q"] if py.exists() else None


def sync_packages(reqs: dict[str, list[str]], dirpath: Path) -> list[str]:
    """Install the changed package lists (from dirpath, where the new files wait). Voice lists only when voice is
    installed. Returns the names of the lists installed; raises UpdateError when pip fails."""
    if WIN and reqs:  # winfix-r2:updater  a fresh side venv is filled and swapped in by the launcher (the live one has DLLs loaded)
        if not _sync_packages(dirpath):
            raise UpdateError("the new packages could not be installed; update not applied")
        return sorted(reqs)
    cmd = _pip_command()
    if not cmd or not reqs:
        return []
    py = cmd[cmd.index("--python") + 1] if "--python" in cmd else cmd[0]
    done = []
    for rel in sorted(reqs):
        if "voice" in rel and subprocess.run([py, "-c", "import faster_whisper"], capture_output=True).returncode != 0:
            continue
        r = subprocess.run(cmd + ["-r", str(dirpath / rel)], capture_output=True, text=True, timeout=1800,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), encoding="utf-8")
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["pip failed"]
            raise UpdateError(f"installing the packages in {rel} failed ({tail[0][:160]}); update not applied")
        done.append(rel)
    return done


class _Lock:
    """One update at a time (the daemon and a manual run). A lock older than 30 minutes is a dead one."""

    def __enter__(self):
        STATE.mkdir(parents=True, exist_ok=True)
        lock = STATE / "lock"
        for _ in range(2):
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                return self
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > 1800:
                        lock.unlink()
                        continue
                except OSError:
                    pass
                break
        raise UpdateError("another update is running")

    def __exit__(self, *a):
        try:
            (STATE / "lock").unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- backup, rollback
def _restore(backup: Path) -> None:
    """Undo an update from its backup folder: put the old files back, delete the ones it added."""
    meta = _read_json(backup / "meta.json", {})
    for rel in meta.get("added", []):
        try:
            (ROOT / rel).unlink()
        except OSError:
            pass
    for rel in meta.get("saved", []):
        src = backup / "files" / rel
        if src.is_file() and _sha(ROOT / rel) == _sha(src):
            continue  # never changed (a locked file that was deferred to the next start): nothing to put back
        if src.is_file():
            _write_atomic(ROOT / rel, src.read_bytes(), os.access(src, os.X_OK))
    for name, target in (("version", VERSION_FILE), ("files", MANIFEST), ("hashes", HASHES)):
        src = backup / "meta" / name
        if src.is_file():
            _write_atomic(target, src.read_bytes())
        elif meta.get("had_" + name) is False:
            try:
                target.unlink()
            except OSError:
                pass


def recover() -> str:
    """Call at start: a journal means an update died half way (power loss, kill); put the old files back."""
    journal = STATE / "journal.json"
    if not journal.exists():
        return ""
    j = _read_json(journal, {})
    _restore(STATE / "current")
    try:
        journal.unlink()
    except OSError:
        pass
    shutil.rmtree(STATE / "current", ignore_errors=True)
    return j.get("to", "")[:7] or "?"


def rollback() -> str:
    """Restore the files from before the last successful update. Returns the version restored ('' if none)."""
    b = STATE / "last"
    meta = _read_json(b / "meta.json", {})
    if not meta:
        return ""
    with _Lock():
        _restore(b)
        shutil.rmtree(b, ignore_errors=True)
    return meta.get("from", "")[:7]


# ---------------------------------------------------------------- copy mode
def _apply_copy(sha: str, repo: str, res: dict | None = None) -> None:
    res = {} if res is None else res
    _cleanup_leftovers()
    check_inputs(repo, BRANCH, sha)
    blob = _get(f"{_codeload()}/{repo}/zip/{sha}", timeout=180)
    if len(blob) > MAX_ZIP:
        raise UpdateError("the download is far bigger than Nimbus")
    if shutil.disk_usage(ROOT).free < len(blob) * 4:
        raise UpdateError("not enough free disk space for the update")
    files, tree = read_archive(blob, sha)
    res["zip_sha256"] = hashlib.sha256(blob).hexdigest()
    if _verify_enabled():
        verify_tree(repo, sha, tree)
    files = {r: v for r, v in files.items() if not _skipped(r)}
    for rel, (data, _) in files.items():  # a broken download or commit must not reach the installed copy
        if rel.endswith(".py"):
            try:
                compile(data, rel, "exec")
            except (SyntaxError, ValueError) as e:
                raise UpdateError(f"{rel} does not compile ({e}); update not applied") from e

    old_manifest = _manifest_files()
    baseline = _read_json(HASHES, {})
    changed, added, local = [], [], []
    for rel, (data, ex) in files.items():
        cur = _sha(ROOT / rel)
        new = hashlib.sha256(data).hexdigest()
        if not cur:
            added.append(rel)
        elif cur != new:
            changed.append(rel)
            if rel in baseline and baseline[rel] != cur:
                local.append(rel)  # edited here since the updater wrote it
    removed = [r for r in old_manifest - set(files) if r and not r.startswith(KEEP + SKIP) and (ROOT / r).is_file()]
    res.update(changed=len(changed), added=len(added), removed=len(removed), local=sorted(local))

    reqs = changed_requirements(files)
    if reqs:
        stage = STATE / "stage"
        shutil.rmtree(stage, ignore_errors=True)
        try:
            for rel in reqs:
                _write_atomic(stage / rel, files[rel][0])
            res["packages"] = sync_packages(reqs, stage)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    cur_dir = STATE / "current"
    shutil.rmtree(cur_dir, ignore_errors=True)
    saved = changed + removed
    for rel in saved:
        (cur_dir / "files" / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, cur_dir / "files" / rel)
    (cur_dir / "meta").mkdir(parents=True, exist_ok=True)
    meta = {"from": version(), "to": sha, "added": added, "saved": saved}
    for name, src in (("version", VERSION_FILE), ("files", MANIFEST), ("hashes", HASHES)):
        meta["had_" + name] = src.exists()
        if src.exists():
            shutil.copy2(src, cur_dir / "meta" / name)
    for rel in local:  # keep the user's edit where they can find it
        d = STATE / "local" / sha[:7] / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, d)
    if local:
        res["local_dir"] = str(STATE / "local" / sha[:7])
    (cur_dir / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (STATE / "journal.json").write_text(json.dumps({"to": sha, "from": meta["from"]}), encoding="utf-8")
    try:
        for rel in changed + added:
            _write_or_defer(ROOT / rel, files[rel][0], files[rel][1])
        for rel in removed:
            try:
                (ROOT / rel).unlink()
            except OSError:
                pass
        _write_atomic(MANIFEST, "\n".join(sorted(files)).encode())
        _write_atomic(HASHES, json.dumps({r: hashlib.sha256(v[0]).hexdigest() for r, v in files.items()}).encode())
        _write_atomic(VERSION_FILE, (sha + "\n").encode())
        if not build_branch():  # winfix-r6:updater  an older install: from now on it is stamped with the branch it follows
            _write_atomic(BRANCH_FILE, (BRANCH + "\n").encode())
    except BaseException as e:
        _clear_pending()
        _restore(cur_dir)
        shutil.rmtree(cur_dir, ignore_errors=True)
        (STATE / "journal.json").unlink(missing_ok=True)
        res["status"] = "rolled_back"
        raise UpdateError(f"applying the update failed ({e}); the old version was put back") from e
    (STATE / "journal.json").unlink(missing_ok=True)
    shutil.rmtree(STATE / "last", ignore_errors=True)
    os.replace(cur_dir, STATE / "last")  # kept for `updater.py --rollback`


def _verify_enabled() -> bool:
    return os.environ.get("NIMBUS_UPDATE_VERIFY", "1") != "0"


# ---------------------------------------------------------------- git mode
LEGACY_STAMP = "extension/src/build.js"


def restore_stamp(run) -> bool:
    """An earlier version of the daemon wrote its build id into the tracked extension/src/build.js, which made every
    install look modified and broke checkouts and pulls. Put that one file back as committed. `run(*git_args)` runs git."""
    try:
        if LEGACY_STAMP not in run("status", "--porcelain", "--", LEGACY_STAMP).stdout:
            return False
        return run("checkout", "--", LEGACY_STAMP).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _apply_git(branch: str, res: dict) -> bool:
    g = ["git", "-C", str(ROOT)]

    def run(*a, t=120):
        return subprocess.run(g + list(a), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=t)
    restore_stamp(run)
    if run("status", "--porcelain").stdout.strip():
        res.update(status="skipped", message="This checkout has local changes, so it was not updated.")
        return False
    if run("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != branch:
        res.update(status="skipped", message=f"This checkout is not on {branch}, so it was not updated.")
        return False
    before = run("rev-parse", "HEAD").stdout.strip()
    pull = run("pull", "--ff-only", "--quiet")
    if pull.returncode != 0:
        res.update(status="failed", message="git could not fast-forward (local commits or no network); not updated.")
        return False
    after = run("rev-parse", "HEAD").stdout.strip()
    if after == before:
        return False
    names = run("diff", "--name-only", before, after).stdout.split()
    for rel in names:  # the new code must at least compile, or go back to the commit that worked
        if rel.endswith(".py") and (ROOT / rel).is_file():
            try:
                compile((ROOT / rel).read_bytes(), rel, "exec")
            except (SyntaxError, ValueError):
                run("reset", "--hard", before)
                res.update(status="rolled_back", message=f"{rel} did not compile after the pull; went back to the earlier commit.")
                return False
    files = {r: ((ROOT / r).read_bytes(), False) for r in REQ_FILES if r in names and (ROOT / r).is_file()}
    reqs = {r: [] for r in files}
    try:
        res["packages"] = sync_packages(reqs, ROOT)
    except UpdateError as e:
        res["message"] = str(e).replace("; update not applied", "")
    res["version"] = after
    return True


# ---------------------------------------------------------------- entry points
def _config_path() -> Path:
    """Where the daemon keeps config.json: %APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus elsewhere."""
    if win_store.data_root() or os.environ.get("NIMBUS_CONFIG", "").strip():
        return Path(win_store.config_dir()) / "config.json"
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "nimbus" / "config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "nimbus" / "config.json"


def check_and_apply(cfg: dict, manual: bool = False) -> str:
    """Update if there is something newer. Returns the new short version, or '' when nothing changed.
    The outcome (also for failures, which do not raise) is left in LAST for card(). Pinned (see pin_reason): a newer
    version is only reported (status "available"), never installed, unless the user asked for it (manual=True)."""
    LAST.clear()
    LAST.update(status="current")
    m = mode(cfg)
    pinned = "" if manual else pin_reason(cfg)
    applied = 0
    if m == "copy" and not pinned:  # leftovers of an earlier update: locked files and the side venv
        applied = apply_pending_files() + int(apply_pending_venv())
    # winfix-r6:updater  an explicit config branch wins; else the branch the build came from; else main
    repo, branch = cfg.get("update_repo", REPO), cfg.get("update_branch") or build_branch() or BRANCH
    try:
        check_inputs(repo, branch)
        if pinned and m == "git":
            return ""
        if m == "git":
            if _apply_git(branch, LAST):
                LAST["status"] = "updated"
                return "git"
            return ""
        if m != "copy":
            return ""
        undone = recover()
        if undone:
            LAST.update(status="rolled_back", message=f"An interrupted update to {undone} was undone.")
        sha = latest(repo, branch)
        CHECKED.update(at=int(time.time()), ok=True, message="")
        cur = version()
        if sha == cur:
            return "pending" if applied else ""
        # winfix-r6:updater  never downgrade or sidegrade: a test build from another branch must not turn into main.
        # A placeholder version (branch-main, dev) has no commit to compare; it is only replaced by its own branch.
        if SHA_RE.match(cur):
            if not descends(repo, cur, sha):
                LAST["message"] = f"{branch} is not ahead of this build; staying on it."
                return "pending" if applied else ""
        elif build_branch() and build_branch() != branch:
            return "pending" if applied else ""
        if pinned:
            LAST.update(status="available", version=sha, message=f"Version {sha[:7]} is available but not installed: {pinned}.")
            return ""
        LAST["version"] = sha
        with _Lock():
            _apply_copy(sha, repo, LAST)
        LAST["status"] = "updated"
        return sha[:7]
    except UpdateError as e:
        LAST.update(status=LAST.get("status") if LAST.get("status") == "rolled_back" else "failed", message=str(e))
        CHECKED.update(at=int(time.time()), ok=False, message=str(e)[:160])
        return ""
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        LAST.update(status="failed", message=f"update failed: {e}")
        return ""


def _target(cfg: dict) -> tuple[str, str]:
    """(repo, branch) the updater follows: an explicit config branch, else the branch the build came from, else main."""
    return cfg.get("update_repo", REPO), cfg.get("update_branch") or build_branch() or BRANCH


def notes_url(version: str, cfg: dict | None = None) -> str:
    """Where "What's new" goes for an installed version: the commit history of the repo up to that version. "" when the version is
    not a commit id or the repo is not a plain owner/name (a custom update source may not be on GitHub)."""
    v = str(version or "").strip()
    repo = (cfg or {}).get("update_repo", REPO)
    if not re.fullmatch(r"[0-9a-f]{7,40}", v) or not REPO_RE.match(str(repo)) or ".." in str(repo):
        return ""
    return f"https://github.com/{repo}/commits/{v}"


def can_rollback() -> bool:
    return bool(_read_json(STATE / "last" / "meta.json", {}))


def status(cfg: dict) -> dict:
    """What Settings > System > Updates shows without touching the network: the installed version, the branch it follows,
    whether a rollback exists and what the last look at GitHub found. 'current' is never '' on an installed copy: a
    placeholder stamp ('branch-main') is shown as it is, and a git checkout shows its commit."""
    cur = version()
    if not cur and (ROOT / ".git").exists():
        try:
            cur = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            cur = ""
    repo, branch = _target(cfg)
    return {"current": cur[:7] if SHA_RE.match(cur) else cur, "branch": branch, "repo": repo, "mode": mode(cfg),
            "autoInstall": auto_install(cfg), "pinned": pin_reason(cfg),
            "canRollback": can_rollback(), "checkedAt": CHECKED.get("at", 0), "checkOk": CHECKED.get("ok"),
            "message": CHECKED.get("message", "")}


def check(cfg: dict) -> dict:
    """Ask GitHub whether the followed branch is ahead of this build, without installing anything. Same rules as
    check_and_apply (never a downgrade or a sidegrade). Returns status(cfg) plus {"available": short sha or ""}."""
    out = status(cfg)
    out["available"] = ""
    m = mode(cfg)
    repo, branch = _target(cfg)
    try:
        if m != "copy":
            out["message"] = "Updating is off for this copy." if not m else "This is a git checkout: update it with git."
            CHECKED.update(at=int(time.time()), ok=True, message=out["message"])
            return out
        check_inputs(repo, branch)
        sha = latest(repo, branch)
        cur = version()
        if sha != cur:
            if SHA_RE.match(cur):
                if descends(repo, cur, sha):
                    out["available"] = sha[:7]
                else:
                    out["message"] = f"{branch} is not ahead of this build."
            elif not build_branch() or build_branch() == branch:
                out["available"] = sha[:7]
        CHECKED.update(at=int(time.time()), ok=True, message=out["message"])
    except (UpdateError, OSError, ValueError) as e:
        out["message"] = str(e)[:160] or "Could not reach GitHub."
        out["checkOk"] = False
        CHECKED.update(at=int(time.time()), ok=False, message=out["message"])
    out["checkedAt"], out["checkOk"] = CHECKED.get("at", 0), CHECKED.get("ok")
    return out


def card(res: dict | None = None) -> dict | None:
    """The card to show for an outcome, or None when there is nothing to tell (up to date)."""
    r = res if res is not None else LAST
    st = r.get("status")
    v = str(r.get("version", ""))[:7]
    if st == "updated":
        bits = [f"Version {v}." if v else "New version downloaded."]
        n = r.get("changed", 0) + r.get("added", 0)
        if n:
            bits.append(f"{n} files updated.")
        if r.get("packages"):
            bits.append("Packages installed.")
        if r.get("local"):
            bits.append(f"{len(r['local'])} files you had edited were replaced; your copies are in {r.get('local_dir')}.")
        bits.append("Nimbus restarts by itself when it is idle.")
        return {"type": "info", "icon": "system_update", "title": "Update downloaded", "text": " ".join(bits)}
    if st == "available":
        return {"type": "info", "icon": "system_update", "title": "Update available",
                "text": (r.get("message") or f"Version {v} is available.") + " Settings > System > Updates installs it."}
    if st in ("failed", "rolled_back", "skipped"):
        title = {"failed": "Update failed", "rolled_back": "Update undone", "skipped": "Update skipped"}[st]
        return {"type": "info", "icon": "error" if st != "skipped" else "info", "title": title,
                "text": (r.get("message") or "Something went wrong.") + (" Nimbus keeps running the current version." if st != "skipped" else "")}
    return None


if __name__ == "__main__":  # python updater.py [--check | --rollback]
    cfg = {}
    try:
        cfg = json.loads(_config_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        pass
    if "--apply-pending" in sys.argv:  # before the daemon starts: swap in the side venv and locked files
        if "--wait-pid" in sys.argv:  # winfix-r3:updater  the launcher that started us is about to exit
            _wait_pid(int(sys.argv[sys.argv.index("--wait-pid") + 1]))
        swapped = apply_pending_venv()
        print("venv:", swapped, "| files:", apply_pending_files())
        if not swapped and _venv_marker(_venv_dir()).exists():  # winfix-r4:updater
            _log("--apply-pending: venv False but the pending marker remains")
        if "--" in sys.argv[1:] and sys.argv[sys.argv.index("--") + 1:]:  # then start the launcher again
            subprocess.Popen(sys.argv[sys.argv.index("--") + 1:], close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0))
    elif "--rollback" in sys.argv:
        print("restored", rollback() or "nothing (no backup)")
    elif "--check" in sys.argv:
        try:
            print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "| latest:", latest()[:7])
        except UpdateError as e:
            print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "|", e)
    else:
        out = check_and_apply(cfg)
        print(out or (LAST.get("message") or "up to date"))
