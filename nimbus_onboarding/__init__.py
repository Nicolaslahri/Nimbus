"""Nimbus onboarding, daemon side: setup detection, saved progress, and the commands every onboarding part adds.

Layout: detect.py (checks), state.py (onboarding.json), steps.py (the flow). Every other part adds a cmd_<name>.py
here exporting COMMANDS = {name: fn(daemon, payload)} and optionally CHECKS = {id: fn() -> {status, detail, fix}} and
FIXES = {check_id: fn(daemon)}. They are found and imported automatically; a command name that two modules claim (or
that the daemon already owns) is refused with a logged error and the first one wins.

nimbusd.py has a single hook: register(daemon, hooks) once, then handles()/dispatch() in its command loop,
snapshot() for the `ready` payload and on_event() from emit()."""
from __future__ import annotations

import importlib
import json
import os
import pkgutil
import sys
import threading
import time

from . import detect, state as state_mod, steps

# Commands nimbusd already owns; a cmd_*.py may not take them over.
RESERVED = frozenset({"run", "stop", "esc", "confirm", "ext_reload", "job", "card", "bar", "debug", "snap", "heard",
                      "model", "setup", "signin", "apikey", "apikey_remove", "draw_cleared", "keys", "connect",
                      "status", "quit"})
BUILTIN_COMMANDS = ("onboarding", "onboarding_set", "rescan", "setup_fix")
REFRESH_ON = frozenset({"setup", "keys", "models", "connected", "bridge"})  # daemon events that mean "a check may differ"

COMMANDS: dict = {}
CHECKS: dict = {}
FIXES: dict = {}
_hooks: dict = {}


def _log(msg: str) -> None:
    fn = _hooks.get("log")
    try:
        (fn or (lambda m: print(m, file=sys.stderr)))(json.dumps({"ev": "onboarding_log", "data": detect.redact(msg)}))
    except Exception:  # noqa: BLE001
        pass


def load_modules(package_dir: str | None = None, package: str = __name__) -> list[str]:
    """Import every cmd_*.py and merge COMMANDS, CHECKS and FIXES. Returns the module names loaded."""
    COMMANDS.clear(); CHECKS.clear(); FIXES.clear()  # noqa: E702
    loaded = []
    for mod in sorted(m.name for m in pkgutil.iter_modules([package_dir or os.path.dirname(__file__)])
                      if m.name.startswith("cmd_")):
        try:
            module = importlib.import_module(f"{package}.{mod}")
        except Exception as e:  # noqa: BLE001
            _log(f"{mod}: import failed ({type(e).__name__})")
            continue
        loaded.append(mod)
        for name, fn in (getattr(module, "COMMANDS", None) or {}).items():
            if name in COMMANDS:
                _log(f"duplicate command '{name}' in {mod} (already from {COMMANDS[name].__module__.rsplit('.', 1)[-1]}), refused")
            elif name in RESERVED or name in BUILTIN_COMMANDS:
                _log(f"command '{name}' in {mod} is owned by the daemon, refused")
            else:
                COMMANDS[name] = fn
        for cid, fn in (getattr(module, "CHECKS", None) or {}).items():
            if cid in CHECKS or cid in detect.BUILTIN_IDS:
                _log(f"duplicate check '{cid}' in {mod}, refused")
            else:
                CHECKS[cid] = fn
        for cid, fn in (getattr(module, "FIXES", None) or {}).items():
            FIXES.setdefault(cid, fn)
    detect.EXTERNAL.clear()
    detect.EXTERNAL.update(CHECKS)
    return loaded


_scan_gate = threading.Lock()


