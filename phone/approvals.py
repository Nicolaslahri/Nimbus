"""Server-side approvals for the phone gateway: confirm cards, review pauses, extreme actions.

The daemon decides what needs a yes (`confirm`) and when a pause is running (`review`). This module is the
gateway's memory of those: it records them as they are emitted, answers a phone's "approve", "cancel" or
"send now" against that record, and refuses anything the record does not support. The phone never decides
what is extreme, how long a card lives, or whether a card exists; it only answers.

Events in (from the EMIT hook, on the task thread, never blocks):

    confirm       {id, summary, countdown_s, t0_ms, extreme}
    confirm_done  {id, by, ok?}
    review        {id, category, label, short, now_label, seconds, t0_ms, ...}
    review_end    {id, outcome, source}

Frames from the phone (already authenticated by `auth.Authenticator`; `device` is its registry record):

    confirm_answer {id, ok, ts?, nonce?, sig?}      sig covers auth.canonical_confirm(device, id, ok, ts, nonce)
    review_answer  {id, do: "cancel" | "now"}

Frames out (`Result.frame()`):

    confirm_ack / review_ack {t, id, accepted, code}
    pending_sync {t, confirms: [...], reviews: [...]}   (snapshot for hello and reconnect)

Rules:
- First answer wins. A second answer gets `already_answered`.
- A card is answerable until its countdown ends plus a small grace; after that `expired`.
- Cancel (ok false) never needs more than the device being paired. A phone can always say no.
- Approving an extreme confirm needs a fresh signature (under 30 s old, made after the card was shown) over this
  exact confirm. Without one the answer is refused with `approve_on_pc`: the card stays up for the PC.
- Nothing here talks to the network or Qt. The clock is injectable so tests never sleep.
"""
import re
import threading
import time

from .auth import AuthError, FRESH_S

GRACE_S = 2.0
DEFAULT_COUNTDOWN_S = 60.0
MAX_COUNTDOWN_S = 300.0
MAX_SUMMARY = 600
MAX_LABEL = 160
MAX_PENDING = 32
MAX_RESOLVED = 128
FUTURE_SLACK_S = 5.0
REVIEW_ACTIONS = ("cancel", "now")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Codes the phone UI knows how to word. Anything else is shown as a generic failure.
CODES = ("ok", "approve_on_pc", "stale_signature", "bad_signature", "bad_timestamp_or_nonce", "replay",
         "unknown_device", "unknown_confirm", "unknown_review", "already_answered", "expired",
         "bad_request", "error")


def clean_text(value, limit, keep_newlines=True):
    """Text that is safe to put on a card: str only, control characters removed, length capped."""
    if not isinstance(value, str):
        return ""
    value = _CTRL_RE.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    if not keep_newlines:
        value = " ".join(value.split())
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _num(value, default, lo, hi):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    if n != n or n in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, n))


class Result:
    """What happened to one answer. `accepted` means the daemon was told; `code` says why not otherwise."""

    __slots__ = ("kind", "id", "accepted", "code", "by", "ok", "status")

    def __init__(self, kind, id, accepted, code, by=None, ok=None, status=200):
        self.kind, self.id, self.accepted, self.code = kind, id, bool(accepted), code
        self.by, self.ok, self.status = by, ok, status

    @property
    def need_pc(self):
        return self.code == "approve_on_pc"

    def frame(self):
        return {"t": f"{self.kind}_ack", "id": self.id, "accepted": self.accepted, "code": self.code}

    def done_event(self):
        """The `confirm_done` the gateway should fan out to every client (and the daemon may emit too)."""
        if self.kind != "confirm" or not self.accepted:
            return None
        return {"id": self.id, "by": self.by, "ok": self.ok}

    def __repr__(self):
        return f"Result({self.kind}, {self.id!r}, accepted={self.accepted}, code={self.code!r})"


class _Confirm:
    __slots__ = ("id", "summary", "countdown_s", "t0", "extreme", "answered")

    def __init__(self, id, summary, countdown_s, t0, extreme):
        self.id, self.summary, self.countdown_s, self.t0, self.extreme = id, summary, countdown_s, t0, extreme
        self.answered = False

    @property
    def expires(self):
        return self.t0 + self.countdown_s

    def frame(self):
        return {"t": "confirm", "id": self.id, "summary": self.summary, "countdown_s": self.countdown_s,
                "t0_ms": int(self.t0 * 1000), "extreme": self.extreme}


class _Review:
    __slots__ = ("id", "category", "label", "short", "now_label", "seconds", "t0", "kind", "answered")

    def __init__(self, id, category, label, short, now_label, seconds, t0, kind):
        self.id, self.category, self.label, self.short = id, category, label, short
        self.now_label, self.seconds, self.t0, self.kind = now_label, seconds, t0, kind
        self.answered = False

    @property
    def expires(self):
        return self.t0 + self.seconds

    def frame(self):
        # No rect or pointer: screen coordinates are of no use on the phone and stay on the PC.
        return {"t": "review", "id": self.id, "category": self.category, "label": self.label,
                "short": self.short, "now_label": self.now_label, "seconds": self.seconds,
                "t0_ms": int(self.t0 * 1000), "kind": self.kind}


