"""First wins: sample commands for the Try step, and detection of the user's first real success.

Commands (plan section 9):
  tryit_chips   -> event `tryit` {chips[{id, label, needs, run}]}, from the setup check results; also starts watching runs.
  tryit_stop    the Try step was left; stop reporting run outcomes to it (wins are still counted, see below).

Events out:
  tryit {chips, last{n, id, ok, wins}}   after every watched run: whether it really worked (the Try step shows the win
                                          banner from this; the router already forwards `tryit`, so no new event name).
  first_win {id, ms}                     once: the first successful run while onboarding is open or within ten minutes
                                          after it finished. nimbus_onboarding.Service stores firstWinAt/timeToWinMs on this
                                          event; later wins only raise winsCount (here, through state.record_win).
Nothing here ever leaves the machine, and nothing here produces a result: a chip only fills the normal `run` path.

How runs are seen: the daemon's `run` command starts a Task through Daemon.start() and ends it with an `exit` event
({ok, ms}). install_hooks() wraps those two so this module sees them without any change to nimbusd.py (the same two calls
are exposed as observe_command / observe_event for a native hook). A win is a real `exit` with ok true after a real run.
"""
from __future__ import annotations

import importlib
import json
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CATALOG_PATH = Path(__file__).with_name("chips_catalog.json")

WIN_WINDOW_S = 600       # a win counts for ten minutes after the wizard finished
ARM_TTL_S = 300          # a run that never ends is forgotten after five minutes

_lock = threading.RLock()
_armed: dict | None = None            # {"text", "chip", "at"}
_watching = False                     # the Try step is open and wants outcomes
_finished_at: float | None = None     # epoch seconds: onboarding went to `done` while this daemon ran
_last_phase: str | None = None
_seq = 0
_chips_cache: list = []
_clock = time.time                    # tests replace this


# ---------------------------------------------------------------- state (nimbus_onboarding's own store)

class ServiceStore:
    """The live onboarding state, through the package Service (the one writer of onboarding.json)."""

    def __init__(self):
        pkg = importlib.import_module("nimbus_onboarding")
        self.pkg, self.service = pkg, pkg.SERVICE
        self.state_mod, self.detect = pkg.state_mod, pkg.detect

    def snapshot(self) -> dict:
        with self.service.lock:
            return self.state_mod.copy_state(self.service._ensure_state(self.detect.cached()))

    def count_win(self, first: bool, now_ms: int) -> None:
        if first:
            return  # the first_win event is what Service.on_event records (firstWinAt, timeToWinMs, winsCount)
        with self.service.lock:
            cur = self.service._ensure_state(self.detect.cached())
            self.state_mod.record_win(cur, now_ms)
            if not self.service.provisional:
                self.state_mod.save(cur, self.service.cfg_dir)


class MemoryStore:
    """Used when the package service is not there (standalone and tests): same two calls, kept in a dict."""

    def __init__(self, **init):
        self.data = {"phase": "first_run", "welcomeShownAt": None, "firstWinAt": None, "winsCount": 0}
        self.data.update(init)

    def snapshot(self) -> dict:
        return dict(self.data)

    def count_win(self, first: bool, now_ms: int) -> None:
        self.data["winsCount"] = int(self.data.get("winsCount") or 0) + 1
        if first:
            self.data["firstWinAt"] = now_ms
            ws = self.data.get("welcomeShownAt")
            self.data["timeToWinMs"] = max(0, now_ms - ws) if ws else None


_memory = MemoryStore()


def _store():
    try:
        pkg = importlib.import_module("nimbus_onboarding")
        if getattr(pkg.SERVICE, "daemon", None) is not None:
            return ServiceStore()
    except Exception:  # noqa: BLE001
        pass
    return _memory


