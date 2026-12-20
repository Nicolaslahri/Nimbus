"""Focus sessions: "start a 25 minute focus session".

A session turns Do Not Disturb on, can start music, shows a live countdown in the island (the same "timer" card the
plain timers use), nudges you to stand up on long sessions, and ends with a short summary and a running tally for the
day. It survives a restart (state in ~/.local/state/nimbus/focus.json, daily totals in focus_stats.json).

The module knows nothing about the desktop: quick.py hands it the few things it needs through `Hooks` (DND, music,
notification, sound), so it is easy to test with a fake clock.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

DEFAULT_MIN = 25
BREAK_EVERY_MIN = 30        # nudge to stretch every this many minutes ...
BREAK_ONLY_ABOVE_MIN = 45   # ... but only on sessions longer than this
KEEP_DAYS = 60


def _noop(*_a, **_k):
    return None


@dataclass
class Hooks:
    dnd: Callable[[bool], str] = _noop            # dnd(True) / dnd(False)
    music_play: Callable[[], str] = _noop         # start (or resume) whatever plays
    music_pause: Callable[[], str] = _noop
    notify: Callable[[str, str], None] = _noop    # notify(title, body)
    sound: Callable[[str], None] = _noop
    clock: Callable[[], float] = time.time
    held_since: Callable[[float], int] = lambda ts: 0     # notifications held since ts (the ring says "Three notices were held for you")
    emit: Callable[[str, dict], None] = field(default=_noop)


def fmt_min(secs: float) -> str:
    m = int(round(secs / 60))
    h, m = divmod(m, 60)
    if h and m:
        return f"{h} h {m} min"
    return f"{h} h" if h else f"{m} min"


class Focus:
    def __init__(self, state_dir: str, hooks: Hooks | None = None, start_thread: bool = True) -> None:
        self.dir = state_dir
        self.path = os.path.join(state_dir, "focus.json")
        self.stats_path = os.path.join(state_dir, "focus_stats.json")
        self.h = hooks or Hooks()
        self.lock = threading.RLock()
        self.s: dict | None = None
        self._load()
        if start_thread:
            threading.Thread(target=self._loop, daemon=True).start()

    # ---- storage
    def _load(self) -> None:
        try:
            s = json.load(open(self.path, encoding="utf-8"))
            self.s = s if isinstance(s, dict) and s.get("id") else None
        except (OSError, ValueError):
            self.s = None

    def _save(self) -> None:
        os.makedirs(self.dir, exist_ok=True)
        if self.s is None:
            try:
                os.remove(self.path)
            except OSError:
                pass
        else:
            json.dump(self.s, open(self.path, "w", encoding="utf-8"))

    def stats(self) -> dict:
        try:
            d = json.load(open(self.stats_path, encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _day(self, ts: float | None = None) -> str:
        return dt.datetime.fromtimestamp(ts if ts is not None else self.h.clock()).strftime("%Y-%m-%d")

    def _record(self, secs: float, completed: bool) -> dict:
        """Add focused time to today's tally; returns today's totals."""
        st = self.stats()
        day = self._day()
        e = st.setdefault(day, {"sessions": 0, "completed": 0, "secs": 0})
        if secs >= 60:  # a session stopped within the first minute is not counted
            e["sessions"] += 1
            e["completed"] += 1 if completed else 0
            e["secs"] += int(secs)
        for k in sorted(st)[:-KEEP_DAYS]:
            del st[k]
        os.makedirs(self.dir, exist_ok=True)
        json.dump(st, open(self.stats_path, "w", encoding="utf-8"))
        return e

    def streak(self) -> int:
        """Days in a row, ending today or yesterday, with at least one counted session."""
        st = self.stats()
        day = dt.datetime.fromtimestamp(self.h.clock()).date()
        if not st.get(day.isoformat(), {}).get("sessions"):
            day -= dt.timedelta(days=1)
        n = 0
        while st.get(day.isoformat(), {}).get("sessions"):
            n += 1
            day -= dt.timedelta(days=1)
        return n

    # ---- the session
    @property
    def active(self) -> bool:
        return self.s is not None

    @property
    def paused(self) -> bool:
        return bool(self.s and self.s.get("paused_left") is not None)

    def _card(self) -> dict:
        s = self.s
        return {"type": "timer", "id": s["id"], "label": s["label"], "ends": s["ends"], "total": s["total"], "focus": True}

    def start(self, secs: float | None = None, label: str = "", music: bool = False) -> dict:
        secs = float(secs or DEFAULT_MIN * 60)
        notes: list[str] = []
        with self.lock:
            if self.s:
                self._finish(completed=False, silent=True)
            now = self.h.clock()
            name = label.strip()
            self.s = {"id": f"f{time.time_ns()}", "start": now, "ends": now + secs, "total": secs, "task": name,
                      "label": f"Focus · {name}" if name else "Focus", "music": bool(music), "paused_left": None,
                      "focused": 0.0, "seg_start": now, "next_break": now + BREAK_EVERY_MIN * 60 if secs > BREAK_ONLY_ABOVE_MIN * 60 else None}
            self._save()
            for what, fn in (("Do Not Disturb", lambda: self.h.dnd(True)), ("music", self.h.music_play if music else None)):
                if fn:
                    try:
                        fn()
                    except Exception as e:  # noqa: BLE001 - a missing tool must not stop the session
                        notes.append(f"{what} unavailable")
            card = self._card()
        say = f"Focus started for {fmt_min(secs)}" + (f" on {name}" if name else "")
        if notes:
            say += f" ({', '.join(notes)})"
        return {"say": say, "card": card}

    def pause(self) -> dict:
        with self.lock:
            if not self.s:
                return {"say": "No focus session running"}
            if self.paused:
                return {"say": "Focus is already paused"}
            now = self.h.clock()
            self.s["focused"] += now - self.s["seg_start"]
            self.s["paused_left"] = max(0.0, self.s["ends"] - now)
            self._save()
            sid, left, music = self.s["id"], self.s["paused_left"], self.s.get("music")
        self._quietly(lambda: self.h.dnd(False))
        if music:
            self._quietly(self.h.music_pause)
        self.h.emit("card", {"type": "cancelled", "id": sid})
        return {"say": f"Focus paused, {fmt_min(left)} left"}

    def resume(self) -> dict:
        with self.lock:
            if not self.s:
                return {"say": "No focus session to resume"}
            if not self.paused:
                return {"say": "Focus is already running"}
            now = self.h.clock()
            self.s["ends"] = now + self.s["paused_left"]
            self.s["seg_start"] = now
            self.s["paused_left"] = None
            self._save()
            card = self._card()
            music = self.s.get("music")
        self._quietly(lambda: self.h.dnd(True))
        if music:
            self._quietly(self.h.music_play)
        return {"say": "Focus resumed", "card": card}

    def stop(self) -> dict:
        with self.lock:
            if not self.s:
                return {"say": "No focus session running"}
            return {"say": self._finish(completed=False)}

    def extend(self, secs: float) -> dict:
        with self.lock:
            if not self.s:
                return {"say": "No focus session running"}
            if self.paused:
                self.s["paused_left"] += secs
            else:
                self.s["ends"] += secs
            self.s["total"] += secs
            self._save()
            card = None if self.paused else self._card()
        return {"say": f"Added {fmt_min(secs)} to focus", "card": card}

    def status(self) -> dict:
        with self.lock:
            if not self.s:
                return {"say": "No focus session running. " + self.today_line()}
            left = self.s["paused_left"] if self.paused else self.s["ends"] - self.h.clock()
            word = "paused" if self.paused else "left"
            return {"say": f"Focus: {fmt_min(max(left, 0))} {word}", "card": None if self.paused else self._card()}

    def today_line(self) -> str:
        e = self.stats().get(self._day())
        if not e or not e.get("sessions"):
            return "No focus time yet today."
        n = e["sessions"]
        line = f"Today: {fmt_min(e['secs'])} focused in {n} session{'s' if n != 1 else ''}."
        k = self.streak()
        return line + (f" {k}-day streak." if k > 1 else "")

    def week(self) -> dict:
        st = self.stats()
        today = dt.datetime.fromtimestamp(self.h.clock()).date()
        days = [(today - dt.timedelta(days=i)).isoformat() for i in range(7)]
        secs = sum(st.get(d, {}).get("secs", 0) for d in days)
        n = sum(st.get(d, {}).get("sessions", 0) for d in days)
        if not n:
            return {"say": "No focus sessions in the last 7 days"}
        return {"say": f"Last 7 days: {fmt_min(secs)} across {n} sessions. " + self.today_line()}

    # ---- internals
    def _quietly(self, fn) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass

    def _finish(self, completed: bool, silent: bool = False) -> str:
        """End the session (lock held). Returns the summary line."""
        s = self.s
        now = self.h.clock()
        focused = s["focused"] + (0 if self.paused else min(now, s["ends"]) - s["seg_start"])
        self.s = None
        self._save()
        today = self._record(focused, completed)
        if not self.paused_flag(s):
            self._quietly(lambda: self.h.dnd(False))
        if s.get("music"):
            self._quietly(self.h.music_pause)
        self.h.emit("card", {"type": "cancelled", "id": s["id"]})
        task = f" on {s['task']}" if s["task"] else ""
        if completed:
            line = (f"Focus done: {fmt_min(focused)}{task}. {fmt_min(today['secs'])} today in {today['sessions']} "
                    f"session{'s' if today['sessions'] != 1 else ''}. Take a short break.")
        else:
            line = f"Focus ended after {fmt_min(focused)}{task}. {self.today_line()}"
        if not silent:
            if completed:
                self.h.emit("say", line)
                self.h.notify("Focus session complete", line)
                self.h.sound("alarm-clock-elapsed")
                held = 0
                try:
                    held = int(self.h.held_since(s.get("start", now)) or 0)
                except Exception:  # noqa: BLE001
                    pass
                self.h.emit("card", {"type": "ring", "kind": "timer", "label": f"Focus complete · {fmt_min(focused)}", "id": s["id"],
                                     "secs": int(focused), "held": held})
        return line

    @staticmethod
    def paused_flag(s: dict) -> bool:
        return s.get("paused_left") is not None

    def tick(self, now: float | None = None) -> None:
        """One scheduler step; the loop calls it twice a second, tests call it with a fake time."""
        with self.lock:
            s = self.s
            if not s or self.paused:
                return
            now = self.h.clock() if now is None else now
            if now >= s["ends"]:
                self._finish(completed=True)
                return
            nb = s.get("next_break")
            if nb and now >= nb:
                left = s["ends"] - now
                s["next_break"] = nb + BREAK_EVERY_MIN * 60 if left > BREAK_EVERY_MIN * 60 / 2 else None
                self._save()
                msg = f"Stand up and stretch for a minute. {fmt_min(left)} of focus left."
                self.h.notify("Break reminder", msg)
                self.h.emit("say", msg)

    def _loop(self) -> None:
        while True:
            time.sleep(0.5)
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass

    def restore(self) -> None:
        """After a restart: put a running session back in the island; finish one that ended while we were away."""
        with self.lock:
            if not self.s:
                return
            if not self.paused and self.h.clock() >= self.s["ends"]:
                self._finish(completed=True)
            elif not self.paused:
                c = self._card()
                c["quiet"] = True
                self.h.emit("card", c)
