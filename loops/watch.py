"""Watch loops: poll something cheap and local, tell the user when it happens, then stop.

Kinds: watch_download, watch_process, watch_battery, watch_net. No model calls, stdlib only (psutil if present).
Every probe is an injectable callable, so tests need no real filesystem, process table or network.
The poll interval backs off exponentially while nothing changes (base -> max 60 s) and snaps back on a change.
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import threading
from typing import Callable

from .runtime import Driver, LoopError

WATCH_KINDS = ("watch_download", "watch_process", "watch_battery", "watch_net")
WATCH_MAX_S = 28800
BACKOFF = 1.6
MAX_INTERVAL = 60.0
PARTIAL_EXT = (".part", ".crdownload", ".download", ".tmp", ".partial", ".opdownload")
STABLE_CHECKS = 3


def _num(x, default: float) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---- default probes (stdlib; psutil when present) -------------------------------------------------------------
def probe_path(path: str) -> dict:
    """{'exists','size','partial'}: a folder's size ignores partial downloads but reports that some exist."""
    path = os.path.expanduser(str(path))
    if not os.path.exists(path):
        return {"exists": False, "size": 0, "partial": False}
    if os.path.isfile(path):
        return {"exists": True, "size": os.stat(path).st_size, "partial": path.lower().endswith(PARTIAL_EXT)}
    size, partial = 0, False
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if not e.is_file():
                        continue
                    if e.name.lower().endswith(PARTIAL_EXT):
                        partial = True
                        continue
                    size += e.stat().st_size
                except OSError:
                    continue
    except OSError:
        return {"exists": False, "size": 0, "partial": False}
    return {"exists": True, "size": size, "partial": partial}


def probe_process(pid: int | None = None, name: str | None = None) -> dict:
    """{'alive': bool, 'code': int|None}. The exit code is only known for our own children."""
    try:
        import psutil  # type: ignore
    except ImportError:
        psutil = None
    if pid and int(pid) <= 0:
        raise ValueError("bad pid")
    if pid:
        try:
            done, status = os.waitpid(int(pid), os.WNOHANG)  # only works for a child of ours
            if done:
                return {"alive": False, "code": os.waitstatus_to_exitcode(status)}
            return {"alive": True, "code": None}
        except (ChildProcessError, OSError, AttributeError):
            pass
        if psutil:
            return {"alive": bool(psutil.pid_exists(int(pid))), "code": None}
        if sys.platform == "win32":
            return {"alive": _win_pid_alive(int(pid)), "code": None}
        return {"alive": os.path.exists(f"/proc/{int(pid)}") or _kill0(int(pid)), "code": None}
    want = str(name or "").lower()
    if psutil:
        for p in psutil.process_iter(["name"]):
            if want in (p.info.get("name") or "").lower():
                return {"alive": True, "code": None}
        return {"alive": False, "code": None}
    if sys.platform == "win32":
        return {"alive": _win_name_alive(want), "code": None}
    try:
        for d in os.listdir("/proc"):
            if d.isdigit():
                try:
                    with open(f"/proc/{d}/comm", encoding="utf-8") as f:
                        if want in f.read().strip().lower():
                            return {"alive": True, "code": None}
                except OSError:
                    continue
    except OSError:
        raise RuntimeError("no way to list processes here")
    return {"alive": False, "code": None}