def _to_epoch(v) -> float | None:
    """Epoch seconds from seconds, milliseconds or an ISO string; None when unknown."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return v / 1000.0 if v > 1e11 else float(v)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def time_to_win_ms(state: dict, now: float) -> int:
    """now minus welcomeShownAt in whole milliseconds (the plan's firstWinAt - welcomeShownAt); 0 when unknown."""
    start = _to_epoch(state.get("welcomeShownAt"))
    return max(0, int(round((now - start) * 1000))) if start is not None else 0


# ---------------------------------------------------------------- daemon access

def _daemon_module():
    for name in ("nimbusd", "__main__"):
        m = sys.modules.get(name)
        if m is not None and hasattr(m, "emit") and hasattr(m, "Daemon"):
            return m
    return None


def _emit(daemon, ev: str, data) -> None:
    fn = getattr(daemon, "emit", None)
    if not callable(fn):
        m = _daemon_module()
        fn = getattr(m, "emit", None) if m else None
    if callable(fn):
        fn(ev, data)


# ---------------------------------------------------------------- catalog and capabilities

def load_catalog(path: Path = CATALOG_PATH) -> list[dict]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for c in raw.get("chips", []):
        if not (isinstance(c, dict) and c.get("id") and c.get("label") and c.get("run")):
            continue
        if c.get("reversible") is not True:   # never offer a chip that is hard to undo
            continue
        out.append(c)
    return out


def _check_status(checks, cid: str) -> str:
    if isinstance(checks, dict):
        v = checks.get(cid)
    else:
        v = next((c for c in (checks or []) if isinstance(c, dict) and c.get("id") == cid), None)
    if isinstance(v, str):
        return v
    return str(v.get("status", "")) if isinstance(v, dict) else ""


def capabilities(checks) -> set[str]:
    """What this machine can do right now, from the setup check results (plan section 5)."""
    caps = set()
    if _check_status(checks, "brain") == "ok":
        caps.add("brain")
    if _check_status(checks, "browser") == "ok":        # extension connected
        caps.add("browser")
    if _check_status(checks, "premiere") == "ok":       # detected, panel installed and connected
        caps.add("premiere")
    if _check_status(checks, "local_servers") == "ok":
        caps.add("local_model")
    if _check_status(checks, "screen_capture") in ("ok", "na"):   # na: this OS has no prompt
        caps.add("screen_capture")
    return caps


def backing_exists(b) -> bool:
    """Does this daemon really have the code that answers the chip's command?"""
    if not isinstance(b, dict):
        return False
    try:
        if b.get("kind") == "attr":
            name = b.get("module", "")
            mod = _daemon_module() if name == "nimbusd" else (sys.modules.get(name) or importlib.import_module(name))
            return mod is not None and hasattr(mod, b.get("attr", "\0"))
        if b.get("kind") == "source":
            p = (REPO / b.get("file", "")).resolve()
            return REPO in p.parents and b.get("text", "\0") in p.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return False
    return False


def chips_for(checks, catalog: list[dict] | None = None, exists=None) -> list[dict]:
    exists = exists or backing_exists
    caps = capabilities(checks)
    out = []
    for c in catalog if catalog is not None else load_catalog():
        needs = list(c.get("needs") or [])
        if not set(needs) <= caps:
            continue
        if not exists(c.get("backing")):
            continue
        out.append({"id": c["id"], "label": c["label"], "needs": needs, "run": c["run"]})
    return out


def _check_results(payload):
    if isinstance(payload, dict) and payload.get("checks") is not None:
        return payload["checks"]
    try:
        return importlib.import_module("nimbus_onboarding.detect").run_all()   # 5 s cache, never a network call
    except Exception:  # noqa: BLE001
        return {}


# ---------------------------------------------------------------- commands

def cmd_tryit_chips(daemon, payload) -> None:
    global _watching, _chips_cache
    chips = chips_for(_check_results(payload))
    with _lock:
        _watching = True
        _chips_cache = chips
    _emit(daemon, "tryit", {"chips": chips})


def cmd_tryit_stop(daemon, payload) -> None:
    global _watching
    with _lock:
        _watching = False


COMMANDS = {"tryit_chips": cmd_tryit_chips, "tryit_stop": cmd_tryit_stop}


# ---------------------------------------------------------------- win detection

def _chip_id_for(text: str, catalog: list[dict] | None = None) -> str:
    t = " ".join(text.lower().split())
    for c in catalog if catalog is not None else load_catalog():
        if " ".join(c["run"].lower().split()) == t:
            return c["id"]
    return "custom"


def _window_open(state: dict) -> bool:
    """Is onboarding open, or did it finish less than ten minutes ago while this daemon ran?"""
    if state.get("phase") != "done":
        return True
    return _finished_at is not None and _clock() - _finished_at <= WIN_WINDOW_S


def arm(text: str) -> bool:
    """A run is starting. Watched only while the Try step is open or a win could still count."""
    global _armed
    with _lock:
        if not _watching and not _window_open(_store().snapshot()):
            _armed = None
            return False
        _armed = {"text": text, "chip": _chip_id_for(text), "at": _clock()}
        return True


def disarm() -> None:
    global _armed
    with _lock:
        _armed = None


def _outcome(daemon, ok: bool) -> bool:
    """The armed run ended. Count a success in the metric when the window is open; tell the Try step either way."""
    global _armed, _seq
    with _lock:
        a, _armed = _armed, None
        if not a or _clock() - a["at"] > ARM_TTL_S:
            return False
        store = _store()
        state = store.snapshot()
        counted = ok and _window_open(state)
        first = counted and not state.get("firstWinAt")
        now = _clock()
        if counted:
            store.count_win(first, int(now * 1000))
        _seq += 1
        last = {"n": _seq, "id": a["chip"], "ok": ok, "wins": int(state.get("winsCount") or 0) + (1 if counted else 0)}
        ms = time_to_win_ms(state, now) if first else 0
        chips = list(_chips_cache)
        watching = _watching
    if first:
        _emit(daemon, "first_win", {"id": a["chip"], "ms": ms})
    if watching or counted:
        _emit(daemon, "tryit", {"chips": chips, "last": last})
    return first


def observe_command(daemon, cmd, payload) -> None:
    if cmd == "run":
        arm(str((payload or {}).get("text") or ""))


def observe_event(daemon, ev, data) -> None:
    global _finished_at, _last_phase
    if ev == "exit" and isinstance(data, dict):
        if data.get("ok") is True:
            _outcome(daemon, True)
        elif data.get("ok") is False:
            _outcome(daemon, False)
    elif ev == "onboarding" and isinstance(data, dict):
        phase = data.get("phase")
        if phase == "done" and _last_phase not in (None, "done"):
            _finished_at = _clock()
        _last_phase = phase


# ---------------------------------------------------------------- hooks into the running daemon (no nimbusd.py change)

def install_hooks(daemon) -> bool:
    """Wrap nimbusd's emit() and daemon.start() once so runs and their `exit` events reach the observers."""
    global _last_phase
    mod = _daemon_module()
    ok = False
    try:
        _last_phase = _store().snapshot().get("phase")
    except Exception:  # noqa: BLE001
        pass
    if mod is not None and not getattr(mod.emit, "_firstwins", False):
        orig = mod.emit

        def emit(ev, data):
            orig(ev, data)
            try:
                observe_event(daemon, ev, data)
            except Exception:  # noqa: BLE001
                pass
        emit._firstwins = True
        mod.emit = emit
        ok = True
    start = getattr(daemon, "start", None)
    if callable(start) and not getattr(start, "_firstwins", False):
        def wrapped(o, *a, **k):
            try:
                observe_command(daemon, "run", o if isinstance(o, dict) else {})
            except Exception:  # noqa: BLE001
                pass
            return start(o, *a, **k)
        wrapped._firstwins = True
        try:
            daemon.start = wrapped
            ok = True
        except Exception:  # noqa: BLE001
            pass
    return ok


def _autoinstall() -> None:
    """Imported by the package loader right after register() set SERVICE.daemon."""
    try:
        d = importlib.import_module("nimbus_onboarding").SERVICE.daemon
        if d is not None:
            install_hooks(d)
    except Exception:  # noqa: BLE001
        pass


if __package__:
    _autoinstall()


def reset_for_tests() -> None:
    global _armed, _finished_at, _last_phase, _watching, _seq, _chips_cache
    _armed, _finished_at, _last_phase, _watching, _seq, _chips_cache = None, None, None, False, 0, []
    _memory.data.update({"phase": "first_run", "welcomeShownAt": None, "firstWinAt": None, "winsCount": 0})
    _memory.data.pop("timeToWinMs", None)