class Approvals:
    """Pending confirms and review pauses, and validation of the answers phones send for them.

    auth            an `auth.Authenticator` (only `verify_confirm` and `registry.get` are used)
    confirm_sink    callable(cid, ok, by) -> None, normally `Daemon.answer_confirm` wrapped for the active task
    review_sink     callable(rid, do, by) -> None, normally the daemon's review answer
    clock           callable returning seconds since the epoch
    """

    def __init__(self, auth, confirm_sink, review_sink, clock=time.time, max_pending=MAX_PENDING):
        self.auth = auth
        self._confirm_sink = confirm_sink
        self._review_sink = review_sink
        self._clock = clock
        self._max = int(max_pending)
        self._lock = threading.Lock()
        self._confirms = {}
        self._reviews = {}
        self._resolved = {}  # id -> by, bounded, so a late second answer can be told "already answered"

    # ------------------------------------------------------------------ events in

    def observe(self, ev, data):
        """Feed one daemon event. Returns the sanitised frame to fan out, or None for anything else.

        Cheap and non-blocking: hooks run on the task thread."""
        if not isinstance(data, dict):
            return None
        if ev == "confirm":
            return self._on_confirm(data)
        if ev == "confirm_done":
            return self._on_confirm_done(data)
        if ev == "review":
            return self._on_review(data)
        if ev == "review_end":
            return self._on_review_end(data)
        return None

    def _t0(self, data, now):
        ms = _num(data.get("t0_ms"), None, 0, 4e12) if data.get("t0_ms") is not None else None
        if ms is None:
            return now
        return min(ms / 1000.0, now + FUTURE_SLACK_S)

    def _on_confirm(self, data):
        cid = data.get("id")
        if not isinstance(cid, str) or not _ID_RE.match(cid):
            return None
        now = self._clock()
        rec = _Confirm(
            cid,
            clean_text(data.get("summary"), MAX_SUMMARY),
            _num(data.get("countdown_s"), DEFAULT_COUNTDOWN_S, 1, MAX_COUNTDOWN_S),
            self._t0(data, now),
            # Only the daemon decides, and an event that does not say is treated as extreme (fail closed): a daemon
            # that never learned the flag must not let a phone approve a payment or a delete with a bare "yes".
            # An explicit non-true value (False, None, "true", 1) is an ordinary confirm.
            data.get("extreme") is True or "extreme" not in data,
        )
        with self._lock:
            self._purge(now)
            self._confirms[cid] = rec
            while len(self._confirms) > self._max:
                self._confirms.pop(next(iter(self._confirms)))
        return rec.frame()

    def _on_confirm_done(self, data):
        cid = data.get("id")
        if not isinstance(cid, str):
            return None
        by = clean_text(data.get("by"), 60, keep_newlines=False) or "pc"
        with self._lock:
            self._confirms.pop(cid, None)
            self._remember(cid, by)
        frame = {"t": "confirm_done", "id": cid, "by": by}
        if isinstance(data.get("ok"), bool):
            frame["ok"] = data["ok"]
        return frame

    def _on_review(self, data):
        rid = data.get("id")
        if not isinstance(rid, str) or not _ID_RE.match(rid):
            return None
        now = self._clock()
        short = clean_text(data.get("short"), 24, keep_newlines=False)
        rec = _Review(
            rid,
            clean_text(data.get("category"), 24, keep_newlines=False),
            clean_text(data.get("label"), MAX_LABEL, keep_newlines=False),
            short,
            clean_text(data.get("now_label"), 24, keep_newlines=False) or "Do it now",
            _num(data.get("seconds"), 5.0, 0.5, 15.0),
            self._t0(data, now),
            clean_text(data.get("kind"), 16, keep_newlines=False),
        )
        with self._lock:
            self._purge(now)
            self._reviews[rid] = rec
            while len(self._reviews) > self._max:
                self._reviews.pop(next(iter(self._reviews)))
        return rec.frame()

    def _on_review_end(self, data):
        rid = data.get("id")
        if not isinstance(rid, str):
            return None
        with self._lock:
            self._reviews.pop(rid, None)
            self._remember(rid, "review")
        return {"t": "review_end", "id": rid,
                "outcome": clean_text(data.get("outcome"), 24, keep_newlines=False),
                "source": clean_text(data.get("source"), 24, keep_newlines=False)}

    def _remember(self, key, by):
        self._resolved[key] = by
        while len(self._resolved) > MAX_RESOLVED:
            self._resolved.pop(next(iter(self._resolved)))

    def _purge(self, now):
        """Forget cards whose time and grace ran out (the daemon has already treated them as denied)."""
        for table in (self._confirms, self._reviews):
            for k in [k for k, r in table.items() if now > r.expires + GRACE_S]:
                table.pop(k)

    # ------------------------------------------------------------------ snapshot

    def snapshot(self):
        """One frame with everything still answerable; sent on hello and after a reconnect."""
        with self._lock:
            self._purge(self._clock())
            return {"t": "pending_sync",
                    "confirms": [r.frame() for r in self._confirms.values() if not r.answered],
                    "reviews": [r.frame() for r in self._reviews.values() if not r.answered]}

    def pending_confirm(self, cid):
        with self._lock:
            rec = self._confirms.get(cid)
            return rec.frame() if rec else None

    # ------------------------------------------------------------------ answers

    def answer_confirm(self, device, frame):
        """Validate and apply a `confirm_answer`. Returns a Result; never raises for bad client input."""
        if not isinstance(frame, dict) or not isinstance(device, dict) or not device.get("id"):
            return Result("confirm", "", False, "bad_request", status=400)
        cid = frame.get("id")
        ok = frame.get("ok")
        if not isinstance(cid, str) or not _ID_RE.match(cid) or not isinstance(ok, bool):
            return Result("confirm", cid if isinstance(cid, str) else "", False, "bad_request", status=400)
        if not self._device_live(device):
            return Result("confirm", cid, False, "unknown_device", status=401)
        now = self._clock()
        with self._lock:
            rec = self._confirms.get(cid)
            if rec is None:
                code = "already_answered" if cid in self._resolved else "unknown_confirm"
                return Result("confirm", cid, False, code, status=409 if code == "already_answered" else 404)
            if rec.answered:
                return Result("confirm", cid, False, "already_answered", status=409)
            if now > rec.expires + GRACE_S:
                self._confirms.pop(cid, None)
                return Result("confirm", cid, False, "expired", status=410)
            extreme, t0 = rec.extreme, rec.t0
        if ok and extreme:
            code = self._check_signature(device, cid, frame, t0)
            if code:
                return Result("confirm", cid, False, code, status=403)
        by = "phone:" + (clean_text(device.get("name"), 40, keep_newlines=False) or str(device["id"])[:8])
        with self._lock:
            # re-check under the lock: two phones answering at once, exactly one wins
            rec = self._confirms.get(cid)
            if rec is None or rec.answered:
                return Result("confirm", cid, False, "already_answered", status=409)
            rec.answered = True
            self._confirms.pop(cid, None)
            self._remember(cid, by)
        try:
            self._confirm_sink(cid, ok, by)
        except Exception:  # noqa: BLE001  (the daemon side failed; the card was spent, the PC can still answer)
            return Result("confirm", cid, False, "error", status=500)
        return Result("confirm", cid, True, "ok", by=by, ok=ok)

    def _check_signature(self, device, cid, frame, t0):
        """None when the fresh per-confirm signature is good, else the refusal code."""
        ts, nonce, sig = frame.get("ts"), frame.get("nonce"), frame.get("sig")
        if not (isinstance(sig, str) and isinstance(nonce, str) and ts is not None):
            return "approve_on_pc"
        try:
            ts_ms = int(ts)
        except (TypeError, ValueError):
            return "bad_timestamp_or_nonce"
        if ts_ms / 1000.0 < t0 - 2.0:
            return "stale_signature"  # signed before the card existed: cannot be an answer to it
        try:
            self.auth.verify_confirm(device["id"], cid, True, ts_ms, nonce, sig, max_age=FRESH_S)
        except AuthError as e:
            return e.code if e.code in CODES else "bad_signature"
        return None

    def _device_live(self, device):
        reg = getattr(self.auth, "registry", None)
        if reg is None:
            return True
        try:
            return reg.get(device["id"]) is not None
        except Exception:  # noqa: BLE001
            return False

    def answer_review(self, device, frame):
        """Validate and apply a `review_answer` ({id, do: cancel|now}). First answer wins."""
        if not isinstance(frame, dict) or not isinstance(device, dict) or not device.get("id"):
            return Result("review", "", False, "bad_request", status=400)
        rid, do = frame.get("id"), frame.get("do")
        if not isinstance(rid, str) or not _ID_RE.match(rid) or do not in REVIEW_ACTIONS:
            return Result("review", rid if isinstance(rid, str) else "", False, "bad_request", status=400)
        if not self._device_live(device):
            return Result("review", rid, False, "unknown_device", status=401)
        now = self._clock()
        with self._lock:
            rec = self._reviews.get(rid)
            if rec is None:
                code = "already_answered" if rid in self._resolved else "unknown_review"
                return Result("review", rid, False, code, status=409 if code == "already_answered" else 404)
            if rec.answered:
                return Result("review", rid, False, "already_answered", status=409)
            if now > rec.expires + GRACE_S:
                self._reviews.pop(rid, None)
                return Result("review", rid, False, "expired", status=410)
            rec.answered = True
        by = "phone:" + (clean_text(device.get("name"), 40, keep_newlines=False) or str(device["id"])[:8])
        try:
            self._review_sink(rid, do, by)
        except Exception:  # noqa: BLE001
            with self._lock:
                rec.answered = False
            return Result("review", rid, False, "error", status=500)
        return Result("review", rid, True, "ok", by=by, ok=(do == "now"))
