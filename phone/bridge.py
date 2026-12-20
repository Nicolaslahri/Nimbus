"""Event fan-out and command intake between nimbusd and the paired phones.

Out: `PhoneBridge.hook` is registered in nimbusd's EMIT_HOOKS. It runs on whatever thread emitted the event (usually the
task thread), so it only filters, stamps a seq, appends to the bounded ring and puts the frame on each client's bounded
queue. It never blocks on I/O and never raises.

In: `PhoneBridge.handle` maps authenticated phone commands (task, cancel, confirm_answer, review_answer, quick, ping)
to the same calls the bar makes on the daemon. The gateway authenticates the device first and tells us who it was
(`device`) and whether the request carried a fresh signature (`fresh`, needed to approve an extreme confirm).

Reconnect: `connect(last_seq, epoch)` returns the frames after last_seq from the ring, or one full state snapshot when
the gap is too large (or the daemon restarted)."""
from __future__ import annotations

import os
import re
import threading
import time
import uuid

try:  # run as the `phone` package (nimbusd) or as a plain module (tests may import either way)
    from . import filter as pfilter
    from .ring import ClientQueue, Ring
except ImportError:  # pragma: no cover
    import filter as pfilter  # type: ignore
    from ring import ClientQueue, Ring  # type: ignore

MAX_TEXT = 4000
MAX_ATTACHMENTS = 8
MAX_STEPS = 40
ASK_BEFORE = re.compile(r"^[a-z_]{1,20}$")
DEVICE_CHARS = re.compile(r"[^A-Za-z0-9 ._\-]")


def wall_ms() -> int:
    return int(time.time() * 1000)


def _device_label(device) -> str:
    """Who answered, for confirm_done.by: 'phone:Pixel 8'. Cleaned and short; ids are not secrets but names are user text."""
    name = DEVICE_CHARS.sub("", str(device or ""))[:40].strip()
    return f"phone:{name}" if name else "phone"


