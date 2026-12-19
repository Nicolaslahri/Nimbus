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
a clean checkout of the branch, so local work is never touched. "auto_update": false turns updating off everywhere.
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
REPO = "Nicolaslahri/Nimbus"
BRANCH = "main"
VERSION_FILE = ROOT / ".version"
MANIFEST = ROOT / ".files"      # files the last update wrote, so files deleted upstream can be deleted here
KEEP = ("windows/fonts/",)      # downloaded at install time, not in the repository
SKIP = ("docs/", "design/", ".github/")  # web page images and build files: not needed by an installed copy
UA = {"User-Agent": "nimbus-updater"}
STATE = ROOT / ".update"        # backups, lock, journal: everything the updater needs to undo an update
HASHES = ROOT / ".filehashes"   # sha256 of each file as the updater wrote it: tells local edits from upstream ones
REQ_FILES = ("requirements.txt", "requirements-voice.txt", "windows/requirements.txt", "windows/requirements-voice.txt",
             "voice/requirements.txt")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_ZIP = 60 * 1024 * 1024        # the repository is a few MB; refuse anything wildly bigger
MAX_UNPACKED = 250 * 1024 * 1024  # zip-bomb guard
MAX_FILES = 5000
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
BRANCH_RE = re.compile(r"^[A-Za-z0-9_./-]{1,100}$")
LAST: dict = {}                 # outcome of the latest check_and_apply, for the daemon's cards (see card())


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


def mode(cfg: dict) -> str:
    """'copy' (installed), 'git' (a checkout that opted in) or '' (no updating)."""
    setting = cfg.get("auto_update")
    if setting is False:
        return ""
    if (ROOT / ".git").exists():
        return "git" if setting is True else ""
    return "copy" if version() else ""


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


def _manifest_files() -> set[str]:
    try:
        return {x for x in MANIFEST.read_text(encoding="utf-8-sig").split("\n") if x}
    except (OSError, ValueError):  # ValueError: a manifest an older build wrote in the Windows ANSI code page
        return set()


def _cleanup_leftovers() -> None:
    """Remove what an earlier update left beside the files it replaced (.new staging files, .old files moved aside)."""
    for rel in _manifest_files():
        for suffix in (".old", ".new"):
            try:
                (ROOT / (rel + suffix)).unlink()
            except OSError:
                pass


def _write_atomic(p: Path, data: bytes, executable: bool = False) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".new")
    tmp.write_bytes(data)
    if executable:
        tmp.chmod(tmp.stat().st_mode | 0o111)
    _replace(tmp, p)  # a running reader sees the old or the new file, never half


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
            _write_atomic(ROOT / rel, files[rel][0], files[rel][1])
        for rel in removed:
            try:
                (ROOT / rel).unlink()
            except OSError:
                pass
        _write_atomic(MANIFEST, "\n".join(sorted(files)).encode())
        _write_atomic(HASHES, json.dumps({r: hashlib.sha256(v[0]).hexdigest() for r, v in files.items()}).encode())
        _write_atomic(VERSION_FILE, (sha + "\n").encode())
    except BaseException as e:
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
def _apply_git(branch: str, res: dict) -> bool:
    g = ["git", "-C", str(ROOT)]

    def run(*a, t=120):
        return subprocess.run(g + list(a), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=t)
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
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "nimbus" / "config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "nimbus" / "config.json"


def check_and_apply(cfg: dict) -> str:
    """Update if there is something newer. Returns the new short version, or '' when nothing changed.
    The outcome (also for failures, which do not raise) is left in LAST for card()."""
    LAST.clear()
    LAST.update(status="current")
    m = mode(cfg)
    repo, branch = cfg.get("update_repo", REPO), cfg.get("update_branch", BRANCH)
    try:
        check_inputs(repo, branch)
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
        if sha == version():
            return ""
        LAST["version"] = sha
        with _Lock():
            _apply_copy(sha, repo, LAST)
        LAST["status"] = "updated"
        return sha[:7]
    except UpdateError as e:
        LAST.update(status=LAST.get("status") if LAST.get("status") == "rolled_back" else "failed", message=str(e))
        return ""
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        LAST.update(status="failed", message=f"update failed: {e}")
        return ""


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
    if "--rollback" in sys.argv:
        print("restored", rollback() or "nothing (no backup)")
    elif "--check" in sys.argv:
        try:
            print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "| latest:", latest()[:7])
        except UpdateError as e:
            print("mode:", mode(cfg) or "off", "| installed:", version()[:7] or "-", "|", e)
    else:
        out = check_and_apply(cfg)
        print(out or (LAST.get("message") or "up to date"))
