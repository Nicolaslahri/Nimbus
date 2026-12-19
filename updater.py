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

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:  # winfix-r3:updater  `python -I updater.py` leaves the script dir off sys.path
    sys.path.insert(0, str(ROOT))
import win_store  # noqa: E402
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
                           capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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


def apply_pending_venv() -> bool:
    """Swap in the side venv a package update built (see _sync_packages). Only from a process that does not run from
    that venv and only while no Nimbus process does (winfix-r2:updater): the daemon/bar never swaps its own venv, the
    launcher does it before starting Python (`python updater.py --apply-pending`, see prelaunch()). When it cannot,
    the swap stays pending and the next call tries again. True when swapped."""
    if not WIN:
        return False
    v = _venv_dir()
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
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    files = [root / "windows" / "requirements.txt"]
    voice = subprocess.run([str(py), "-c", "import faster_whisper"], capture_output=True, creationflags=flags).returncode == 0
    if voice:
        files.append(root / "windows" / "requirements-voice.txt")
    side = _venv_side(v)
    shutil.rmtree(side, ignore_errors=True)
    _unlink(_venv_marker(v))
    side_py = _venv_python(side)
    try:
        r = subprocess.run([str(uv), "venv", "--python", str(py), "--seed", str(side)],
                           capture_output=True, timeout=600, creationflags=flags)
        ok = r.returncode == 0
        for f in files if ok else ():
            if f.exists():
                r = subprocess.run([str(uv), "pip", "install", "--python", str(side_py), "-r", str(f)],
                                   capture_output=True, timeout=1800, creationflags=flags)
                if r.returncode != 0:
                    ok = False
                    break
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        shutil.rmtree(side, ignore_errors=True)
        return False
    try:
        _venv_marker(v).write_text(side.name + "\n", encoding="utf-8")
    except OSError:
        shutil.rmtree(side, ignore_errors=True)
        return False
    apply_pending_venv()  # no-op while anything runs from the venv (always, from the daemon); the launcher's prelaunch() swaps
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


def _write_text(p: Path, text: str) -> None:
    tmp = p.with_name(p.name + ".new")
    tmp.write_text(text, encoding="utf-8")
    _replace(tmp, p)


def _manifest_files() -> set[str]:
    try:
        return {x for x in MANIFEST.read_text(encoding="utf-8").split("\n") if x}
    except (OSError, ValueError):  # ValueError: a manifest an older build wrote in the Windows ANSI code page
        return set()


def _restore(backup: Path) -> list[str]:
    """Put every file saved in the backup folder back. Also repairs an update that was killed half way (power cut,
    daemon killed): the next run finds the folder and undoes the half-done swap.
    The backup is deleted only when every file went back; otherwise it is kept (the next run retries) and the files
    that could not be restored are returned."""
    failed: list[str] = []
    for src in sorted(backup.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(backup).as_posix()
        if rel == ".created":
            continue
        dst = ROOT / rel
        try:
            if dst.is_file() and _sha(dst) == _sha(src):
                continue  # never changed (or deferred): nothing to put back
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".new")
            shutil.copyfile(src, tmp)
            _replace(tmp, dst)
        except OSError:
            failed.append(rel)
    try:  # files the failed update created that did not exist before
        for rel in (backup / ".created").read_text(encoding="utf-8").split("\n"):
            if rel:
                try:
                    (ROOT / rel).unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    failed.append(rel)
    except OSError:
        pass
    if not failed:
        shutil.rmtree(backup, ignore_errors=True)
    return failed


def _cleanup() -> list[str]:
    """Undo a half-finished earlier update and remove leftovers (.new staging files, .old files moved aside).
    Returns the files that could not be restored (the backup is then kept)."""
    backup = ROOT / BACKUP
    failed = _restore(backup) if backup.exists() else []
    for rel in _manifest_files():
        for suffix in (".old", ".new"):
            _unlink(ROOT / (rel + suffix))
    return failed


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
    apply_pending_venv()
    apply_pending_files()
    stuck = _cleanup()
    if stuck:
        raise OSError("an earlier failed update could not be undone yet, files still locked: " + ", ".join(stuck))
    req = urllib.request.Request(f"https://codeload.github.com/{repo}/zip/{sha}", headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        blob = r.read()
    reqs = ("windows/requirements.txt", "windows/requirements-voice.txt")
    reqs_before = {p: _sha(ROOT / p) for p in reqs}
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
        # Packages first, from the unpacked update and into a side venv: a failure here leaves everything untouched.
        if any(_sha(top / p) not in ("", h) for p, h in reqs_before.items()) and not _sync_packages(top):
            raise OSError("the new packages could not be installed")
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
                _replace_or_defer(tmp_dst, dst)  # atomic per file: a reader sees the old or the new file, never half
                new.add(rel)
        except BaseException as exc:
            _clear_pending()
            failed = _restore(backup)
            if failed:
                raise OSError("update failed and could not be fully undone; the backup is kept in "
                              f"{BACKUP} and restored at the next start. Locked: " + ", ".join(failed)) from exc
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
    applied = 0
    if m == "copy":  # leftovers of an earlier update: locked files and the side venv
        applied = apply_pending_files() + int(apply_pending_venv())
    repo, branch = cfg.get("update_repo", REPO), cfg.get("update_branch", BRANCH)
    if m == "git":
        return "git" if _apply_git(branch) else ""
    if m != "copy":
        return ""
    sha = latest(repo, branch)
    if not sha or sha == version():
        return "pending" if applied else ""
    _apply_copy(sha, repo)
    return sha[:7]


if __name__ == "__main__":  # python updater.py [--check]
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
    elif "--check" in sys.argv:
        print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "| latest:", latest()[:7])
    else:
        print(check_and_apply(cfg) or "up to date")