class PhoneBridge:
    def __init__(self, daemon=None, ring_size: int = 500, queue_size: int = 256, clock=wall_ms,
                 quick_actions: list | None = None, attach_roots: list | None = None,
                 notify_after_s: float = 20.0) -> None:
        self.daemon = daemon
        self.ring = Ring(ring_size)
        self.queue_size = queue_size
        self.clock = clock
        self.epoch = uuid.uuid4().hex[:12]
        self.quick_actions = {str(a["id"]): a for a in (quick_actions or []) if isinstance(a, dict) and a.get("id") and a.get("prompt")}
        self.attach_roots = [os.path.realpath(r) for r in (attach_roots or [])]
        self.notify_after_ms = int(notify_after_s * 1000)
        self.on_notify: list = []          # callables(payload): push gateway, in-app toasts (must not block)
        self.on_publish: list = []         # callables(frame): the gateway's broadcast; sees ring frames and toasts (must not block)
        self._lock = threading.RLock()
        self._clients: dict[str, ClientQueue] = {}
        self._reset_state()
        self.enabled = True

    # ------------------------------------------------------------------ state kept for snapshots
    def _reset_state(self) -> None:
        self.phase, self.status_text = "idle", ""
        self.task: dict | None = None
        self.steps: dict[str, dict] = {}
        self.confirm: dict | None = None
        self.review: dict | None = None
        self.last_result: dict | None = None
        self._n = 0

    def _apply(self, f: dict) -> dict:
        """Update the snapshot state from an outgoing frame; may enrich the frame. Caller holds the lock."""
        t = f["t"]
        if t == "state":
            self.phase, self.status_text = f["phase"], f.get("text", "")
        elif t == "step":
            sid = f.get("id", "")
            if f["status"] == "running":
                self._n += 1
                self.steps[sid] = {"id": sid, "n": self._n, "title": f.get("title", ""), "status": "running",
                                   "icon": f.get("icon", "bolt")}
                f["n"] = self._n
                self.phase = "acting"
                while len(self.steps) > MAX_STEPS:
                    self.steps.pop(next(iter(self.steps)))
            else:
                s = self.steps.get(sid)
                if s is not None:
                    s["status"] = f["status"]
                    f["n"], f["title"] = s["n"], s["title"]
                    if f.get("error"):
                        s["error"] = f["error"]
        elif t == "confirm":
            self.confirm = dict(f)
        elif t == "confirm_done":
            if self.confirm and self.confirm.get("id") == f.get("id"):
                self.confirm = None
        elif t == "review":
            self.review = dict(f)
        elif t == "review_end":
            if self.review and self.review.get("id") == f.get("id"):
                self.review = None
        elif t == "result":
            self.last_result = dict(f)
            self.phase = "done" if f.get("ok") else "error"
            for s in self.steps.values():
                if s["status"] == "running":
                    s["status"] = "stopped"
            self.confirm = self.review = None
        return f

    def snapshot(self) -> dict:
        """A full state frame: enough for a phone that missed frames to redraw everything."""
        with self._lock:
            return {"t": "state", "snapshot": True, "seq": self.ring.head, "epoch": self.epoch,
                    "phase": self.phase, "text": self.status_text, "busy": self._busy(),
                    "task": dict(self.task) if self.task else None,
                    "steps": [dict(s) for s in self.steps.values()],
                    "confirm": dict(self.confirm) if self.confirm else None,
                    "review": dict(self.review) if self.review else None,
                    "result": dict(self.last_result) if self.last_result else None,
                    "now_ms": self.clock()}

    def _busy(self) -> bool:
        t = getattr(self.daemon, "task", None)
        return bool(t and getattr(t, "_running", False) and not getattr(t, "stopped", False))

    # ------------------------------------------------------------------ out: the emit hook
    def hook(self, ev: str, data) -> None:
        """Registered in nimbusd.EMIT_HOOKS. Fast, non-blocking, never raises."""
        if not self.enabled:
            return
        try:
            for f in pfilter.to_frames(ev, data, self.clock()):
                self.publish(f)
        except Exception:  # noqa: BLE001  (a phone problem must never touch a task)
            pass

    def publish(self, frame: dict) -> dict:
        """Stamp, remember and fan out one frame."""
        with self._lock:
            f = self._apply(dict(frame))
            out = self.ring.append(f)
            note = None
            if f["t"] in ("confirm", "review", "result"):
                note = pfilter.notify_for(f, self._task_ms(), self.notify_after_ms)
            queues = list(self._clients.values())
        for q in queues:
            q.put(out)
        self._fan(out)
        if note:
            self._notify(note, queues)
        return out

    def _fan(self, frame: dict) -> None:
        for cb in list(self.on_publish):
            try:
                cb(frame)
            except Exception:  # noqa: BLE001
                pass

    def _task_ms(self) -> int:
        t = self.task
        return max(0, self.clock() - t["started_ms"]) if t else 0

    def _notify(self, note: dict, queues: list) -> None:
        self._fan(note)
        for q in queues:
            q.put(note)  # not in the ring: a toast replayed an hour later is noise
        for cb in list(self.on_notify):
            try:
                cb(note)
            except Exception:  # noqa: BLE001
                pass

    def task_started(self, text: str, source: str = "pc") -> None:
        """A task began (any source). Resets the step list and tells phones what is running."""
        with self._lock:
            self.steps.clear()
            self._n = 0
            self.last_result = None
            self.task = {"text": pfilter.scrub(text, 300), "source": pfilter.scrub(source, 20) or "pc",
                         "started_ms": self.clock()}
        self.publish({"t": "task", "text": self.task["text"], "source": self.task["source"],
                      "started_ms": self.task["started_ms"]})
        self.publish({"t": "state", "phase": "thinking", "text": ""})

    def set_phase(self, phase: str, text: str = "") -> None:
        """For the gateway's own states (listening while audio streams in, transcribing...)."""
        if phase in ("idle", "listening", "transcribing", "thinking", "acting", "done", "error"):
            self.publish({"t": "state", "phase": phase, "text": pfilter.scrub(text, 200)})

    # ------------------------------------------------------------------ clients and replay
    def connect(self, client_id: str, last_seq=None, epoch=None) -> tuple[ClientQueue, list[dict]]:
        """Register a phone. Returns its live queue and the frames to send first: the missed ones from the ring when
        the gap is small enough, else one full snapshot. The queue is registered before the replay is read under one
        lock, so no frame is lost between the two."""
        q = ClientQueue(self.queue_size)
        with self._lock:
            old = self._clients.pop(client_id, None)
            self._clients[client_id] = q
            missed = None
            if last_seq is not None and epoch == self.epoch:
                missed = self.ring.since(last_seq)
            first = missed if missed is not None else [self.snapshot()]
        if old is not None:
            old.close()
        return q, first

    def resync(self) -> dict:
        """What to send a client whose queue overflowed (ClientQueue.take_lost)."""
        return self.snapshot()

    def disconnect(self, client_id: str, q: ClientQueue | None = None) -> None:
        with self._lock:
            cur = self._clients.get(client_id)
            if cur is not None and (q is None or cur is q):
                del self._clients[client_id]
                cur.close()

    def kick(self, client_id: str) -> None:
        """Revoked device: drop its queue (closing wakes its sender thread)."""
        self.disconnect(client_id)

    def clients(self) -> list[str]:
        with self._lock:
            return list(self._clients)

    # ------------------------------------------------------------------ in: commands from phones
    def handle(self, frame, device: str = "", fresh: bool = False) -> dict:
        """One authenticated command from a phone. Returns an ack frame {t:'ack', re, ok, ...}."""
        if not isinstance(frame, dict):
            return self._ack("?", False, "bad_frame")
        kind = frame.get("t")
        fn = {"task": self._cmd_task, "cancel": self._cmd_cancel, "confirm_answer": self._cmd_confirm,
              "review_answer": self._cmd_review, "quick": self._cmd_quick, "ping": self._cmd_ping}.get(kind)
        if fn is None:
            return self._ack(kind, False, "unknown_command")
        try:
            out = fn(frame, device, fresh)
        except Exception:  # noqa: BLE001
            out = self._ack(kind, False, "failed")
        cid = frame.get("cid")
        if isinstance(cid, str) and 0 < len(cid) <= 64 and out.get("t") == "ack":
            out["cid"] = cid  # lets the phone match the answer to the message it typed
        return out

    @staticmethod
    def _ack(kind, ok: bool, error: str = "", **extra) -> dict:
        out = {"t": "ack", "re": kind if isinstance(kind, str) else "?", "ok": ok}
        if error:
            out["error"] = error
        out.update(extra)
        return out

    def _cmd_ping(self, f, device, fresh) -> dict:
        return {"t": "pong", "now_ms": self.clock()}

    def _attachments(self, f) -> list[str] | None:
        """Paths of files the gateway already stored in quarantine; anything outside the allowed folders is refused."""
        raw = f.get("attachments") or []
        if not isinstance(raw, list) or len(raw) > MAX_ATTACHMENTS:
            return None
        out = []
        for a in raw:
            p = a.get("path") if isinstance(a, dict) else a
            if not isinstance(p, str) or not p:
                return None
            rp = os.path.realpath(p)
            if not any(rp == r or rp.startswith(r + os.sep) for r in self.attach_roots) or not os.path.isfile(rp):
                return None
            out.append(rp)
        return out

    def _cmd_task(self, f, device, fresh, text=None, source="phone") -> dict:
        text = f.get("text") if text is None else text
        if not isinstance(text, str) or not text.strip():
            return self._ack("task", False, "empty")
        if len(text) > MAX_TEXT:
            return self._ack("task", False, "too_long")
        paths = self._attachments(f)
        if paths is None:
            return self._ack("task", False, "bad_attachment")
        if paths:
            text = text.strip() + "\n" + "\n".join(f"[attached file: {p}]" for p in paths)
        ask = f.get("ask_before")
        ask = ask if isinstance(ask, str) and ASK_BEFORE.match(ask) else None
        d = self.daemon
        if d is None or not hasattr(d, "start_task"):
            return self._ack("task", False, "no_daemon")
        if self._busy():
            return self._ack("task", False, "busy")
        ok = d.start_task(text.strip(), source=source, ask_before=ask)  # never ask_deletes: the daemon's own default rules
        return self._ack("task", bool(ok), "" if ok else "busy")

    def _cmd_quick(self, f, device, fresh) -> dict:
        a = self.quick_actions.get(str(f.get("id", "")))
        if a is None:
            return self._ack("quick", False, "unknown_quick")
        r = self._cmd_task({"ask_before": a.get("ask_before")}, device, fresh, text=str(a["prompt"]))
        r["re"] = "quick"
        return r

    def _running_task(self):
        t = getattr(self.daemon, "task", None)
        return t if t is not None and getattr(t, "_running", False) else None

    def _cmd_cancel(self, f, device, fresh) -> dict:
        t = self._running_task()
        if t is None:
            return self._ack("cancel", False, "nothing_running")
        t.stop("stopped from your phone")
        return self._ack("cancel", True)

    def _cmd_confirm(self, f, device, fresh) -> dict:
        cid, ok = f.get("id"), f.get("ok")
        if not isinstance(cid, str) or not cid or not isinstance(ok, bool):
            return self._ack("confirm_answer", False, "bad_frame")
        with self._lock:
            c = self.confirm
        if ok and c is not None and c.get("id") == cid and c.get("extreme", True) and not fresh:
            return self._ack("confirm_answer", False, "needs_fresh_signature")  # approving needs a signature under 30 s old
        t = self._running_task()
        if t is None:
            return self._ack("confirm_answer", False, "nothing_running")
        accepted = t.answer_confirm(cid, ok, source="phone", by=_device_label(device))  # source: the wallet only takes a phone yes for Pay, when enabled
        # accepted False: another device or the PC answered first (or it timed out); confirm_done already went out
        return self._ack("confirm_answer", True, accepted=accepted is not False, late=accepted is False)

    def _cmd_review(self, f, device, fresh) -> dict:
        cid, do = f.get("id"), f.get("do")
        if not isinstance(cid, str) or do not in ("cancel", "now"):
            return self._ack("review_answer", False, "bad_frame")
        t = self._running_task()
        if t is None or not hasattr(t, "answer_review"):
            return self._ack("review_answer", False, "nothing_running")
        t.answer_review(cid, do)
        return self._ack("review_answer", True)


