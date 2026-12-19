"""JobStore: atomic JSON persistence for scheduler jobs, safe across threads and processes.

File: <state>/jobs.json = {"version":1,"jobs":[...]}. Writes go temp file -> fsync -> os.replace, with a .bak copy of the
previous file. A lock file (jobs.lock, fcntl / msvcrt) serialises writers across processes (the OS-wake `--run-job`
process is a second writer); every transaction re-reads the file if another process changed it.
Reads return deep copies, so callers never mutate live state by accident.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import shutil
import sys
import threading
import time
from typing import Any, Callable, Iterable, Optional

from . import model
from .model import Job, LIVE_STATES, State, TERMINAL_STATES, ValidationError

if sys.platform.startswith("win"):
    import msvcrt
else:
    import fcntl


class LimitError(ValidationError):
    """Too many live jobs."""


class StoreVersionError(RuntimeError):
    """jobs.json was written by a newer Nimbus; refuse to touch it."""


def default_state_dir() -> str:
    """Same location as quick.STATE, without importing quick (heavy, side effects)."""
    env = os.environ.get("NIMBUS_STATE_DIR")
    if env:
        return env
    home = os.path.expanduser("~")
    if sys.platform.startswith("win"):
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local"), "nimbus", "state")
    return os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(home, ".local", "state")), "nimbus")


_ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_NUM_FIELDS = ("created_at", "next_run", "last_run", "pause_until", "finished_at", "last_claim")
_TRIG_NUM = ("at", "dtstart", "until", "count", "interval_s")


def _isnum(v: Any) -> bool:
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e13)


def sane(j: Job) -> bool:
    """A record from disk that the engine can compare, sort and format without raising. Anything else is dropped on
    load: one hand-edited or half-written job must never stop every other job from firing."""
    if not isinstance(j.id, str) or not _ID_OK.match(j.id):
        return False
    if not all(isinstance(getattr(j, f), str) for f in ("name", "request", "tz")):
        return False
    if not all(_isnum(getattr(j, f)) for f in _NUM_FIELDS):
        return False
    t = j.trigger
    if not all(_isnum(getattr(t, f)) for f in _TRIG_NUM):
        return False
    if t.rrule is not None and not isinstance(t.rrule, str):
        return False
    if t.event is not None and not isinstance(t.event, dict):
        return False
    return isinstance(j.history, list) and isinstance(j.risk, list)


class _FileLock:
    def __init__(self, path: str) -> None:
        self.path = path
        self._fh: Any = None
        self._depth = 0

    def acquire(self) -> None:
        if self._depth:
            self._depth += 1
            return
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        fh = open(self.path, "a+b")
        if sys.platform.startswith("win"):
            fh.seek(0)
            while True:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        self._fh = fh
        self._depth = 1

    def release(self) -> None:
        self._depth -= 1
        if self._depth:
            return
        fh, self._fh = self._fh, None
        try:
            if sys.platform.startswith("win"):
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


class JobStore:
    def __init__(self, path: Optional[str] = None, clock: Callable[[], float] = time.time) -> None:
        self.dir = os.path.dirname(path) if path else default_state_dir()
        self.path = path or os.path.join(self.dir, "jobs.json")
        self.clock = clock
        self._rlock = threading.RLock()
        self._flock = _FileLock(os.path.join(self.dir, "jobs.lock"))
        self._jobs: dict[str, Job] = {}
        self._frag: dict[str, tuple] = {}  # job id -> (version, json) for _save
        self._sig: Optional[tuple] = None
        self._cbs: list[Callable[[], None]] = []
        self._dirty = False
        self.recovered: Optional[str] = None  # None | "backup" | "empty" (set when a corrupt file was quarantined)
        with self._txn():
            pass  # initial load (also prunes)

    # ---- low level -------------------------------------------------------------------------------------------
    def _stat_sig(self) -> Optional[tuple]:
        try:
            st = os.stat(self.path)
            return (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            return None

    def _read_file(self, path: str) -> dict[str, Job]:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
            raise ValueError("not a jobs file")
        if int(data.get("version", 1)) > model.SCHEMA_VERSION:
            raise StoreVersionError(f"jobs.json is version {data.get('version')}, this Nimbus understands {model.SCHEMA_VERSION}")
        out: dict[str, Job] = {}
        for rec in data["jobs"]:
            try:
                j = Job.from_dict(rec)
                if not sane(j):
                    continue
                out[j.id] = j
            except (ValidationError, AttributeError, TypeError, ValueError, KeyError):
                continue  # one bad record (a string, null, wrong types) must not lose the rest
        return out

    def _load(self) -> None:
        self._frag.clear()
        sig = self._stat_sig()
        if sig is None:
            self._jobs, self._sig = {}, None
            return
        try:
            self._jobs = self._read_file(self.path)
        except StoreVersionError:
            raise
        except (OSError, ValueError, json.JSONDecodeError):
            self._quarantine()
        else:
            self._sig = sig

    def _quarantine(self) -> None:
        bad = os.path.join(self.dir, f"jobs.corrupt-{int(self.clock())}")
        with contextlib.suppress(OSError):
            os.replace(self.path, bad)
        bak = self.path + ".bak"
        try:
            self._jobs = self._read_file(bak)
            self.recovered = "backup"
        except (OSError, ValueError, json.JSONDecodeError, StoreVersionError):
            self._jobs = {}
            self.recovered = "empty"
        self._dirty = True  # rewrite a clean file on txn exit
        self._sig = None

    def _save(self) -> None:
        os.makedirs(self.dir, exist_ok=True)
        if os.path.exists(self.path):
            with contextlib.suppress(OSError):
                shutil.copy2(self.path, self.path + ".bak")
        tmp = f"{self.path}.tmp{os.getpid()}"
        # Each job's JSON is cached under its version: saving after one change re-encodes one job, not all of them
        # (1,000 jobs x 2,000 saves was O(n^2) and took a minute). _touch bumps the version on every mutation.
        cache, frags = self._frag, []
        for jid, j in self._jobs.items():
            c = cache.get(jid)
            if c is None or c[0] != j.version:
                c = cache[jid] = (j.version, json.dumps(j.to_dict(), sort_keys=True, separators=(",", ":")))
            frags.append(c[1])
        for jid in [k for k in cache if k not in self._jobs]:
            del cache[jid]
        data = '{"jobs":[' + ",".join(frags) + '],"version":' + str(model.SCHEMA_VERSION) + "}"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        self._sig = self._stat_sig()

    @contextlib.contextmanager
    def _txn(self, write: bool = True):
        """Thread lock + cross-process lock; reload if the file changed; save on exit if mutated."""
        notify = False
        with self._rlock:
            self._flock.acquire()
            try:
                if self._stat_sig() != self._sig:
                    self._load()
                if write:
                    self._prune_locked()
                try:
                    yield
                except BaseException:
                    self._dirty = False  # roll back: memory must match disk again
                    self._sig = None
                    with contextlib.suppress(Exception):
                        self._load()
                    raise
                if write and self._dirty:
                    self._save()
                    self._dirty = False
                    notify = True
            finally:
                self._flock.release()
        if notify:
            self._fire_change()

    def _touch(self, job: Job) -> None:
        job.version += 1
        self._dirty = True

    def _prune_locked(self) -> None:
        now = self.clock()
        for jid, j in list(self._jobs.items()):
            if j.state in TERMINAL_STATES and now - (j.finished_at or j.created_at or now) > model.PRUNE_AFTER_S:
                del self._jobs[jid]
                self._dirty = True

    def _fire_change(self) -> None:
        for cb in list(self._cbs):
            try:
                cb()
            except Exception:
                pass  # a bad listener must not break persistence

    # ---- queries ---------------------------------------------------------------------------------------------
    def on_change(self, cb: Callable[[], None]) -> None:
        self._cbs.append(cb)

    def all(self, states: Optional[Iterable[State]] = None) -> list[Job]:
        with self._txn(write=False):
            want = set(states) if states is not None else None
            return [copy.deepcopy(j) for j in self._jobs.values() if want is None or j.state in want]

    def get(self, job_id: str) -> Optional[Job]:
        with self._txn(write=False):
            j = self._jobs.get(job_id)
            return copy.deepcopy(j) if j else None

    def live_count(self) -> int:
        with self._txn(write=False):
            return sum(1 for j in self._jobs.values() if j.state in LIVE_STATES)

    def find(self, query: str = "", states: Optional[Iterable[State]] = None) -> list[Job]:
        """Jobs whose id equals query, or whose name/request contains every query word (case-insensitive)."""
        q = (query or "").strip().lower()
        words = q.split()
        out = []
        for j in self.all(states):
            hay = f"{j.name} {j.request}".lower()
            if not q or j.id == q or all(w in hay for w in words):
                out.append(j)
        return out

    def snapshot(self) -> list[dict]:
        """Live jobs as dicts, soonest first (event jobs last). Input for UI payload builders."""
        jobs = [j for j in self.all() if j.live]
        jobs.sort(key=lambda j: (j.next_run is None, j.next_run or 0, j.created_at))
        return [j.to_dict() for j in jobs]

    # ---- mutations -------------------------------------------------------------------------------------------
    def new_id(self) -> str:
        with self._txn(write=False):
            while True:
                i = model.new_id()
                if i not in self._jobs:
                    return i

    def add(self, job: Job) -> Job:
        job.validate()
        with self._txn():
            if job.id in self._jobs:
                raise ValidationError(f"job id {job.id} already exists")
            if job.live and sum(1 for j in self._jobs.values() if j.state in LIVE_STATES) >= model.MAX_ACTIVE:
                raise LimitError(f"you already have {model.MAX_ACTIVE} scheduled jobs")
            if not job.created_at:
                job.created_at = self.clock()
            self._jobs[job.id] = copy.deepcopy(job)
            self._touch(self._jobs[job.id])
            return copy.deepcopy(self._jobs[job.id])

    def mutate(self, job_id: str, fn: Callable[[Job], Any]) -> Optional[Job]:
        """Apply fn(job) to the stored job under the lock. Returns the updated copy, or None if missing."""
        with self._txn():
            j = self._jobs.get(job_id)
            if j is None:
                return None
            fn(j)
            self._touch(j)
            return copy.deepcopy(j)

    def update(self, job_id: str, **fields: Any) -> Optional[Job]:
        def apply(j: Job) -> None:
            for k, v in fields.items():
                if not hasattr(j, k):
                    raise AttributeError(f"Job has no field {k}")
                setattr(j, k, v)
        return self.mutate(job_id, apply)

    def delete(self, job_id: str) -> bool:
        with self._txn():
            if job_id in self._jobs:
                del self._jobs[job_id]
                self._frag.pop(job_id, None)
                self._dirty = True
                return True
            return False

    def claim(self, job_id: str, occurrence: float) -> bool:
        """Atomically claim one occurrence. True for the first caller (any process), False for the loser."""
        with self._txn():
            j = self._jobs.get(job_id)
            if j is None:
                return False
            if j.last_claim is not None and j.last_claim >= occurrence:
                return False
            j.last_claim = occurrence
            self._touch(j)
            return True

    def reload(self) -> None:
        with self._rlock:
            self._sig = None
            self._load()
            if self._dirty:
                self._save()
                self._dirty = False
