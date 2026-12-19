"""Job cards for repo setup. Same `job` event the UI already draws, plus log tail, attempt and substep.
A separate slot from media jobs so an install never blocks a render."""
from __future__ import annotations

import threading
import uuid

from . import pipeline, phrases
from .model import STAGE_NAMES, Stage


class SetupJob:
    def __init__(self, owner, req):
        self.owner, self.req = owner, req
        self.id = uuid.uuid4().hex
        self.cancel = threading.Event()
        self.lock = threading.RLock()
        self.result = None
        self.log: list[str] = []
        self.data = dict(type="job", id=self.id, kind="repo_setup", label="Set up from GitHub", state="queued",
                         stage="Queued", stages=list(STAGE_NAMES), index=0, percent=0, detail="", log=[],
                         attempt=0, substep="", cancellable=True)

    def update(self, **changes) -> None:
        with self.lock:
            self.data.update(changes)
            self.owner.emit("job", dict(self.data))

    def progress(self, stage=None, substep=None, detail=None, log=None, attempt=None, percent=None, **_):
        ch = {}
        if stage is not None:
            name = stage.value if isinstance(stage, Stage) else str(stage)
            ch["stage"] = name
            if name in STAGE_NAMES:
                ch["index"] = STAGE_NAMES.index(name)
        if substep is not None:
            ch["substep"] = substep
        if detail is not None:
            ch["detail"] = detail
        if attempt is not None:
            ch["attempt"] = attempt
        if percent is not None:
            ch["percent"] = percent
        if log is not None:
            self.log = (self.log + [log[:300]])[-12:]
            ch["log"] = list(self.log)
        self.update(**ch)

    def action(self, what: str) -> None:
        if what in ("cancel", "stop") and self.data["state"] in ("queued", "running"):
            self.cancel.set()
            self.update(stage="Cancelling…")

    def execute(self) -> None:
        o = self.owner
        try:
            with o.slot:
                if self.cancel.is_set():
                    self.update(state="cancelled", stage="Cancelled", detail=phrases.CANCELLED)
                    return
                self.update(state="running", stage="Find")
                ctx = pipeline.Ctx(req=self.req, settings=o.settings(), services=o.services, interact=o.interact,
                                   registry=o.registry(), cancel=self.cancel, progress=self.progress)
                self.result = pipeline.run(ctx)
        except Exception as e:  # noqa: BLE001
            self.result = pipeline.Result("failed", "", f"Setup crashed: {str(e)[:200]}")
        r = self.result
        state = {"verified": "done", "installed_unverified": "done", "cancelled": "cancelled"}.get(r.outcome, "error")
        self.update(state=state, stage="Done" if state == "done" else self.data["stage"], percent=100 if state == "done" else self.data["percent"],
                    detail=r.summary, outcome=r.outcome, log_path=r.log_path, substep="", index=len(STAGE_NAMES) - 1 if state == "done" else self.data["index"])
        self.owner.emit("repo_done", {"result": r.to_json(), "job": self.id})
        self.owner.emit("say", r.summary)


class SetupJobs:
    def __init__(self, emit, interact, settings, services, registry):
        self.emit, self.interact = emit, interact
        self._settings, self.services, self._registry = settings, services, registry
        self.items: dict[str, SetupJob] = {}
        self.lock = threading.Lock()
        self.slot = threading.Semaphore(1)

    def settings(self):
        return self._settings() if callable(self._settings) else self._settings

    def registry(self):
        return self._registry() if callable(self._registry) else self._registry

    def submit(self, req: dict, wait: bool = False) -> SetupJob:
        job = SetupJob(self, req)
        with self.lock:
            self.items[job.id] = job
        job.update()
        t = threading.Thread(target=job.execute, daemon=True, name="repo-" + job.id[:6])
        t.start()
        if wait:
            t.join()
        return job

    def action(self, what: str, key: str) -> bool:
        with self.lock:
            job = self.items.get(key)
        if job:
            job.action(what)
        return bool(job)

    def active(self) -> bool:
        with self.lock:
            return any(j.data["state"] in ("queued", "running") for j in self.items.values())
