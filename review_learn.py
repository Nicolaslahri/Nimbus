"""What the review pause learns from how it is used (a few counters, never message content).

A private JSON file `review_stats.json` in the config dir (mode 0600) holds, per category, how often a pause fired,
was skipped (instant) and was cancelled, plus the last 30 events as (time, category, outcome, source). Nothing about
who or what was sent is ever stored: `record` only accepts the names from review_types.

Rules:
* 5 consecutive "now" outcomes (instant by button/key/voice; a request phrase is neutral) -> suggest a shorter pause.
* 5 consecutive request-phrase instants -> suggest turning the pause off for that category.
* A suggestion is shown at most once per 7 days per category.
* 2 cancels in the last 5 events of a category -> no suggestions for it for 14 days.
* It only suggests. Changing the setting is the user's answer, written by the caller.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Callable

from review_types import CATEGORIES, OUTCOMES, SOURCES

FILE_NAME = "review_stats.json"
MAX_EVENTS = 30
STREAK = 5
SUGGEST_EVERY_S = 7 * 86400
CANCEL_QUIET_S = 14 * 86400
SHORT_SECONDS = 2.0
NOW_SOURCES = ("voice", "button", "key")        # user pressed/said "now" during the pause
REQUEST_SOURCES = ("request_phrase",)           # "just send it" in the original request

NOUN = {"message": "messages", "email": "emails", "post": "posts", "submit": "forms", "calendar": "calendar replies",
        "git": "git actions", "bulk_delete": "bulk deletes", "command": "commands", "order_final": "orders"}


def default_path() -> str:
    import quick  # noqa: PLC0415 - lazy, quick is heavy
    return os.path.join(quick.CONFIG_DIR, FILE_NAME)


@dataclass
class Suggestion:
    id: str
    category: str
    kind: str            # "shorten" | "off"
    text: str
    seconds: float       # the proposed length (0.0 for "off")

    def event(self) -> dict:
        """Payload of the `review_suggest` event."""
        return {"id": self.id, "category": self.category, "text": self.text, "seconds": self.seconds}


def _blank() -> dict:
    return {"version": 1, "counts": {}, "events": [], "suggested": {}, "quiet_until": {}}


class Learner:
    def __init__(self, path: str | None = None, *, clock: Callable[[], float] = time.time, enabled: bool = True):
        self.path = path
        self.clock = clock
        self.enabled = enabled
        self._lock = threading.Lock()
        self._pending: dict[str, Suggestion] = {}
        self._d = None

    # ---- storage
    def _file(self) -> str:
        if not self.path:
            self.path = default_path()
        return self.path

    def _load(self) -> dict:
        if self._d is not None:
            return self._d
        d = _blank()
        try:
            with open(self._file(), encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                for k in d:
                    if isinstance(raw.get(k), type(d[k])):
                        d[k] = raw[k]
        except (OSError, ValueError):
            pass
        d["events"] = [e for e in d["events"] if isinstance(e, dict) and e.get("category") in CATEGORIES][-MAX_EVENTS:]
        self._d = d
        return d

    def _save(self) -> None:
        path = self._file()
        tmp = f"{path}.tmp{os.getpid()}"
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._d, f, indent=1)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    # ---- recording
    def record(self, category: str, outcome: str, source: str = "") -> bool:
        """Count one finished pause. Returns False when ignored (learning off, unknown names, or an outcome that says
        nothing about the user: a disabled setting or a lost target)."""
        if not self.enabled or category not in CATEGORIES or outcome not in OUTCOMES:
            return False
        if source and source not in SOURCES:
            return False
        if outcome == "target_lost" or source == "setting_off":
            return False
        now = self.clock()
        with self._lock:
            d = self._load()
            c = d["counts"].setdefault(category, {"fired": 0, "instant": 0, "cancelled": 0})
            key = {"fired": "fired", "instant": "instant", "cancelled": "cancelled"}[outcome]
            c[key] = int(c.get(key, 0)) + 1
            d["events"].append({"ts": round(now, 3), "category": category, "outcome": outcome, "source": source})
            d["events"] = d["events"][-MAX_EVENTS:]
            if outcome == "cancelled":
                last5 = [e for e in d["events"] if e["category"] == category][-5:]
                if sum(1 for e in last5 if e["outcome"] == "cancelled") >= 2:
                    d["quiet_until"][category] = now + CANCEL_QUIET_S
            self._save()
        return True

    def record_ticket(self, ticket) -> bool:
        """Record a resolved review_types.Ticket."""
        return self.record(ticket.cand.category, ticket.outcome, ticket.source)

    # ---- reading
    def _events(self, category: str) -> list[dict]:
        return [e for e in self._load()["events"] if e["category"] == category]

    def now_streak(self, category: str) -> int:
        """Consecutive 'send now' outcomes at the end of the history (request phrases are skipped over)."""
        n = 0
        for e in reversed(self._events(category)):
            if e["outcome"] == "instant" and e["source"] in REQUEST_SOURCES:
                continue
            if e["outcome"] == "instant" and e["source"] in NOW_SOURCES:
                n += 1
            else:
                break
        return n

    def request_streak(self, category: str) -> int:
        """Consecutive request-phrase instants at the end of the history."""
        n = 0
        for e in reversed(self._events(category)):
            if e["outcome"] == "instant" and e["source"] in REQUEST_SOURCES:
                n += 1
            else:
                break
        return n

    def stats(self, category: str | None = None) -> dict:
        with self._lock:
            d = self._load()
            if category is None:
                return json.loads(json.dumps(d["counts"]))
            return dict(d["counts"].get(category, {"fired": 0, "instant": 0, "cancelled": 0}))

    # ---- suggesting
    def suggest(self, category: str, current_seconds: float = 5.0, *, mark: bool = True) -> Suggestion | None:
        """A suggestion for this category, or None. `mark` records that it was shown (the 7-day rule)."""
        if not self.enabled or category not in CATEGORIES:
            return None
        now = self.clock()
        with self._lock:
            d = self._load()
            if now < float(d["quiet_until"].get(category, 0)):
                return None
            last = d["suggested"].get(category)
            if last is not None and now - float(last) < SUGGEST_EVERY_S:
                return None
            noun = NOUN[category]
            if self.request_streak(category) >= STREAK:
                s = Suggestion(uuid.uuid4().hex[:8], category, "off", f"Turn the pause off for {noun}?", 0.0)
            elif self.now_streak(category) >= STREAK and float(current_seconds) > SHORT_SECONDS:
                s = Suggestion(uuid.uuid4().hex[:8], category, "shorten",
                               f"You usually skip the pause for {noun}. Shorten to {SHORT_SECONDS:g} s?", SHORT_SECONDS)
            else:
                return None
            if mark:
                d["suggested"][category] = now
                self._pending[s.id] = s
                self._save()
            return s

    def answer(self, sid: str, accept: bool) -> Suggestion | None:
        """The user's answer to a shown suggestion (`review_suggest_answer`). Returns the suggestion when accepted so
        the caller can write `review_pause.category_seconds[category]` (seconds 0 means turn the category off)."""
        with self._lock:
            s = self._pending.pop(sid, None)
            if s is None:
                return None
            d = self._load()
            if accept:
                d["events"] = [e for e in d["events"] if e["category"] != s.category]  # a fresh start under the new setting
                d["suggested"].pop(s.category, None)
                self._save()
                return s
            self._save()  # declined: the 7-day rule from `suggest` already holds it back
            return None

    def forget(self) -> None:
        """"Forget what it learned": wipe memory and file."""
        with self._lock:
            self._d = _blank()
            self._pending.clear()
            try:
                os.unlink(self._file())
            except OSError:
                pass
