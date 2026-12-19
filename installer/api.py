"""The one entry point nimbusd calls. See docs/installer.md.

    looks_like_install(text) -> bool
    run_install(daemon, task, text, emit) -> str      one-line report
    run_uninstall(daemon, task, text, emit) -> str
    undo_last(daemon, task, emit) -> str

Events: "install_progress" {id, name, text, frac} and "install_done" {id, ok, summary, undo}.
Asking: only through task.risk_gate(Action(...)) (safety.risk decides). Tier A/B never prompt; tier C asks once."""
from __future__ import annotations

import re
import sys
import threading
import time

from . import intent as intent_mod
from . import runner
from .backends import discover
from .intent import looks_like_install, looks_like_undo  # noqa: F401 - re-exported
from .ledger import Ledger
from .types import TIER_A, TIER_C, Candidate

__all__ = ["looks_like_install", "looks_like_undo", "run_install", "run_uninstall", "undo_last", "can_undo",
           "install_media_tool"]

ROOT_KINDS = {"pacman", "aur", "choco"}
RECENT_S = 6 * 3600


def os_name() -> str:
    return "windows" if sys.platform.startswith("win") else "linux"


# ---- seams (tests patch these)
def make_ledger() -> Ledger:
    return Ledger()


def make_backends() -> list:
    return discover(os_name())


def make_ctx(daemon, emit, job_id: str, name: str, cancel: threading.Event):
    bridge = getattr(daemon, "bridge", None)
    if bridge is not None and not getattr(bridge, "up", True):
        bridge = None
    extras = {}
    repo = getattr(daemon, "repo_setup", None)
    if repo is not None:
        extras["repo_setup"] = repo
    return runner.RealCtx(emit, job_id, name, extras, bridge, cancel)


def make_ask(daemon, task):
    """prompt -> reply from the model Nimbus already uses; None when there is no way to ask."""
    take = getattr(daemon, "take_answerer", None)
    if take is None:
        return None
    model = getattr(task, "model", None) or getattr(daemon, "model", None) or ""

    def ask(prompt: str):
        brain = take(model)
        try:
            return brain.ask([{"type": "text", "text": prompt}])
        finally:
            try:
                brain.close()
            except Exception:  # noqa: BLE001
                pass
    return ask


def notes(daemon) -> str:
    fn = getattr(sys.modules.get("nimbusd"), "desktop_notes", None)
    try:
        return "; ".join(fn()) if fn else os_name()
    except Exception:  # noqa: BLE001
        return os_name()


# ---- gating
def gate_action(cand: Candidate, user_text: str = "") -> dict:
    root = cand.kind in ROOT_KINDS or bool(cand.meta.get("elevate"))
    return dict(kind="install", target=cand.title or cand.name, source_trust=cand.tier, root=root,
                args={"why": cand.why_tier, "kind": cand.kind, "source": cand.source, "name": cand.name},
                scope="user")


def make_gate(task, text: str):
    """True = go. Policy's Task.risk_gate decides; the fallback applies the same tier rule so a branch without
    safety.risk still behaves: A and B go ahead silently, C asks once and says why."""
    def gate(cand: Candidate) -> bool:
        kw = gate_action(cand, text)
        g = getattr(task, "risk_gate", None)
        if g is not None:
            try:
                from safety.risk import Action
                return bool(g(Action(**kw)))
            except ImportError:
                pass
        if cand.tier == TIER_A or (cand.tier != TIER_C and not kw["root"]):
            return True
        confirm = getattr(task, "confirm", None)
        if confirm is None:
            return False
        why = cand.why_tier or "I could not verify where it comes from"
        return bool(confirm(f"Install {cand.title or cand.name} from {cand.source or cand.kind}? {why}."))
    return gate


def gate_remove(task, name: str, critical: bool, title: str = ""):
    g = getattr(task, "risk_gate", None)
    if g is None:
        confirm = getattr(task, "confirm", None)
        return True if not critical else bool(confirm and confirm(f"Remove {name}? Your system may stop working."))
    try:
        from safety.risk import Action
    except ImportError:
        return True
    # target is the package id (one token), so a title like "Windows Terminal" never trips the OS-critical word list;
    # `critical` already says whether the id itself is something the system needs
    target = name if critical else re.sub(r"\s+", "", name) or name
    return bool(g(Action(kind="uninstall_critical" if critical else "uninstall", target=target, label=f"Removes {title or name}, which the system needs to run" if critical else "",
                         scope="os-critical" if critical else "user")))


