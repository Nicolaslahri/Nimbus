"""The camera ledger: counters about camera use, never content.

What it keeps, per feature per day: how many leases opened, total seconds, seconds of those that sent frames to a
cloud model, and when the feature last used the camera. Nothing else: no frames, no purposes, no names of people, no
times finer than the day except last_used.

It lives in memory. Writing it to ~/.config/nimbus/camera_ledger.json (mode 600) is off by default and only the user
turns it on. "clear camera history" deletes the file and the counters.

It learns about leases from the broker's observer hook (CameraBroker.add_observer).
"""
import datetime
import json
import os
import sys
import threading
import time

from . import paths

KEEP_DAYS = 30
_KEYS = ("feature_id", "date", "leases_opened", "total_seconds", "cloud_seconds", "last_used_ts")


def ledger_path() -> str:
    return os.environ.get("NIMBUS_CAMERA_LEDGER") or os.path.join(paths.config_dir(), "camera_ledger.json")


def _day(ts: float) -> str:
    return datetime.date.fromtimestamp(ts).isoformat()


def _next_midnight(ts: float) -> float:
    d = datetime.date.fromtimestamp(ts) + datetime.timedelta(days=1)
    return datetime.datetime(d.year, d.month, d.day).timestamp()


class Ledger:
    def __init__(self, wall=time.time, persist: bool = False, path: str | None = None) -> None:
        """wall() is the real-world clock (epoch seconds): it dates the rows. Durations come from the broker."""
        self._wall = wall
        self._lock = threading.RLock()
        self._path = path
        self._persist = False
        self._rows: dict = {}    # (feature_id, date) -> row
        self._open: dict = {}    # lease_id -> feature_id, for leases that are live right now
        self._attached = None
        if persist:
            self.set_persist(True)

    # ---------------------------------------------------------------- wiring
    def attach(self, broker) -> None:
        if self._attached is broker:
            return
        self.detach()
        broker.add_observer(self.observe)
        self._attached = broker

    def detach(self) -> None:
        if self._attached is not None:
            try:
                self._attached.remove_observer(self.observe)
            except Exception:  # noqa: BLE001
                pass
            self._attached = None

    def observe(self, ev: dict) -> None:
        kind, fid, lid = ev.get("event"), ev.get("feature_id"), ev.get("lease_id")
        if not isinstance(fid, str) or not fid:
            return
        with self._lock:
            if kind == "open":
                self._open[lid] = fid
                row = self._row(fid, _day(self._wall()))
                row["leases_opened"] += 1
                row["last_used_ts"] = self._wall()
            elif kind == "close":
                self._open.pop(lid, None)
                self._add_time(fid, float(ev.get("seconds") or 0.0), float(ev.get("cloud_seconds") or 0.0))
            else:
                return
            self._prune()
            self._save()

    # ---------------------------------------------------------------- counting
    def _row(self, fid: str, date: str) -> dict:
        return self._rows.setdefault((fid, date), {"feature_id": fid, "date": date, "leases_opened": 0,
                                                   "total_seconds": 0.0, "cloud_seconds": 0.0, "last_used_ts": None})

    def _add_time(self, fid: str, seconds: float, cloud: float) -> None:
        """Share the seconds out over the days the lease covered (it may straddle midnight). Cloud time happens at the
        end of a lease (the first frame is always local), so it fills the later days first."""
        end = self._wall()
        seconds = max(0.0, seconds)
        cloud = min(max(0.0, cloud), seconds)
        start = end - seconds
        parts = []
        t = start
        while True:
            edge = _next_midnight(t)
            if edge >= end:
                parts.append((_day(t), end - t))
                break
            parts.append((_day(t), edge - t))
            t = edge
        for date, secs in reversed(parts):
            c = min(cloud, secs)
            cloud -= c
            row = self._row(fid, date)
            row["total_seconds"] += secs
            row["cloud_seconds"] += c
        self._row(fid, parts[-1][0])["last_used_ts"] = end

    def _prune(self) -> None:
        cutoff = _day(self._wall() - KEEP_DAYS * 86400)
        for k in [k for k in self._rows if k[1] < cutoff]:
            del self._rows[k]

    # ---------------------------------------------------------------- reading
    def active(self) -> list:
        """Feature ids holding a lease right now (sorted, no repeats)."""
        with self._lock:
            return sorted(set(self._open.values()))

    def rows(self) -> list:
        with self._lock:
            return [dict(r) for _, r in sorted(self._rows.items())]

    def summary(self) -> list:
        """One dict per feature, summed over the days kept, most recently used first."""
        with self._lock:
            out: dict = {}
            for r in self._rows.values():
                s = out.setdefault(r["feature_id"], {"feature_id": r["feature_id"], "leases_opened": 0, "total_seconds": 0.0,
                                                     "cloud_seconds": 0.0, "last_used_ts": None})
                s["leases_opened"] += r["leases_opened"]
                s["total_seconds"] += r["total_seconds"]
                s["cloud_seconds"] += r["cloud_seconds"]
                if r["last_used_ts"] is not None and (s["last_used_ts"] is None or r["last_used_ts"] > s["last_used_ts"]):
                    s["last_used_ts"] = r["last_used_ts"]
            for s in out.values():
                s["total_seconds"] = round(s["total_seconds"], 3)
                s["cloud_seconds"] = round(s["cloud_seconds"], 3)
            return sorted(out.values(), key=lambda s: (-(s["last_used_ts"] or 0), s["feature_id"]))

    # ---------------------------------------------------------------- persistence (off by default)
    @property
    def persist(self) -> bool:
        return self._persist

    def _file(self) -> str:
        return self._path or ledger_path()

    def set_persist(self, on: bool) -> None:
        """On: keep a daily rollup in camera_ledger.json (mode 600). Off: delete that file; counters stay in memory."""
        with self._lock:
            on = bool(on)
            if on == self._persist:
                return
            self._persist = on
            if on:
                self._load()
                self._save()
            else:
                self._unlink()

    def _unlink(self) -> None:
        try:
            os.unlink(self._file())
        except OSError:
            pass

    def _load(self) -> None:
        try:
            with open(self._file(), encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return
        days = raw.get("days") if isinstance(raw, dict) else None
        if not isinstance(days, list):
            return
        for d in days:
            if not isinstance(d, dict) or not all(isinstance(d.get(k), str) for k in ("feature_id", "date")):
                continue
            try:
                datetime.date.fromisoformat(d["date"])
                n = int(d.get("leases_opened", 0))
                tot, cl = float(d.get("total_seconds", 0)), float(d.get("cloud_seconds", 0))
                last = d.get("last_used_ts")
                last = float(last) if isinstance(last, (int, float)) and not isinstance(last, bool) else None
            except (TypeError, ValueError):
                continue
            row = self._row(d["feature_id"], d["date"])
            row["leases_opened"] += max(0, n)
            row["total_seconds"] += max(0.0, tot)
            row["cloud_seconds"] += max(0.0, cl)
            if last is not None and (row["last_used_ts"] is None or last > row["last_used_ts"]):
                row["last_used_ts"] = last

    def _save(self) -> None:
        if not self._persist:
            return
        p = self._file()
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = f"{p}.{os.getpid()}.tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"v": 1, "days": [{k: r[k] for k in _KEYS} for _, r in sorted(self._rows.items())]}, f, indent=1)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, p)
        except OSError:
            pass   # the in-memory counters still work

    def clear(self) -> None:
        """Forget every counter and delete the file (leases live right now are still tracked)."""
        with self._lock:
            self._rows.clear()
            self._unlink()


_ledger = None
_ledger_lock = threading.Lock()


def get_ledger() -> Ledger:
    """The process-wide ledger. Persistence follows the ledger_persist option in camera.json (default off)."""
    global _ledger
    with _ledger_lock:
        if _ledger is None:
            from . import config
            _ledger = Ledger(persist=bool(config.load().get("ledger_persist")))
        return _ledger


def _reset_ledger() -> None:
    global _ledger
    with _ledger_lock:
        if _ledger is not None:
            _ledger.detach()
        _ledger = None


# ==================================================================== OS-level cross-check
def scan_video_holders(proc_root: str = "/proc", dev_prefix: str = "/dev/video", platform: str | None = None):
    """Names of processes (not Nimbus) that hold a /dev/video* device open, found through /proc/<pid>/fd.
    Only names are read. None on Windows (no such check there). Unreadable entries are skipped."""
    if (platform or sys.platform) == "win32":
        return None
    me = str(os.getpid())
    names = set()
    try:
        pids = [p for p in os.listdir(proc_root) if p.isdigit()]
    except OSError:
        return []
    for pid in pids:
        fd_dir = os.path.join(proc_root, pid, "fd")
        try:
            held = any(os.readlink(os.path.join(fd_dir, fd)).startswith(dev_prefix) for fd in os.listdir(fd_dir))
        except OSError:
            continue
        if not held or pid == me:
            continue
        try:
            with open(os.path.join(proc_root, pid, "comm"), encoding="utf-8", errors="replace") as f:
                name = f.read().strip()[:40] or "unknown"
        except OSError:
            name = "unknown"
        if not name.lower().startswith("nimbus"):
            names.add(name)
    return sorted(names)


# ==================================================================== self-test
_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"II*\x00", b"MM\x00*")
_SELFTEST_LOCK = threading.Lock()