class Service:
    def __init__(self) -> None:
        self.daemon = None
        self.lock = threading.RLock()
        self.state: dict | None = None
        self.provisional = False
        self.last_sent = None
        self._scanning = threading.Event()
        self._again = False
        self._want_diagnose = False
        self._timer: threading.Timer | None = None

    # ---- plumbing
    @property
    def cfg_dir(self) -> str:
        return _hooks.get("config_dir") or state_mod.config_dir()

    def emit(self, ev: str, data) -> None:
        d = self.daemon
        if d is not None:
            d.emit(ev, data)

    def _ensure_state(self, checks: dict) -> dict:
        """The loaded state, creating or migrating it the first time. A first run that cannot be told apart from an
        existing user yet (brain still being checked) stays in memory until it can."""
        with self.lock:
            if self.state is not None and not self.provisional:
                return self.state
            loaded = state_mod.load(self.cfg_dir)
            if loaded is not None:
                self.state, self.provisional = loaded, False
                if state_mod.upgrade(loaded, steps.FLOW):
                    state_mod.save(loaded, self.cfg_dir)
                return loaded
            brain = (checks.get("brain") or {}).get("status")
            if brain == "checking":
                if self.state is None:
                    self.state, self.provisional = state_mod.fresh(), True
                return self.state
            mig = state_mod.migrate_existing(brain == "ok", state_mod.has_prior_use(self.cfg_dir))
            self.state, self.provisional = mig or state_mod.fresh(), False
            state_mod.save(self.state, self.cfg_dir)
            return self.state

    def compute(self, checks: dict) -> dict:
        """Resolve against `checks`, persisting any change to the state (never while provisional)."""
        with self.lock:
            cur = self._ensure_state(checks)
            obj, new = steps.resolve(checks, cur)
            if new != cur:
                self.state = new
                if not self.provisional:
                    state_mod.save(new, self.cfg_dir)
            return obj

    def publish(self, obj: dict, force: bool = False) -> None:
        blob = json.dumps(obj, sort_keys=True)
        with self.lock:
            if blob == self.last_sent and not force:
                return
            self.last_sent = blob
        self.emit("onboarding", obj)

    # ---- scanning (always in a worker thread)
    def scan(self, ids=None, force: bool = False, diagnose: bool = False) -> None:
        busy = self._scanning

        def work():
            nonlocal force, diagnose, ids
            with _scan_gate:
                if busy.is_set():
                    # a scan is already running: fold this request into its next pass instead of dropping it
                    self._again = True
                    self._want_diagnose = self._want_diagnose or diagnose
                    return
                busy.set()
            try:
                while True:
                    self._again = False
                    detect.run_all(ids, force=force)
                    checks = detect.run_all(force=False)
                    self.publish(self.compute(checks))
                    if diagnose:
                        self.emit("diagnose", diagnostics(checks if not ids else {i: checks[i] for i in ids if i in checks}))
                        diagnose = False
                    if not self._again:
                        break
                    force = True
                    if self._want_diagnose:
                        diagnose, ids, self._want_diagnose = True, None, False
            finally:
                busy.clear()
        threading.Thread(target=work, daemon=True, name="onboarding-scan").start()

    def snapshot(self, wait: float = 0.15) -> dict:
        """The onboarding object for the `ready` payload: waits a moment for a scan, never longer; a late scan
        re-emits `onboarding` when it lands."""
        done = threading.Event()
        box: dict = {}

        def work():
            try:
                box["checks"] = detect.run_all()
            finally:
                done.set()
        threading.Thread(target=work, daemon=True, name="onboarding-snapshot").start()
        done.wait(wait)
        checks = box.get("checks") or detect.cached()
        obj = self.compute(checks)
        if "checks" in box:
            self.last_sent = json.dumps(obj, sort_keys=True)
        else:
            threading.Thread(target=lambda: (done.wait(detect.BUDGET + 1), self.scan()), daemon=True).start()
        return obj

    # ---- events and commands
    def on_event(self, ev: str, data) -> None:
        if ev == "first_win":
            with self.lock:
                cur = self._ensure_state(detect.cached())
                if state_mod.record_win(cur):
                    pass
                steps.apply_op(cur, "complete", "try")
                if not self.provisional:
                    state_mod.save(cur, self.cfg_dir)
            self.publish(self.compute(detect.cached()))
        elif ev in REFRESH_ON and self.daemon is not None:
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(0.3, lambda: (detect.invalidate(), self.scan(force=True)))
            self._timer.daemon = True
            self._timer.start()

    def handles(self, cmd) -> bool:
        return cmd in BUILTIN_COMMANDS or cmd in COMMANDS

    def dispatch(self, daemon, payload: dict) -> None:
        cmd = payload.get("cmd")
        fn = COMMANDS.get(cmd) or getattr(self, "cmd_" + str(cmd), None)

        def run():
            try:
                fn(daemon, payload) if cmd in COMMANDS else fn(payload)
            except Exception as e:  # noqa: BLE001
                _log(f"command {cmd} failed ({type(e).__name__})")
                daemon.emit("error", {"cmd": cmd, "code": "unknown", "detail": type(e).__name__})
        threading.Thread(target=run, daemon=True, name=f"onboarding-{cmd}").start()

    def cmd_onboarding(self, payload: dict) -> None:
        self.publish(self.compute(detect.run_all()), force=True)

    def cmd_onboarding_set(self, payload: dict) -> None:
        op, sid = str(payload.get("op", "")), payload.get("id")
        with self.lock:
            cur = self._ensure_state(detect.cached())
            known = steps.apply_op(cur, op, str(sid) if sid else None)
            if known and not self.provisional:
                state_mod.save(cur, self.cfg_dir)
        if not known:
            self.emit("error", {"cmd": "onboarding_set", "code": "unknown", "detail": f"unknown op {op[:20]}"})
            return
        self.publish(self.compute(detect.cached()))
        if op == "reset":
            self.scan(force=True)

    def cmd_rescan(self, payload: dict) -> None:
        ids = [i for i in (payload.get("ids") or []) if i in detect.ALL_IDS or i in CHECKS] or None
        detect.invalidate(ids)
        self.scan(ids, force=True, diagnose=True)

    def cmd_setup_fix(self, payload: dict) -> None:
        fid = str(payload.get("id", ""))
        fn = FIXES.get(fid)
        ok, code = False, None
        try:
            if fn:
                fn(self.daemon)
                ok = True
            elif fid == "signin" and _hooks.get("signin"):
                r = _hooks["signin"]()
                ok = r in (None, "ok")
                code = None if ok else "signin_failed"
            elif fid in ("rescan_servers", "local_servers"):
                detect.invalidate(["local_servers", "brain"])
                ok = True
            else:
                code = "unknown"
        except Exception as e:  # noqa: BLE001
            _log(f"fix {fid} failed ({type(e).__name__})")
            code = "unknown"
        self.emit("setup_fix", {"id": fid, "ok": ok, **({"code": code} if code else {})})
        detect.invalidate()
        self.scan(force=True)


