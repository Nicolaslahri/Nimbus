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
import sys
import threading

from . import phrases, uiview
from .config import Settings
from .interact import Interact
from .jobs import SetupJobs
from .model import AppRecord, Plan, RepoRef, Result, Step  # noqa: F401 - re-exported
from .pipeline import Services
from .services import real_services
from .registry import Registry
from .runner import Supervisor

__all__ = ["Service", "Services", "Settings", "Registry"]

_SETUP_RX = re.compile(
    r"^(?:(?:please|can you|could you|nimbus,?)\s+)*(?:go to github and\s+)?"
    r"(?:set\s?up|install|clone|download|grab|get|build|deploy)\b(?=.*\b(?:github|repo|repository)\b)", re.I)
_URL_RX = re.compile(r"github\.com/[\w.-]+/[\w.-]+", re.I)
_STATUS_RX = re.compile(r"^(?:what|which)\s+(?:apps|repos|repositories|projects)\b.*\binstalled\b|^(?:list|show)\s+(?:my\s+)?(?:installed\s+)?(?:github\s+)?(?:apps|repos)$", re.I)
_VERB_RX = re.compile(r"^(?:please\s+)?(run|start|launch|open|stop|kill|status of|status|update|upgrade|uninstall|remove|delete)\s+(?:the\s+)?(.+?)\s*$", re.I)


def _rmtree(path) -> None:
    """rmtree that also removes read-only trees (the Go module cache is written without write bits)."""
    import os
    import shutil
    import stat

    def fix(func, p, _exc):
        try:
            os.chmod(os.path.dirname(p) or ".", stat.S_IRWXU)
            os.chmod(p, stat.S_IRWXU)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=fix)
    else:
        shutil.rmtree(path, onerror=fix)


class Service:
    def __init__(self, emit, settings: dict | None = None, services: Services | None = None):
        self.emit = emit
        self._cfg = settings if settings is not None else {}
        self.interact = Interact(emit)
        self.jobs = SetupJobs(emit, self.interact, self.settings, services or real_services(self.settings), self.registry)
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
                what = {"run": "run", "start": "run", "launch": "run", "open": "open", "stop": "stop", "kill": "stop", "update": "update", "upgrade": "update",
                        "uninstall": "uninstall", "remove": "uninstall", "delete": "uninstall"}.get(verb, "status")
                return {"do": "repo_setup", "what": what, "name": rec.slug}
        return None

    def label(self, a: dict) -> str:
        return {"setup": "Set up from GitHub", "list": "Installed apps"}.get(a.get("what"), f"{str(a.get('what', '')).title()} {a.get('name', '')}".strip())

    # ---- actions
    def act(self, a: dict) -> str:
        """Entry for the model and voice: it may ask for anything, but `confirmed`, `from_ui` and `purge_data` are the UI's
        own words (the card it showed), so they are dropped here and only `handle_cmd` (the UI channel) can set them."""
        return self._act({k: v for k, v in a.items() if k not in ("confirmed", "from_ui", "purge_data")})

    def _act(self, a: dict) -> str:
        what = a.get("what", "setup")
        if what == "setup":
            text = str(a.get("text") or a.get("url") or "").strip()
            if not text:
                return "Tell me which repo to set up."
            self.jobs.submit({"text": text, "url": a.get("url", "")})
            return f"Setting up from GitHub: {text[:80]}"
        reg = self.registry()
        if what == "list":
            uiview.publish(self, show=a.get("show", True) is not False)  # the card; the reply below is for voice and chat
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
            uiview.publish(self)
            return msg
        if what == "stop":
            msg = phrases.STOPPED.format(name=rec.name) if sup.stop(rec.slug) else f"{rec.name} is not running."
            uiview.publish(self)
            return msg
        if what == "uninstall":
            if a.get("confirmed") or a.get("from_ui"):  # the UI card has its own confirm step
                return self._uninstall(rec, bool(a.get("purge_data")))
            threading.Thread(target=self._confirm_uninstall, args=(rec,), daemon=True).start()
            return f"Asking before I remove {rec.name}."
        if what == "update":
            if self.jobs.active():
                return "Another setup is running. Try again when it finishes."
            sup.stop(rec.slug)
            self.jobs.submit({"text": rec.repo_url, "url": rec.repo_url, "update_clone": rec.paths.get("clone", "")})
            return f"Updating {rec.name}."
        if what == "status":
            st = sup.status(rec.slug)
            return f"{rec.name}: {'running' if st['running'] else 'stopped'}, {rec.status}."
        return f"{what} is not available yet."

    def _confirm_uninstall(self, rec) -> None:
        from . import uiview as _ui
        ans = self.interact.ask("repo_plan", {"delta": True, "step": {"title": f"Remove {rec.name}", "elevation": False,
                                                                    "command": "; ".join(_ui.removal(rec)["remove"])[:300]},
                                              "text": f"Remove {rec.name} and the files listed? Your data stays."}, timeout=120)
        if isinstance(ans, dict):
            ans = ans.get("decision")
        if ans == "yes":
            self.emit("say", self._uninstall(rec, False))

    def _uninstall(self, rec, purge: bool) -> str:
        """Remove what Nimbus put on this PC for the app: process, launcher, containers, its folder. Never wider than that."""
        import os
        import shutil
        import subprocess
        from pathlib import Path
        from . import launcher
        self.supervisor.stop(rec.slug)
        left: list[str] = []
        _removed, kept = launcher.remove_files(rec)
        left += kept
        run_cmds = {"container": ["docker", "rm", "-f"], "containers": ["docker", "rm", "-f"], "volume": ["docker", "volume", "rm", "-f"],
                    "volumes": ["docker", "volume", "rm", "-f"], "image": ["docker", "rmi"], "images": ["docker", "rmi"]}
        for kind, names in (rec.containers or {}).items():
            for n in (names if isinstance(names, (list, tuple)) else [names]):
                base = run_cmds.get(str(kind))
                if base and n:
                    try:
                        subprocess.run(base + [str(n)], capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
                    except (OSError, subprocess.SubprocessError):
                        left.append(f"{kind} {n}")
        clone = Path(rec.paths.get("clone", "")) if rec.paths.get("clone") else None
        if clone and clone.exists():
            real = Path(os.path.realpath(clone))
            home = Path.home().resolve()
            if real in (home, Path("/"), Path(os.path.realpath(self.settings().projects_dir))) or len(real.parts) < 3 \
                    or clone.is_symlink():
                left.append(str(clone))  # never delete a folder this wide
            else:
                _rmtree(real)
        app = self.settings().app_dir(rec.slug)
        if purge:
            _rmtree(app)
        else:
            for sub in ("home", "launcher"):
                _rmtree(app / sub)
            for f in ("state.json", "plan.json", "env_files.json", "diagnosis.json"):
                try:
                    (app / f).unlink()
                except OSError:
                    pass
        self.registry().remove(rec.slug)
        uiview.publish(self)
        msg = f"Removed {rec.name}."
        if rec.system_items:
            names = ", ".join(str(it.get("name") or it) for it in rec.system_items)
            msg += f" System packages I installed were left alone: {names}."
        if left:
            msg += f" Could not remove: {', '.join(left)}."
        return msg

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
            self._act({"what": o.get("what"), "name": o.get("slug"), "show": o.get("show", False),
                       "purge_data": o.get("purge_data") is True, "from_ui": True})
            if o.get("what") not in ("list", "run", "open", "stop", "status"):
                uiview.publish(self)  # update / uninstall changed the list; run and stop already refreshed it
            return True
        return False
