"""GoalLoop: observe -> decide -> act -> settle, until stopped, limited, or the user takes over.

Everything outside the loop is injected (observer, decider, actor, ask_user, say, emit, takeover), so it runs with
fakes in tests. Every wait is on one Condition: stop/pause/resume notify it, so nothing sleeps through a command."""
from __future__ import annotations

import re
import threading
from collections import deque
from typing import Callable

from .events import Decision, GoalSpec, Obs, pill_text
from .limits import CostMeter, Limits
from .observe import Observer

# Actions that send something out. With policy draft_only (or confirm_each) they are held back for a spoken yes.
_SEND_KEYS = re.compile(r"^(?:return|enter|kp_enter|ctrl\+(?:return|enter)|cmd\+(?:return|enter))$", re.I)


def is_send(a: dict) -> bool:
    if a.get("send"):
        return True
    if a.get("do") == "key" and _SEND_KEYS.match(str(a.get("key", a.get("keys", ""))).replace(" ", "")):
        return True
    return a.get("do") in ("web_click_selector", "web_click") and bool(re.search(r"send|submit|post", str(a.get("selector", a.get("text", ""))), re.I))


class GoalLoop:
    def __init__(self, spec: GoalSpec, observer: Observer, decider, actor: Callable[[list[dict]], None],
                 limits: Limits, meter: CostMeter | None = None, emit: Callable[[str, dict], None] = lambda e, d: None,
                 say: Callable[[str], None] = lambda s: None, ask_user: Callable[[str], bool | None] | None = None,
                 takeover: Callable[[Obs, "GoalLoop"], str] | None = None, goal_id: str = "g1", poll_s: float = 5.0) -> None:
        self.spec, self.observer, self.decider, self.actor = spec, observer, decider, actor
        self.limits, self.meter = limits, meter or CostMeter()
        self.emit, self.say, self.ask_user, self.takeover = emit, say, ask_user, takeover
        self.id, self.poll_s = goal_id, poll_s
        self.cv = threading.Condition()
        self.state = "running"            # running | paused | stopped | done
        self.cycle = 0
        self.memory: deque = deque(maxlen=8)
        self.last_pill = ""
        self.last_digest = ""
        self.end_why = ""
        self._answer: bool | None = None
        self._asking = False
        observer.bind(self.cv, self._cancelled)

    # ---- control (any thread)
    def _cancelled(self) -> bool:
        return self.state != "running"

    def _cancel_think(self) -> None:
        """Cut a decision that is still being made (kills the chess engine process). Safe from any thread."""
        fn = getattr(self.decider, "cancel", None)
        if fn:
            try:
                fn()
            except Exception:  # noqa: BLE001 - stopping must never fail on a decider
                pass

    def pause(self, why: str = "paused") -> None:
        with self.cv:
            if self.state == "running":
                self.state = "paused"
                self._pill(why)
                if why != "paused":
                    self.say(why)
            self.cv.notify_all()
        self._cancel_think()

    def resume(self) -> None:
        with self.cv:
            if self.state == "paused":
                self.state = "running"
                self.limits.changed()
                self._pill("Resumed")
            self.cv.notify_all()

    def stop(self, why: str = "stopped") -> None:
        with self.cv:
            if self.state not in ("stopped", "done"):
                self.state, self.end_why = "stopped", why
            self.cv.notify_all()
        self._cancel_think()

    def adjust(self, params: dict) -> str:
        """Apply a live 'set' command; returns a short spoken confirmation."""
        p, said = self.spec.params, []
        if "style" in params:
            p["style"] = params["style"]; said.append(f"{params['style']} style")
        if "pace_scale" in params:
            p["pace_scale"] = max(0.25, min(4.0, float(p.get("pace_scale", 1.0)) * params["pace_scale"]))
            said.append("slower" if params["pace_scale"] > 1 else "faster")
        if "elo" in params:
            p["elo"] = params["elo"]; said.append(f"strength {params['elo']}")
        if "elo_delta" in params:
            p["elo"] = max(400, min(3200, int(p.get("elo") or 1500) + params["elo_delta"])); said.append(f"strength {p['elo']}")
        if params.get("human"):
            p["human"] = True; said.append("more human")
        if "policy" in params:
            self.spec.policy = params["policy"]; said.append(params["policy"].replace("_", " "))
        if "max_cycles_more" in params:
            self.limits.max_cycles = self.cycle + params["max_cycles_more"]; said.append(f"{params['max_cycles_more']} more")
        if "max_minutes_more" in params:
            self.limits.max_minutes = self.limits.elapsed() / 60 + params["max_minutes_more"]; said.append(f"{params['max_minutes_more']} minutes")
        self.limits.changed()
        return "OK: " + ", ".join(said) if said else "Nothing to change"

    def answer(self, yes: bool) -> None:
        with self.cv:
            self._answer = yes
            self.cv.notify_all()

    def status_line(self) -> str:
        return f"{self.last_pill or 'starting'}; {self.cycle} cycles, {self.limits.elapsed() / 60:.0f} min"

    # ---- internals
    def _pill(self, summary: str) -> None:
        self.last_pill = pill_text(self.spec.kind, self.cycle, summary, self.meter.total, self.limits.max_cost)
        self.emit("goal", {"id": self.id, "state": self.state, "cycle": self.cycle, "pill": self.last_pill, "text": self.spec.text,
                           "cost": round(self.meter.total, 4), "elapsed": round(self.limits.elapsed()),
                           "history": list(self.memory)})
        self.emit("status", self.last_pill)   # old bars still show a line

    def _wait_answer(self, text: str) -> bool:
        """Block for the user's yes/no; stop or pause cancel it. Returns False on no answer."""
        with self.cv:
            self._answer, self._asking = None, True
        self.emit("goal_ask", {"id": self.id, "text": text})
        if self.ask_user:
            a = self.ask_user(text)
            if a is not None:
                self._asking = False
                return a
        with self.cv:
            while self._answer is None and not self._cancelled():
                self.cv.wait(timeout=0.5)
            self._asking = False
            return bool(self._answer)

    def _end(self, why: str, spoken: bool = True) -> None:
        with self.cv:
            if self.state != "stopped":
                self.state = "done"
            self.end_why = self.end_why or why
        self._pill(f"Ended: {self.end_why}")
        self.emit("goal_end", {"id": self.id, "why": self.end_why})
        if spoken:
            self.say(f"Stopped: {self.end_why}" if "limit" in self.end_why or "stopped" in self.end_why else self.end_why)

    def run(self) -> None:
        self._pill("starting")
        while True:
            with self.cv:
                while self.state == "paused":
                    self.cv.wait(timeout=0.5)
                if self.state in ("stopped", "done"):
                    break
            if not self.limits.check(self.cycle, self.meter.total):
                self.end_why = self.limits.why
                break
            obs = self.observer.snapshot()
            if obs.digest == self.last_digest and self.last_digest:
                if self.observer.wait_change(self.last_digest, self.poll_s):
                    self.limits.changed()
                continue
            self.limits.changed()
            if self.takeover:
                why = self.takeover(obs, self)
                if why:
                    self.last_digest = obs.digest
                    self.pause(f"Paused: {why}. Say resume")
                    continue
            dec: Decision = self.decider.decide(obs, self.spec, self.memory)
            if self._cancelled():            # stop or pause landed mid-think: drop the result, never act on it
                self.last_digest = ""        # a resumed goal looks at the board again
                continue
            self._pill(dec.summary)
            self.memory.append({"cycle": self.cycle, "kind": dec.kind, "summary": dec.summary})
            if dec.refused:
                self.end_why = dec.reason or dec.summary
                break
            if dec.kind == "done":
                self.end_why = dec.summary or "goal finished"
                break
            if dec.kind in ("wait", "ask") and not (dec.kind == "ask" or dec.needs_yes):
                self.last_digest = obs.digest
                continue
            acts = list(dec.actions)
            held = [a for a in acts if is_send(a)] if self.spec.policy in ("draft_only", "confirm_each") else []
            need = dec.needs_yes or dec.kind == "ask" or self.spec.policy == "confirm_each" and bool(acts) or bool(held)
            if need:
                if self.spec.policy == "draft_only" and held:
                    acts = [a for a in acts if not is_send(a)]
                    if acts:
                        self.actor(acts)   # the draft is typed; the send waits for a yes
                    acts = held
                self._pill(f"{dec.summary}: needs your yes" if dec.kind != "ask" else dec.summary)
                self.say("Needs your yes" if dec.kind != "ask" else dec.summary)
                if not self._wait_answer(dec.summary):
                    self.memory.append({"cycle": self.cycle, "kind": "declined", "summary": dec.summary})
                    self.last_digest = obs.digest
                    continue
                if dec.kind == "ask":
                    self.last_digest = obs.digest
                    continue
            if self._cancelled():
                continue
            self.actor(acts)
            self.cycle += 1
            self.observer.settle(int(self.spec.params.get("settle_ms", 400)))
            post = self.observer.snapshot().digest
            # A decider that must see the outcome of its own act (chess: a fast bot may already have answered, or the
            # game ended) gets the next look even though the screen changed while we settled.
            self.last_digest = obs.digest if getattr(self.decider, "reobserve_after_act", False) else post
        self._end(self.end_why or "stopped")
