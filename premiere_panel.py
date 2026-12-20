"""Data and commands for the Premiere companion panel (shell/ui/PremierePanel.qml, mounted by shell/ui/PremiereHost.qml).

The panel shows while Premiere Pro is the app the user is working in, and for a short grace while Nimbus's own bar has the
keyboard (typing a follow-up) or a Premiere edit has just landed. While it shows, this module reads the sequence from the
Premiere panel connection (premiere.py) every few seconds and emits one event:

  premiere_ui {active, bridge connected|connecting|disconnected, project, sequence {name, fps, dur}, playhead,
               ops [{id, label, status proposed|applied|failed, range?, error?, rating?}], markers [{t, label}],
               prompts [], error, loading}

When Premiere is not the active app it emits {active: false} once and goes quiet (no Premiere traffic at all).

Commands (the bar sends {"cmd": "premiere_panel", "op": ...}); every one answers with a fresh premiere_ui event:
  state                  send the snapshot now
  apply   {id}           run a proposed edit through the instant-command registry (editing.run_command) or a tool
  undo    {id}           take that edit back, and the newer ones after it (editing.undo.undo_ops, verified)
  rate    {id, verdict, note}   good|bad, kept in premiere_ratings.jsonl in the state dir (never sent to a model)
  reconnect              drop the kept connection and ping the panel again
  propose {label, name, slots|args, range}   a skill or the model offers an edit for the user to accept (shows as "proposed")

Nothing here touches the timeline except apply and undo, and both only on a click in the panel.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

import premiere

EVENT = "premiere_ui"
POLL_S = 2.5            # how often the sequence is read while the panel shows
GRACE_S = 20.0          # stays up this long after Premiere was last in front (the bar takes focus while the user types)
RECENT_EDIT_S = 90.0    # ... and this long after one of Nimbus's own edits, while the connection is alive
MAX_OPS = 30
MAX_TEXT = 240


def _state_dir() -> str:
    home = os.path.expanduser("~")
    return os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(home, ".local", "state")), "nimbus")


def ratings_path() -> str:
    return os.path.join(_state_dir(), "premiere_ratings.jsonl")


def _clean(text, limit: int = MAX_TEXT) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def _num(v, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if f == f and abs(f) != float("inf") else default
    except (TypeError, ValueError):
        return default


def connected() -> bool:
    """A kept connection to the Premiere panel that is still up (no traffic)."""
    ws = premiere._conn.get("ws")
    return bool(ws is not None and not ws.disconnected.is_set())


class Panel:
    """One per daemon. `front()` says whether Premiere is the window the user is on; `run_edit(name, slots, args)` is how
    apply runs an edit (default: the editing registry with a fresh Context); everything else is injectable for tests."""

    def __init__(self, emit, front=lambda: False, clock=time.time, history=None, call=None, run_edit=None, undo=None):
        self.emit = emit
        self.front = front
        self.clock = clock
        self._history = history
        self._call = call or premiere.call
        self._run_edit = run_edit or self._default_run_edit
        self._undo = undo or self._default_undo
        self.lock = threading.RLock()
        self.active = False
        self.last_front = -1e9
        self.last_edit = -1e9
        self.proposals: dict[str, dict] = {}     # id -> op (proposed | applied | failed) the user was offered
        self.claimed: set[float] = set()         # history stamps that belong to an applied proposal
        self.ratings: dict[str, str] = {}
        self.tl: dict = {}                       # the last sequence read: {id, fps, dur, markers}
        self.tl_key = None
        self.last_payload = None
        self.bridge = "disconnected"
        self.error = ""
        self.project = ""
        self.sequence_name = ""
        self.playhead = 0.0
        self.selected = 0                        # how many timeline clips are selected (the pill says "3 clips selected")
        self._serial = 0
        self._running: set[str] = set()          # ids whose apply / undo is in flight (a double click must not run it twice)
        self._stop = threading.Event()

    # ---------------------------------------------------------------- history
    @property
    def history(self):
        if self._history is None:
            from editing.core import HISTORY
            self._history = HISTORY
        return self._history

    def _items(self) -> list:
        with self.history.lock:
            return list(self.history.items)

    @staticmethod
    def _hid(item) -> str:
        return "h%d" % int(round(float(item[2]) * 1000))

    # ---------------------------------------------------------------- when to show
    def want(self) -> bool:
        """Premiere is in front, was a moment ago, or a Nimbus edit just landed and the panel connection is alive."""
        now = self.clock()
        try:
            if self.front():
                self.last_front = now
        except Exception:  # noqa: BLE001  (a window lookup failing must never take the loop down)
            pass
        items = self._items()
        if items:
            self.last_edit = max(self.last_edit, float(items[-1][2]))
        if now - self.last_front <= GRACE_S:
            return True
        return connected() and now - self.last_edit <= RECENT_EDIT_S

    # ---------------------------------------------------------------- reading Premiere
    def _read(self) -> None:
        """Project, sequence, playhead (cheap, every tick) and fps / duration / markers (only when the sequence or the
        edit history changed, because reading a long timeline is not cheap)."""
        data = premiere.readiness()
        status = str(data.get("status") or "")
        if status == "busy":
            return                                   # Premiere is mid-command: keep what we showed
        if status == "unavailable" or not status:
            self.bridge = "disconnected"
            self.error = ""
            return
        self.bridge = "connected"
        self.project = _clean(data.get("project"), 120)
        self.sequence_name = _clean(data.get("sequence"), 120)
        ph = data.get("playhead_seconds")
        self.playhead = _num(ph) if ph is not None else 0.0
        if status != "ready":                        # a project with no sequence open
            self.tl, self.tl_key, self.error = {}, None, ""
            self.selected = 0
            return
        try:                                          # one cheap round trip: the selection changes without the sequence or the history changing
            sel = self._call("nimbusSelectionState", {}, timeout=4)
            self.selected = max(0, int(_num(sel.get("count") if isinstance(sel, dict) else 0)))
        except Exception:  # noqa: BLE001  (the count is decoration; the pill falls back to the project and frame rate)
            self.selected = 0
        key = (str(data.get("sequenceId") or self.sequence_name), len(self._items()))
        if key == self.tl_key:
            return
        try:
            tl = self._call("nimbusTimeline", {}, timeout=8)
            markers = []
            try:
                mk = self._call("getSequenceMarkers", {}, timeout=5)
                for m in (mk.get("markers") if isinstance(mk, dict) else None) or []:
                    markers.append({"t": _num(m.get("start")), "label": _clean(m.get("name"), 60)})
            except Exception:  # noqa: BLE001  (markers are decoration)
                pass
            self.tl = {"fps": _num(tl.get("fps"), 24.0) or 24.0, "dur": _num(tl.get("seconds")), "markers": markers[:200]}
            self.tl_key, self.error = key, ""
        except Exception as e:  # noqa: BLE001
            self.error = _clean(e, 160) or "Premiere did not answer"

    # ---------------------------------------------------------------- the payload
    def ops(self) -> list[dict]:
        out = []
        for it in self._items():
            if float(it[2]) in self.claimed:
                continue
            oid = self._hid(it)
            op = {"id": oid, "label": _clean(it[0], 120), "status": "applied"}
            if oid in self.ratings:
                op["rating"] = self.ratings[oid]
            out.append(op)
        for oid, p in self.proposals.items():
            op = {k: v for k, v in p.items() if k in ("id", "label", "status", "range", "error")}
            if oid in self.ratings:
                op["rating"] = self.ratings[oid]
            out.append(op)
        return out[-MAX_OPS:]

    def payload(self) -> dict:
        if not self.active:
            return {"active": False}
        seq = {"name": self.sequence_name} if self.sequence_name else {}
        if self.tl:
            seq.update(fps=self.tl.get("fps", 24.0), dur=self.tl.get("dur", 0.0))
        return {"active": True, "bridge": self.bridge, "project": self.project, "sequence": seq,
                "playhead": round(self.playhead, 3), "selected": self.selected, "ops": self.ops(), "markers": self.tl.get("markers", []),
                "prompts": [], "error": self.error, "loading": False}

    def push(self, force: bool = False) -> None:
        p = self.payload()
        key = json.dumps(p, sort_keys=True, default=str)
        if force or key != self.last_payload:
            self.last_payload = key
            self.emit(EVENT, p)

    # ---------------------------------------------------------------- the loop
    def tick(self) -> None:
        with self.lock:
            want = self.want()
            if not want:
                if self.active:
                    self.active = False
                    self.push(force=True)
                return
            if not self.active:
                self.active, self.last_payload = True, None
            self._read()
            self.push()

    def start(self) -> threading.Thread:
        def loop():
            while not self._stop.wait(POLL_S):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001
                    pass
        t = threading.Thread(target=loop, name="premiere-panel", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self._stop.set()

    # ---------------------------------------------------------------- commands
    def command(self, o: dict) -> None:
        op = str(o.get("op") or "state")
        oid = _clean(o.get("id"), 60)
        try:
            if op in ("apply", "undo"):
                with self.lock:
                    busy = oid in self._running
                    self._running.add(oid)
                if busy:
                    return                           # a second click while the first still runs: ignore it
                try:
                    self._apply(oid) if op == "apply" else self._undo_op(oid)
                finally:
                    with self.lock:
                        self._running.discard(oid)
            elif op == "rate":
                self._rate(oid, str(o.get("verdict") or ""), _clean(o.get("note"), 500))
            elif op == "reconnect":
                self._reconnect()
            elif op == "propose":
                self.propose(o)
        except Exception as e:  # noqa: BLE001  (a failed edit is shown on its row, never raised into the command loop)
            self._fail(oid, e)
        with self.lock:
            if not self.active and op in ("state", "reconnect", "apply", "undo", "propose"):
                self.active, self.last_payload = True, None
            if self.active:
                try:
                    self._read()
                except Exception:  # noqa: BLE001
                    pass
            self.push(force=True)

    def propose(self, o: dict) -> str:
        label = _clean(o.get("label"), 120)
        name = _clean(o.get("name"), 80)
        if not label or not name:
            raise ValueError("an edit needs a label and a name")
        with self.lock:
            self._serial += 1
            oid = "p%d" % self._serial
            op = {"id": oid, "label": label, "status": "proposed", "name": name, "kind": "tool" if o.get("args") is not None else "command",
                  "slots": dict(o.get("slots") or {}), "args": dict(o.get("args") or {})}
            rng = o.get("range")
            if isinstance(rng, (list, tuple)) and len(rng) == 2:
                op["range"] = [_num(rng[0]), _num(rng[1])]
            elif isinstance(rng, dict):
                op["range"] = {"start": _num(rng.get("start")), "end": _num(rng.get("end"))}
            self.proposals[oid] = op
            self.proposals = dict(list(self.proposals.items())[-MAX_OPS:])
        return oid

    def _fail(self, oid: str, e: Exception) -> None:
        with self.lock:
            p = self.proposals.get(oid)
            if p is not None:
                p["status"], p["error"] = "failed", _clean(e, 160)
            else:
                self.error = _clean(e, 160)

    def _default_run_edit(self, p: dict) -> object:
        import editing
        ctx = editing.Context(progress=lambda t: None, stopped=lambda: False, approved=False)
        if p.get("kind") == "tool":
            return editing.run_tool(p["name"], p.get("args") or {}, ctx)
        cmd = next((c for c in editing.COMMANDS if c.name == p["name"]), None)
        if cmd is None:
            raise editing.SkillError("no instant command " + repr(p["name"]))
        return editing.run_command(cmd, dict(p.get("slots") or {}), ctx)

    def _default_undo(self, count: int) -> object:
        import editing
        ctx = editing.Context(progress=lambda t: None, stopped=lambda: False, approved=False)
        return editing.run_tool("undo_revert", {"scope": "count", "count": count}, ctx)

    def _apply(self, oid: str) -> None:
        with self.lock:
            p = self.proposals.get(oid)
            if p is None or p.get("status") == "applied":
                raise ValueError("that edit is not waiting for a yes")
            p["status"] = "proposed"
            p.pop("error", None)
            before = {float(i[2]) for i in self._items()}
        self._run_edit(p)                              # SkillError / PremiereError propagate to _fail
        with self.lock:
            new = [float(i[2]) for i in self._items() if float(i[2]) not in before]
            self.claimed.update(new)
            p["status"], p["stamps"] = "applied", new
            self.last_edit = self.clock()
            self.tl_key = None

    def _undo_op(self, oid: str) -> None:
        with self.lock:
            items = self._items()
            p = self.proposals.get(oid)
            stamp = None
            if p is not None:
                if p.get("status") != "applied" or not p.get("stamps"):
                    raise ValueError("that edit has not been applied")
                stamp = min(p["stamps"])
            else:
                stamp = next((float(i[2]) for i in items if self._hid(i) == oid), None)
            idx = next((n for n, i in enumerate(items) if float(i[2]) == stamp), None)
            if idx is None:
                raise ValueError("that edit is no longer in Nimbus's history")
            count = len(items) - idx                   # it and everything newer: Premiere's undo only goes in order
        self._undo(count)
        with self.lock:
            left = {float(i[2]) for i in self._items()}
            for q in self.proposals.values():          # whatever the undo took away goes back to "proposed"
                if q.get("status") == "applied" and not (set(q.get("stamps") or []) & left):
                    q["status"], q["stamps"] = "proposed", []
            self.claimed &= left
            self.tl_key = None

    def _rate(self, oid: str, verdict: str, note: str) -> None:
        if verdict not in ("good", "bad"):
            raise ValueError("verdict must be good or bad")
        label = ""
        with self.lock:
            self.ratings[oid] = verdict
            p = self.proposals.get(oid)
            label = p["label"] if p else next((_clean(i[0], 120) for i in self._items() if self._hid(i) == oid), "")
        try:
            os.makedirs(_state_dir(), exist_ok=True)
            with open(ratings_path(), "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": round(self.clock(), 3), "id": oid, "label": label, "verdict": verdict, "note": note},
                                   ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _reconnect(self) -> None:
        ws = premiere._conn.get("ws")
        premiere._conn["ws"] = None
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        self.bridge = "connecting"
        self.push(force=True)
        if premiere.ping():
            self.tl_key = None