# ---- running on a worker thread so a long install never blocks the daemon and can be cancelled
def _work(task, fn):
    box: dict = {}
    cancel = threading.Event()

    def run():
        try:
            box["r"] = fn(cancel)
        except Exception as e:  # noqa: BLE001
            box["e"] = e

    t = threading.Thread(target=run, daemon=True, name="nimbus-install")
    t.start()
    while t.is_alive():
        t.join(0.3)
        if getattr(task, "stopped", False):
            cancel.set()
    if "e" in box:
        raise box["e"]
    return box["r"]


def _current_repo(daemon) -> str:
    """"get that github repo running": the repo in the browser tab the user is looking at."""
    br = getattr(daemon, "bridge", None)
    try:
        st = br.call("state", timeout=3, max=0) or {} if br is not None and getattr(br, "up", False) else {}
    except Exception:  # noqa: BLE001
        return ""
    m = re.search(r"github\.com/([\w.-]+/[\w.-]+)", str(st.get("url", "")))
    return m.group(1) if m else ""


def _report(res: runner.Result) -> str:
    if res.ok:
        return res.summary
    if res.needs_terminal:
        return (f"{res.summary} Run this in a terminal, then tell me: {res.needs_terminal}")
    return res.summary + ((" " + res.detail.splitlines()[-1][:160]) if res.detail and not res.declined else "")


def _finish(emit, job_id: str, res: runner.Result) -> str:
    emit("install_done", {"id": job_id, "ok": res.ok, "summary": _report(res), "undo": bool(res.ok and res.undo)})
    return _report(res) + (' Say "undo that install" to reverse it.' if res.ok and res.undo else "")


def run_install(daemon, task, text: str, emit) -> str:
    job_id = f"i{time.time_ns()}"
    ask = make_ask(daemon, task)
    it = intent_mod.resolve_intent(text, ask, notes(daemon))
    if it.action == "undo":
        return undo_last(daemon, task, emit)
    if it.action == "remove":
        return run_uninstall(daemon, task, text, emit)
    if it.kind_hint == "repo" and not it.queries:
        repo = _current_repo(daemon)
        if repo:
            it.queries = [repo]
            it.goal = repo
    if not it.queries:
        emit("install_done", {"id": job_id, "ok": False, "summary": "What should I install?", "undo": False})
        return "What should I install?"

    def job(cancel):
        ctx = make_ctx(daemon, emit, job_id, it.goal or it.queries[0], cancel)
        inst = runner.Installer(ctx, make_backends(), make_ledger(), make_gate(task, text), ask)
        return inst.install(it)

    res = _work(task, job)
    return _finish(emit, job_id, res)


def run_uninstall(daemon, task, text: str, emit) -> str:
    from . import trust
    job_id = f"i{time.time_ns()}"
    ask = make_ask(daemon, task)
    it = intent_mod.resolve_intent(text, ask, notes(daemon))
    it.action = "remove"
    if looks_like_undo(text):
        it.queries, it.goal = [], ""

    def job(cancel):
        ctx = make_ctx(daemon, emit, job_id, it.goal or "", cancel)
        inst = runner.Installer(ctx, make_backends(), make_ledger(), None, ask)
        undo, rec = inst.find_installed(it)
        if undo is None:
            return runner.Result(False, f"I could not find {it.goal or 'that'} installed here.")
        if not gate_remove(task, undo.name, trust.os_critical(undo.name), undo.note or undo.name):
            return runner.Result(False, f"Okay, I left {undo.note or undo.name} alone.", declined=True)
        return inst.remove(undo, rec)

    return _finish(emit, job_id, _work(task, job))


def can_undo(max_age: float = RECENT_S) -> bool:
    rec = make_ledger().last()
    return bool(rec) and time.time() - float(rec.get("installed_at") or 0) < max_age


def undo_last(daemon, task, emit) -> str:
    job_id = f"i{time.time_ns()}"
    ledger = make_ledger()
    rec = ledger.last()
    if not rec:
        emit("install_done", {"id": job_id, "ok": False, "summary": "I have not installed anything to undo.", "undo": False})
        return "I have not installed anything to undo."

    def job(cancel):
        ctx = make_ctx(daemon, emit, job_id, rec.get("title") or rec.get("name", ""), cancel)
        inst = runner.Installer(ctx, make_backends(), ledger)
        return inst.remove(inst.record(rec), rec)

    return _finish(emit, job_id, _work(task, job))


def install_media_tool(name: str, job, ) -> str:
    """The old install_tool allowlist (ffmpeg, yt-dlp, anton, whisper-small, opencv): same checksummed user-local
    download as before, reached through the installer so there is one front door."""
    import media_tools
    media_tools.ensure(name, job)
    return f"{name} is ready."