class _Skip(Exception):
    pass


def _isolated(tmp: str) -> bool:
    """True when consent reads and writes now go to the throwaway folder, not the user's real file."""
    try:
        return os.path.commonpath([os.path.abspath(paths.consent_path()), os.path.abspath(tmp)]) == os.path.abspath(tmp)
    except ValueError:
        return False


def has_image_magic(head: bytes) -> bool:
    return head.startswith(_MAGIC) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")


def scan_for_images(directory: str, limit: int = 5000) -> list:
    """Relative paths of files under directory whose first bytes look like an image. Only headers are read."""
    found, seen = [], 0
    for root, _dirs, files in os.walk(directory):
        for name in files:
            seen += 1
            if seen > limit:
                return found
            full = os.path.join(root, name)
            try:
                if os.path.islink(full):
                    continue
                with open(full, "rb") as f:
                    head = f.read(16)
            except OSError:
                continue
            if has_image_magic(head):
                found.append(os.path.relpath(full, directory))
    return found


def _private(path: str):
    """(ok, note): the file is readable by its owner only. None for ok when there is no file or no mode bits (Windows)."""
    if sys.platform == "win32":
        return None, "file modes are not checked on Windows"
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        return None, "no file yet"
    return mode & 0o077 == 0, f"mode {mode:o}"