def _win_pid_alive(pid: int) -> bool:
    """Windows: OpenProcess + GetExitCodeProcess (never os.kill: signal 0 is CTRL_C_EVENT there)."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32  # type: ignore[attr-defined]
    k.OpenProcess.restype = wintypes.HANDLE
    h = k.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.GetLastError() == 5        # access denied: it exists
    try:
        code = wintypes.DWORD()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259   # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


def _win_name_alive(want: str) -> bool:
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=5,
                             creationflags=0x08000000, encoding="utf-8").stdout     # CREATE_NO_WINDOW
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("no way to list processes here")
    return any(want in line.split('","')[0].strip('"').lower() for line in out.splitlines() if line)


def _kill0(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def probe_log(path: str, offset: int) -> tuple[str, int]:
    """New text appended to a log since `offset` (a shrunk file restarts from 0)."""
    path = os.path.expanduser(path)
    try:
        size = os.stat(path).st_size
    except OSError:
        return "", offset
    if size < offset:
        offset = 0
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(1 << 20)
    return data.decode("utf-8", "replace"), offset + len(data)


def probe_battery() -> dict | None:
    """{'percent': float, 'charging': bool} or None when there is no battery."""
    try:
        import psutil  # type: ignore
        b = psutil.sensors_battery()
        if b is not None:
            return {"percent": float(b.percent), "charging": bool(b.power_plugged)}
    except Exception:  # noqa: BLE001
        pass
    try:
        for d in sorted(os.listdir("/sys/class/power_supply")):
            base = f"/sys/class/power_supply/{d}"
            if d.upper().startswith("BAT") and os.path.exists(base + "/capacity"):
                with open(base + "/capacity", encoding="utf-8") as f:
                    pct = float(f.read().strip())
                with open(base + "/status", encoding="utf-8") as f:
                    st = f.read().strip().lower()
                return {"percent": pct, "charging": st in ("charging", "full")}
    except OSError:
        pass
    return None


def probe_net(target: str = "1.1.1.1:53", timeout: float = 2.0) -> bool:
    host, _, port = str(target).rpartition(":")
    if not host:
        host, port = str(target), "53"
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


# ---- drivers --------------------------------------------------------------------------------------------------
class WatchDriver(Driver):
    """Shared plumbing: interval + backoff, notify, hit-then-stop (or keep going when params['repeat'])."""
    icon = "watch"
    base_interval = 2.0
    default_max_interval = MAX_INTERVAL    # news can be this late once nothing has changed for a while

    def __init__(self, registry=None, notify: Callable[[str], None] | None = None, probe=None) -> None:
        self.registry, self.notify, self.probe = registry, notify, probe
        self.interval = self.base_interval
        self.base = self.base_interval
        self.max_interval = MAX_INTERVAL
        self.detail = ""
        self.hits = 0
        self._lock = threading.Lock()

    def start(self, loop) -> None:
        p = loop.params
        self.base = max(0.05, _num(p.get("interval"), self.base_interval))
        self.max_interval = max(self.base, _num(p.get("max_interval"), self.default_max_interval))
        self.interval = self.base
        loop.limits.setdefault("max_s", WATCH_MAX_S)
        self.setup(loop)

    def setup(self, loop) -> None: ...

    def check(self, loop) -> tuple[bool, str]:
        """Return (changed, hit_text); hit_text non-empty = the thing happened. Raises LoopError to give up."""
        raise NotImplementedError

    def tick(self, loop):
        changed, hit = self.check(loop)
        if changed:
            self.interval = self.base
        else:
            self.interval = min(self.max_interval, self.interval * BACKOFF)
        if hit:
            self.hits += 1
            self._say(hit)
            if not loop.params.get("repeat"):
                self._done(loop, hit)
                return 1.0
            self.interval = self.base
        return self.interval

    def _say(self, text: str) -> None:
        if self.notify:
            try:
                self.notify(text)
            except Exception:  # noqa: BLE001
                pass

    def _done(self, loop, what: str) -> None:
        if self.registry is not None:
            self.registry.stop(loop, f"done: {what}")

    def adjust(self, loop, op, amount=None) -> dict:
        return {}

    def status(self, loop) -> dict:
        return {"speed": None, "detail": self.detail}


class WatchDownload(WatchDriver):
    kind = "watch_download"
    label = "watching a download"
    icon = "download"
    base_interval = 2.0
    default_max_interval = 5.0

    def setup(self, loop) -> None:
        self.path = str(loop.params.get("path") or "")
        if not self.path:
            raise LoopError("which folder or file should I watch?")
        self.checks = int(loop.params.get("stable_checks") or STABLE_CHECKS)
        self.last: int | None = None
        self.stable = 0
        self.name = os.path.basename(self.path.rstrip("/\\")) or self.path

    def check(self, loop):
        r = (self.probe or probe_path)(self.path)
        if not r.get("exists"):
            self.last, self.stable = None, 0
            self.detail = "waiting for it to appear"
            return False, ""
        size = int(r.get("size", 0))
        changed = self.last is None or size != self.last
        self.last = size
        if changed or r.get("partial") or size <= 0:
            self.stable = 0
            self.detail = "downloading" if size else "waiting"
            return changed, ""
        self.stable += 1
        self.detail = f"stable {self.stable}/{self.checks}"
        if self.stable >= self.checks:
            return False, f"{self.name} has finished downloading"
        return False, ""


class WatchProcess(WatchDriver):
    kind = "watch_process"
    label = "watching a process"
    icon = "process"
    base_interval = 2.0
    default_max_interval = 10.0

    def __init__(self, registry=None, notify=None, probe=None, log_probe=None) -> None:
        super().__init__(registry, notify, probe)
        self.log_probe = log_probe

    def setup(self, loop) -> None:
        p = loop.params
        self.pid = int(p["pid"]) if p.get("pid") not in (None, "") else None
        self.pname = str(p.get("name") or "")
        self.log = str(p.get("log") or "")
        pat = str(p.get("pattern") or p.get("regex") or "")
        try:
            self.rx = re.compile(pat) if pat else (re.compile(r"BUILD SUCCESS") if self.log else None)
        except re.error as e:
            raise LoopError(f"bad pattern: {e}")
        if not (self.pid or self.pname or self.log):
            raise LoopError("which process or log should I watch?")
        self.offset = 0
        self.seen = False
        self.what = self.pname or (f"process {self.pid}" if self.pid else os.path.basename(self.log))
        if self.log and self.log_probe is None:
            try:   # start from the end: only new lines count
                self.offset = os.stat(os.path.expanduser(self.log)).st_size
            except OSError:
                self.offset = 0

    def check(self, loop):
        changed = False
        if self.log and self.rx is not None:
            text, new = (self.log_probe or probe_log)(self.log, self.offset)
            changed = new != self.offset
            self.offset = new
            m = self.rx.search(text or "")
            if m:
                return True, f"{self.what}: {m.group(0)}"
        if self.pid or self.pname:
            r = (self.probe or probe_process)(self.pid, self.pname)
            if r.get("alive"):
                self.seen = True
                self.detail = "running"
                return changed, ""
            if self.seen or self.pid:
                code = r.get("code")
                tail = "" if code is None else (" successfully" if code == 0 else f" with exit code {code}")
                return True, f"{self.what} has finished{tail}"
            self.detail = "waiting for it to start"
        return changed, ""


class WatchBattery(WatchDriver):
    kind = "watch_battery"
    label = "watching the battery"
    icon = "battery"
    base_interval = 10.0

    def setup(self, loop) -> None:
        p = loop.params
        self.below = str(p.get("direction") or "below").lower() != "above"
        self.threshold = _num(p.get("threshold"), 20.0 if self.below else 90.0)
        self.band = max(0.0, _num(p.get("hysteresis"), 5.0))
        self.armed = True
        self.last: float | None = None
        if self._read() is None:
            raise LoopError("no battery found")

    def _read(self):
        return (self.probe or probe_battery)()

    def check(self, loop):
        r = self._read()
        if r is None:
            return False, ""
        pct, charging = float(r["percent"]), bool(r.get("charging"))
        changed = self.last is None or abs(pct - self.last) >= 1.0
        if self.last is None or changed:
            self.last = pct
        self.detail = f"{pct:g}%" + (" charging" if charging else "")
        crossed = pct <= self.threshold if self.below else pct >= self.threshold
        if self.armed:
            if crossed and not (self.below and charging):
                self.armed = False
                word = "dropped to" if self.below else "reached"
                return True, f"battery {word} {pct:g} percent"
        else:  # re-arm only once clear of the threshold by the hysteresis band
            clear = pct >= self.threshold + self.band if self.below else pct <= self.threshold - self.band
            if clear:
                self.armed = True
        return changed, ""


class WatchNet(WatchDriver):
    kind = "watch_net"
    label = "watching the connection"
    icon = "network"
    base_interval = 5.0

    def setup(self, loop) -> None:
        self.target = str(loop.params.get("target") or "1.1.1.1:53")
        self.until = str(loop.params.get("until") or "").lower()   # "up", "down" or "" (any change)
        self.state: bool | None = None

    def check(self, loop):
        up = bool((self.probe or probe_net)(self.target))
        self.detail = "online" if up else "offline"
        prev, self.state = self.state, up
        if prev is None:
            if self.until and (self.until == "up") == up:
                return True, "the connection is " + self.detail
            return True, ""
        if up == prev:
            return False, ""
        if self.until and (self.until == "up") != up:
            return True, ""
        return True, "the connection is back" if up else "the connection went down"


def register(registry, notify: Callable[[str], None] | None = None, probes: dict | None = None) -> None:
    """Add the four watch kinds to `registry`. probes: optional {kind: callable} overrides (tests, ports)."""
    probes = probes or {}
    classes = {"watch_download": WatchDownload, "watch_process": WatchProcess,
               "watch_battery": WatchBattery, "watch_net": WatchNet}
    for kind, cls in classes.items():
        def factory(cls=cls, kind=kind):
            if cls is WatchProcess:
                return cls(registry, notify, probes.get(kind), probes.get("watch_process_log"))
            return cls(registry, notify, probes.get(kind))
        registry.drivers[kind] = factory
        registry.kind_defaults.setdefault(kind, {}).setdefault("max_s", WATCH_MAX_S)