def diagnostics(checks: dict) -> dict:
    items = [{"id": i, "status": r["status"], "detail": r.get("detail", ""), "fix": r.get("fix")} for i, r in checks.items()]
    summary = {}
    for it in items:
        summary[it["status"]] = summary.get(it["status"], 0) + 1
    return {"checks": items, "summary": summary}


SERVICE = Service()


# ---- the public API nimbusd and the parts use
def register(daemon, hooks: dict | None = None, load: bool = True) -> None:
    """Called once by the daemon: hooks may give config_dir, log (fn(line)), signin (fn() -> 'ok'|message),
    api_keys (fn() -> provider names that have a key), servers (fn() -> number of servers the user added)."""
    _hooks.clear()
    _hooks.update(hooks or {})
    detect.HOOKS.update({k: _hooks[k] for k in ("config_dir", "api_keys", "servers") if k in _hooks})
    if _hooks.get("log_path"):
        detect.HOOKS["log_path"] = _hooks["log_path"]
    SERVICE.daemon = daemon
    SERVICE.state, SERVICE.provisional, SERVICE.last_sent = None, False, None
    SERVICE._scanning, SERVICE._again, SERVICE._want_diagnose = threading.Event(), False, False
    if load:
        load_modules()
    else:
        COMMANDS.clear(); CHECKS.clear(); FIXES.clear(); detect.EXTERNAL.clear()  # noqa: E702


def run_check(cid: str, force: bool = False) -> dict:
    return detect.run_check(cid, force)


def run_all(force: bool = False) -> dict:
    return detect.run_all(force=force)


def snapshot(wait: float = 0.15) -> dict:
    return SERVICE.snapshot(wait)


def handles(cmd) -> bool:
    return SERVICE.handles(cmd)


def dispatch(daemon, payload: dict) -> None:
    SERVICE.dispatch(daemon, payload)


def on_event(ev: str, data) -> None:
    SERVICE.on_event(ev, data)
