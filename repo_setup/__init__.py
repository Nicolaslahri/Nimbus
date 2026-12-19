"""Set up a GitHub repo on this PC: find it, show a plan, install in isolation, verify, leave a launcher.

Public API (the daemon only touches `Service`):
    svc = Service(emit, settings_dict, services=None)
    svc.act({"what": "setup", "text": "..."})            -> str   (starts a job card; returns at once)
    svc.act({"what": "run|stop|status|list", "name": ...}) -> str
    svc.match(text)                                      -> action dict or None (quick route)
    svc.handle_cmd(obj)                                  -> bool  (UI answers: repo_plan, repo_pick, secret, elevate_done, app, confirm)
"""
from __future__ import annotations

import re

from . import phrases
from .config import Settings
from .interact import Interact
from .jobs import SetupJobs
from .model import AppRecord, Plan, RepoRef, Result, Step  # noqa: F401 - re-exported
from .pipeline import Services
from .registry import Registry
from .runner import Supervisor

__all__ = ["Service", "Services", "Settings", "Registry"]

_SETUP_RX = re.compile(
    r"^(?:(?:please|can you|could you|nimbus,?)\s+)*(?:go to github and\s+)?"
    r"(?:set\s?up|install|clone|download|grab|get|build|deploy)\b(?=.*\b(?:github|repo|repository)\b)", re.I)
_URL_RX = re.compile(r"github\.com/[\w.-]+/[\w.-]+", re.I)
_STATUS_RX = re.compile(r"^(?:what|which)\s+(?:apps|repos|repositories|projects)\b.*\binstalled\b|^(?:list|show)\s+(?:my\s+)?(?:installed\s+)?(?:github\s+)?(?:apps|repos)$", re.I)
_VERB_RX = re.compile(r"^(?:please\s+)?(run|start|launch|open|stop|kill|status of|status)\s+(?:the\s+)?(.+?)\s*$", re.I)


class Service:
    def __init__(self, emit, settings: dict | None = None, services: Services | None = None):
        self.emit = emit
        self._cfg = settings if settings is not None else {}
        self.interact = Interact(emit)
        self.jobs = SetupJobs(emit, self.interact, self.settings, services or Services(), self.registry)
        self.supervisor = Supervisor(self.settings().data_dir)

    # ---- state
    def settings(self) -> Settings:
        cfg = self._cfg() if callable(self._cfg) else self._cfg
        return Settings.from_dict(cfg)

    def registry(self) -> Registry:
        return Registry(self.settings().data_dir)

    # ---- quick route: words -> action, no model
    def match(self, text: str) -> dict | None:
        t = re.sub(r"\s+", " ", text.strip().rstrip(".!?"))
        if _STATUS_RX.match(t):
            return {"do": "repo_setup", "what": "list"}
        if _SETUP_RX.match(t) or (_URL_RX.search(t) and re.match(r"(?i)^(?:please\s+)?(?:set\s?up|install|clone|get|run|build)\b", t)):
            return {"do": "repo_setup", "what": "setup", "text": t}
        m = _VERB_RX.match(t)
        if m:
            verb = m[1].lower()
            rec = self.registry().find(m[2])
            if rec:  # only names we installed; anything else falls through to the normal brain
                what = {"run": "run", "start": "run", "launch": "run", "open": "open", "stop": "stop", "kill": "stop"}.get(verb, "status")
                return {"do": "repo_setup", "what": what, "name": rec.slug}
        return None

    def label(self, a: dict) -> str:
        return {"setup": "Set up from GitHub", "list": "Installed apps"}.get(a.get("what"), f"{str(a.get('what', '')).title()} {a.get('name', '')}".strip())

    # ---- actions
    def act(self, a: dict) -> str:
        what = a.get("what", "setup")
        if what == "setup":
            text = str(a.get("text") or a.get("url") or "").strip()
            if not text:
                return "Tell me which repo to set up."
            self.jobs.submit({"text": text, "url": a.get("url", "")})
            return f"Setting up from GitHub: {text[:80]}"
        reg = self.registry()
        if what == "list":
            apps = reg.list_apps()
            return phrases.APPS_LIST.format(names=", ".join(r.name for r in apps)) if apps else phrases.APPS_NONE
        rec = reg.find(str(a.get("name", "")))
        if not rec:
            return phrases.NOT_INSTALLED.format(name=a.get("name", ""))
        sup = self.supervisor
        if what in ("run", "open"):
            if sup.status(rec.slug)["running"]:
                msg = phrases.ALREADY_RUNNING.format(name=rec.name)
            else:
                from pathlib import Path
                sup.start(rec, Path(rec.paths.get("clone", "")))
                msg = phrases.STARTED.format(name=rec.name)
            st = sup.status(rec.slug)
            if what == "open" or rec.launch.url:
                url = st.get("url") or rec.launch.url
                if url:
                    self.emit("open_url", {"url": url})
            return msg
        if what == "stop":
            return phrases.STOPPED.format(name=rec.name) if sup.stop(rec.slug) else f"{rec.name} is not running."
        if what == "status":
            st = sup.status(rec.slug)
            return f"{rec.name}: {'running' if st['running'] else 'stopped'}, {rec.status}."
        return f"{what} is not available yet."

    # ---- UI answers
    def handle_cmd(self, o: dict) -> bool:
        cmd, qid = o.get("cmd"), str(o.get("id", ""))
        if cmd == "repo_plan":
            return self.interact.answer(qid, {"decision": o.get("decision", "no"), "opts": o.get("opts") or {}})
        if cmd == "repo_pick":
            return self.interact.answer(qid, o.get("choice"))
        if cmd == "secret":
            return self.interact.answer(qid, o.get("value"))
        if cmd == "elevate_done":
            return self.interact.answer(qid, o.get("ok") is True)
        if cmd == "confirm" and self.interact.owns(qid):
            return self.interact.answer(qid, {"decision": "yes" if o.get("ok") is True else "no"})
        if cmd == "app":
            self.act({"what": o.get("what"), "name": o.get("slug")})
            return True
        return False