# ---------------------------------------------------------------------- wiring into nimbusd
class Phone:
    """What nimbusd holds: the bridge plus the service (gateway and friends), started only when phone access is on."""

    def __init__(self, daemon, emit, hooks: list, cfg: dict, state_dir: str | None = None, gateway_kw: dict | None = None,
                 **parts) -> None:
        self.daemon, self.emit, self.hooks = daemon, emit, hooks
        pc = cfg.get("phone") if isinstance(cfg.get("phone"), dict) else {}
        self.cfg = pc
        self.bridge = PhoneBridge(daemon, quick_actions=pc.get("quick_actions"), attach_roots=pc.get("attach_roots"),
                                  ring_size=int(pc.get("ring_size", 500)))
        self.service = None
        self.on = False
        try:
            from .service import PhoneService
            self.service = PhoneService(daemon, self.bridge, emit, pc, state_dir=state_dir, gateway_kw=gateway_kw, **parts)
        except Exception:  # noqa: BLE001  (a broken phone folder must not hurt the daemon)
            self.service = None
        self.gateway = None
        if self.service is not None and self.service.effective("enabled"):
            self.enable()

    def enable(self) -> bool:
        """Register the hooks and start the gateway. Idempotent. False when the gateway could not start."""
        if self.on:
            return True
        svc = self.service
        if svc is None or not svc.start():
            return False
        self.bridge.enabled = True
        for h in (self.bridge.hook, svc.observe):
            if h not in self.hooks:
                self.hooks.append(h)
        self.gateway = svc.gateway
        self.on = True
        return True

    def disable(self) -> None:
        for h in (self.bridge.hook, getattr(self.service, "observe", None)):
            if h in self.hooks:
                self.hooks.remove(h)
        self.bridge.enabled = False
        for cid in self.bridge.clients():
            self.bridge.kick(cid)
        if self.service is not None:
            self.service.stop()
        self.gateway = None
        self.on = False

    def command(self, o: dict) -> None:
        """stdin {"cmd":"phone","what":...} from the bar: pairing, revoking and the four switches."""
        svc = self.service
        if svc is None:
            return
        what = str(o.get("what", ""))
        if what == "setting" and o.get("key") == "enabled" and isinstance(o.get("value"), bool):
            svc.settings["enabled"] = o["value"]
            svc._save_settings()  # noqa: SLF001
            self.enable() if o["value"] else self.disable()
            svc.refresh_devices()
            return
        if what == "enable":
            svc.settings["enabled"] = True
            svc._save_settings()  # noqa: SLF001
            self.enable()
        elif what == "disable":
            svc.settings["enabled"] = False
            svc._save_settings()  # noqa: SLF001
            self.disable()
        elif what != "pair_start" or self.on:
            svc.command(o)
            return
        svc.refresh_devices()

    def answer_pc_confirm(self, cid: str, ok: bool) -> bool:
        """A card the bar answered: True when it was the screen-view card, which never reaches a task."""
        return bool(self.service and self.service.answer_pc_confirm(cid, ok))

    def kill_phrase(self, text: str) -> bool:
        return bool(self.service and self.service.kill_phrase(text))

    def task_started(self, text: str, source: str = "pc") -> None:
        if self.on:
            self.bridge.task_started(text, source)

    def shutdown(self) -> None:
        if self.service is not None:
            self.service.shutdown()


def attach(daemon, emit, hooks: list, cfg: dict) -> Phone:
    """Called once from Daemon.loop. Off unless the user turned it on (config literal true, or the Phone switch)."""
    return Phone(daemon, emit, hooks, cfg)