def run_selftest(broker_cls=None, capture_cls=None, config_dir: str | None = None, real_broker=None) -> dict:
    """Check the privacy promises against a throwaway broker, a fake capture and a fake clock. Never opens a camera,
    never reads a frame from a real device, touches no consent or kill state of the user (a private consent file and
    private listener lists are swapped in for the duration). Returns {"checks": [{"label","ok","note"}], "passed", "busy"}.

    broker_cls / capture_cls let a test swap in a broken broker or a capture that never closes; the checks must catch it.
    real_broker: the live broker. If a feature holds the camera the test declines to run (busy=True).
    """
    import logging
    import tempfile
    from . import consent, kill
    from .broker import CameraBroker
    from .fakes import FakeCapture, FakeClock

    broker_cls = broker_cls or CameraBroker
    capture_cls = capture_cls or FakeCapture
    cfg_dir = config_dir or paths.config_dir()
    if real_broker is not None and real_broker.is_active():
        return {"checks": [], "passed": False, "busy": True}
    checks: list = []

    def add(label, ok, note=""):
        checks.append({"label": label, "ok": ok, "note": note})

    # --- checks on the real files (before anything is swapped)
    ok, note = _private(paths.consent_path())
    add("Consent file is private (mode 600)", ok if ok is not None else True, note)
    ok, note = _private(ledger_path())
    add("History file is private (mode 600)", ok if ok is not None else True, note)
    try:
        imgs = scan_for_images(cfg_dir) if os.path.isdir(cfg_dir) else []
    except OSError:
        imgs = []
    add("No image files in the Nimbus config folder", not imgs, f"{len(imgs)} found" if imgs else "checked headers only")

    # --- checks on a throwaway broker
    # consent._lock is held for the whole swap: a real 'camera off' or consent change that arrives meanwhile waits for it
    # and then lands on the real files and the real listeners, instead of being written to the throwaway ones and lost.
    with _SELFTEST_LOCK, consent._lock, tempfile.TemporaryDirectory() as tmp:
        old_env = os.environ.get("NIMBUS_CAMERA_CONSENT")
        old_kl, old_cl = list(kill._listeners), list(consent._listeners)
        os.environ["NIMBUS_CAMERA_CONSENT"] = os.path.join(tmp, "consent.json")
        kill._listeners.clear()
        consent._listeners.clear()
        consent._reset_cache()
        broker = None
        handler = None
        log = logging.getLogger("camera")
        old_level = log.level
        try:
            clock, events, caps = FakeClock(), [], []

            def factory(w=640, h=480, fps=15):
                cap = capture_cls(frames=[_marker_frame()], loop=True)
                events.append(("factory", None))
                caps.append(cap)
                return cap

            broker = broker_cls(capture_factory=factory, clock=clock, threaded=False,
                                emit=lambda ev, data: events.append((ev, data)))
            add("Camera is closed when nothing holds it", not caps and not broker.is_active()
                and not broker.stats()["device_open"])

            if not _isolated(tmp):   # never touch the user's real consent or kill switch to test it
                add("Self test is isolated from your settings", False, "skipped: nothing of yours was changed")
                raise _Skip()
            consent.grant("selftest")
            lease = broker.lease("selftest", "self test", fps=5)
            first_ind = next((i for i, (ev, d) in enumerate(events) if ev == "camera" and d.get("active")), None)
            first_open = next((i for i, (ev, _d) in enumerate(events) if ev == "factory"), None)
            add("Indicator is emitted before the camera opens", first_ind is not None
                and (first_open is None or first_ind < first_open))
            for _ in range(30):
                clock.advance(0.1)
                broker.step()
            frame = lease.frame()

            buf = _ListHandler()
            handler = buf
            log.addHandler(handler)
            log.setLevel(logging.DEBUG)
            log.debug("frame %r %s %s", frame, frame, lease)
            log.debug("stats %s", broker.stats())
            add("No frame bytes in the log", frame is not None and not buf.leaks(frame),
                "" if frame is not None else "the fake capture produced no frame")

            lease.close()
            clock.advance(2.0)
            broker.step()
            add("Camera closes after the last lease ends", bool(caps) and all(c.closed for c in caps)
                and not broker.stats()["device_open"])

            lease = broker.lease("selftest", "self test", fps=5)
            kill.trip("selftest")
            tripped = kill.is_tripped()
            dropped = False
            try:
                lease.frame()
            except Exception:  # noqa: BLE001
                dropped = True
            blocked = False
            try:
                broker.lease("selftest", "self test")
            except Exception:  # noqa: BLE001
                blocked = True
            shut = all(c.closed for c in caps) and not broker.is_active()
            kill.clear(confirmed=True)
            cleared = not kill.is_tripped()
            add("Kill switch stops the camera", tripped and dropped and blocked and shut)
            add("Kill switch clears when told to", cleared)
        except _Skip:
            pass
        except Exception as e:  # noqa: BLE001
            add("Self test could run", False, type(e).__name__)
        finally:
            if handler is not None:
                log.removeHandler(handler)
            log.setLevel(old_level)
            if broker is not None:
                broker.shutdown()
            kill._listeners[:] = old_kl
            consent._listeners[:] = old_cl
            if old_env is None:
                os.environ.pop("NIMBUS_CAMERA_CONSENT", None)
            else:
                os.environ["NIMBUS_CAMERA_CONSENT"] = old_env
            consent._reset_cache()
    return {"checks": checks, "passed": all(c["ok"] for c in checks), "busy": False}


class _ListHandler:
    """A logging handler that keeps formatted lines in memory so the test can look for frame bytes."""
    level = 0

    def __init__(self) -> None:
        self.lines: list = []

    def handle(self, record) -> None:
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001
            pass

    def acquire(self): pass
    def release(self): pass
    def createLock(self): pass
    def setLevel(self, level): pass
    def flush(self): pass
    def close(self): pass

    def leaks(self, frame) -> bool:
        text = "\n".join(self.lines)
        data = frame.data
        try:
            row = bytes(data.reshape(-1)[:24].tolist()) if hasattr(data, "reshape") else bytes(data[:24])
        except Exception:  # noqa: BLE001
            row = b""
        needles = [row.hex(), " ".join(str(b) for b in row), ", ".join(str(b) for b in row), "array(", "\\x"]
        return any(n and n in text for n in needles)


def _marker_frame():
    """A frame full of an unmistakable byte pattern, so a leak into a log shows up."""
    pattern = bytes(range(167, 167 + 24)) * 40
    try:
        import numpy as np
        return np.frombuffer(pattern[:24 * 40], np.uint8).reshape(16, 20, 3).copy()
    except ImportError:
        return bytearray(pattern)
