"""Questions to the user and their answers: plan card, repo pick, secret field, elevation handoff.

Daemon -> UI is an event; UI -> daemon is a cmd with the same id. Answers never pass through a model."""
from __future__ import annotations

import threading
import time


class Interact:
    def __init__(self, emit):
        self.emit = emit
        self.cv = threading.Condition()
        self.answers: dict[str, object] = {}
        self.pending: set[str] = set()

    def ask(self, event: str, payload: dict, timeout: float = 600, cancel: threading.Event | None = None):
        """Emit `event` with a fresh id and wait. Returns the answer, or None on timeout or cancel."""
        qid = f"rs{time.time_ns()}"
        with self.cv:
            self.pending.add(qid)
        self.emit(event, dict(payload, id=qid, timeout_s=timeout))
        deadline = time.monotonic() + timeout
        try:
            with self.cv:
                while qid not in self.answers:
                    if cancel is not None and cancel.is_set():
                        return None
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                    self.cv.wait(min(left, 0.25))
                return self.answers.pop(qid)
        finally:
            with self.cv:
                self.pending.discard(qid)
                self.answers.pop(qid, None)

    def answer(self, qid: str, value) -> bool:
        """False when nobody is waiting for that id (late or forged answers are ignored)."""
        with self.cv:
            if qid not in self.pending:
                return False
            self.answers[qid] = value
            self.cv.notify_all()
            return True

    def owns(self, qid: str) -> bool:
        with self.cv:
            return qid in self.pending
