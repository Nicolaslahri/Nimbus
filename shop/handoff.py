# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""User takeover during an order: OTP, UPI, 3-DS, CVV, and reading the result afterwards.

Rules this module enforces by construction:
  * Nothing here can press Pay. There is no click, pay or submit call on any object this module accepts. A wait
    ends in DONE, CANCELLED or UNCONFIRMED; it never ends in a payment action, whatever the clock says.
  * While the user is in control, screen capture is paused (CaptureGate) and the page is probed only for a fixed
    vocabulary ("pending", "done", ...). Page text never goes to the model and never into an event.
  * A phone OTP or a card OTP is typed by the user in the page. A CVV is typed in a native Nimbus field and passed
    to `cvv_sink` (the secret channel to the extension) as a SecretBuf, which is wiped right after.
  * Payment waits need the cart hash the user confirmed. Without it the wait refuses to start.
  * Events carry only fixed copy and enums (see wallet.events "handoff"). Nothing about the page is emitted.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Optional, Protocol

from wallet import events as wevents
from wallet.backends.base import SecretBuf


class State(str, Enum):
    IDLE = "idle"
    WAITING_USER_OTP = "waiting_user_otp"
    WAITING_USER_UPI = "waiting_user_upi"
    WAITING_USER_3DS = "waiting_user_3ds"
    WAITING_USER_CVV = "waiting_user_cvv"
    CONFIRMING_RESULT = "confirming_result"
    DONE = "done"
    CANCELLED = "cancelled"
    UNCONFIRMED = "unconfirmed"   # we could not tell whether the order went through; the user must check

    @property
    def waiting(self) -> bool:
        return self.value.startswith("waiting_user_")


WAIT_STATES = (State.WAITING_USER_OTP, State.WAITING_USER_UPI, State.WAITING_USER_3DS, State.WAITING_USER_CVV)
TERMINAL = (State.DONE, State.CANCELLED, State.UNCONFIRMED)
# The wallet.events schema has no "unconfirmed"; it is shown as cancelled with an explicit message.
_EVENT_STATE = {State.UNCONFIRMED: "cancelled"}

# The only text this module shows. Written here, never taken from a page.
COPY: dict[str, str] = {
    "otp_login": "Type the code you received in the browser. Nimbus cannot see it.",
    "otp_login_missing": "Enter the code in the browser window. Nimbus could not find the box.",
    "otp_wrong": "That code was not accepted. Try again or request a new one.",
    "otp_pay": "Enter the one-time code from your bank in the browser. Nimbus cannot see it.",
    "upi_qr": "Scan the QR code in the browser with your UPI app and approve the payment.",
    "upi_app": "Check your UPI app and approve the payment request.",
    "3ds": "Finish the bank check in the browser window (card OTP or app approval).",
    "cvv": "Type your card CVV below. It goes straight to the page and is not saved.",
    "cvv_bad": "A CVV is 3 or 4 digits.",
    "confirming": "Checking the order result...",
    "still_waiting": "Still waiting for you. Nothing will be paid until you finish.",
    "cancelled": "Stopped. Nimbus did not press anything.",
    "cancelled_paid_maybe": "Stopped. If you already approved in your bank or UPI app, check the merchant's orders.",
    "wrong_site": "The browser left the shop. Nimbus stopped and did not press anything.",
    "gave_up": "Stopped waiting. Nimbus did not press anything.",
    "unconfirmed": "Could not confirm the order. Check the merchant's orders page before trying again.",
    "failed": "The payment did not go through. Nothing was charged by Nimbus.",
    "placed": "Order placed.",
    "gone": "The payment page closed before it finished. Check the merchant's orders.",
}

_ORDER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#/-]{3,39}$")
_CVV = re.compile(r"^[0-9]{3,4}$")


class HandoffError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ collaborators
class Page(Protocol):
    """What the extension exposes for takeover. Every answer is from a fixed vocabulary, never page text."""

    def reveal_field(self, kind: str) -> bool: ...        # scroll/focus the OTP or card box into view; False if not found
    def probe(self, kind: str) -> str: ...                # "pending" | "done" | "failed" | "wrong_code" | "gone"
    def origin(self) -> Optional[str]: ...                # the tab's current https origin, or None
    def upi_view(self) -> str: ...                        # "qr" | "app"
    def snapshot(self) -> Mapping[str, Any]: ...          # bounded structure for the adapter (titles, ids, prices)


class Adapter(Protocol):
    def read_result(self, snapshot: Mapping[str, Any]) -> Optional[Mapping[str, Any]]: ...


class CaptureGate:
    """Reference-counted pause for screenshots and screen capture. Consumers ask allow_screenshot() before taking
    or attaching an image; while any hold exists the answer is False."""

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._holds: dict[int, str] = {}
        self._n = 0

    def pause(self, reason: str) -> int:
        with self._mu:
            self._n += 1
            self._holds[self._n] = reason[:40]
            return self._n

    def resume(self, token: int) -> None:
        with self._mu:
            self._holds.pop(token, None)

    @property
    def paused(self) -> bool:
        with self._mu:
            return bool(self._holds)

    def allow_screenshot(self) -> bool:
        return not self.paused


# ------------------------------------------------------------------------------------------------ who may say yes
LOCAL_SOURCES = frozenset({"local", "bar"})
YES_ACTIONS = frozenset({"pay", "confirm_extra", "approve_item", "allow_once", "allow_task", "continue"})


def answer_allowed(action: str, source: str, *, remote_pay_yes: bool = False) -> bool:
    """May `source` give this answer? Cancelling and denying are always fine from anywhere. A yes that spends money
    or releases a secret must come from this computer: the bar's own buttons, or (for Pay only) the local voice
    path. A phone, MCP, API or model answer counts only for Pay, and only if the user turned phone confirm on."""
    if action not in YES_ACTIONS:
        return action in ("cancel", "deny")
    if source in LOCAL_SOURCES:
        return True
    if action == "pay" and source == "voice":
        return True
    if action == "pay" and source in ("phone", "remote") and remote_pay_yes:
        return True
    return False


# ------------------------------------------------------------------------------------------------ result
@dataclass
class HandoffResult:
    state: State
    ok: bool = False
    reason: str = ""
    message: str = ""
    order_id: str = ""
    eta: str = ""
    total: Optional[float] = None

    def to_dict(self) -> dict:
        d = {"state": self.state.value, "ok": self.ok, "reason": self.reason, "message": self.message}
        if self.order_id:
            d["order_id"] = self.order_id
        if self.eta:
            d["eta"] = self.eta
        if self.total is not None:
            d["total"] = self.total
        return d


def clean_result(raw: Any) -> Optional[dict]:
    """A merchant adapter's read_result output reduced to what we trust: status, order id, ETA, total."""
    if not isinstance(raw, Mapping):
        return None
    status = raw.get("status")
    if status not in ("placed", "failed", "pending"):
        return None
    out: dict[str, Any] = {"status": status}
    oid = raw.get("order_id")
    if isinstance(oid, str) and _ORDER_ID.match(oid.strip()):
        out["order_id"] = oid.strip()
    eta = raw.get("eta")
    if isinstance(eta, str):
        out["eta"] = " ".join(eta.split())[:80]
    tot = raw.get("total")
    if isinstance(tot, (int, float)) and not isinstance(tot, bool) and 0 <= tot < 10_000_000:
        out["total"] = float(tot)
    if status == "placed" and "order_id" not in out:
        out["status"] = "pending"   # "placed" without a usable id is not proof; keep looking
    return out


# ------------------------------------------------------------------------------------------------ the state machine
class Handoff:
    def __init__(self, task: str, merchant: str, page: Page, adapter: Optional[Adapter] = None, *,
                 capture: Optional[CaptureGate] = None,
                 emit: Optional[Callable[[str, dict], None]] = None,
                 audit: Optional[Callable[..., Any]] = None,
                 cvv_sink: Optional[Callable[[SecretBuf], None]] = None,
                 allowed_origins: "tuple[str, ...] | list[str]" = (),
                 payment_origins: "tuple[str, ...] | list[str]" = (),
                 clock: Callable[[], float] = time.monotonic,
                 nap: Optional[Callable[[float], None]] = None,
                 poll_s: float = 1.0, nudge_s: float = 60.0, give_up_s: Optional[float] = None,
                 result_poll_s: float = 2.0, result_limit_s: float = 180.0) -> None:
        self.task, self.merchant = str(task)[:64], str(merchant)[:80]
        self.page, self.adapter = page, adapter
        self.capture = capture or CaptureGate()
        self._emit, self._audit, self._cvv_sink = emit, audit, cvv_sink
        self._allowed = tuple(allowed_origins)
        self._payment_origins = tuple(payment_origins)
        self._clock = clock
        self._wake = threading.Event()
        self._nap = nap
        self.poll_s, self.nudge_s = max(0.05, poll_s), nudge_s
        self.give_up_s = None if give_up_s is None else max(30.0, min(float(give_up_s), 3600.0))
        self.result_poll_s, self.result_limit_s = max(0.05, result_poll_s), result_limit_s
        self._mu = threading.RLock()
        self._state = State.IDLE
        self._message = ""
        self._cancelled = False
        self._cvv: Optional[SecretBuf] = None
        self._purpose = ""
        self._cart_hash = ""
        self._upi = "app"
        self._since = clock()
        self.history: list[State] = []

    # ---- observers
    @property
    def state(self) -> State:
        return self._state

    @property
    def cancellable(self) -> bool:
        return self._state.waiting or self._state is State.CONFIRMING_RESULT

    def view(self) -> dict:
        """What the card draws. Fixed copy and enums only."""
        s = self._state
        return {"task": self.task, "merchant": self.merchant, "state": s.value, "message": self._message,
                "cancellable": self.cancellable, "upi_view": self._upi if s is State.WAITING_USER_UPI else "",
                "purpose": self._purpose, "waited_s": int(max(0.0, self._clock() - self._since)),
                "secure_input": s is State.WAITING_USER_CVV}

    # ---- control
    def cancel(self) -> None:
        """Safe from any thread and any source. Ends the current wait; never presses anything."""
        with self._mu:
            if self._state.waiting or self._state is State.CONFIRMING_RESULT:
                self._cancelled = True
        self._wake.set()

    def submit_cvv(self, secret: SecretBuf) -> bool:
        """From the native secure field. Takes ownership of `secret` (it is wiped after use whatever happens)."""
        with self._mu:
            if self._state is not State.WAITING_USER_CVV or self._cvv is not None:
                secret.wipe()
                return False
            self._cvv = secret
        self._wake.set()
        return True

    # ---- internals
    def _set(self, state: State, message_key: str = "", *, text: str = "") -> None:
        with self._mu:
            self._state = state
            self._message = text or COPY.get(message_key, "")
            self._since = self._clock() if state.waiting or state is State.CONFIRMING_RESULT else self._since
            self.history.append(state)
        self._send()

    def _send(self) -> None:
        if not self._emit:
            return
        s = self._state
        data = {"task": self.task, "state": _EVENT_STATE.get(s, s.value), "merchant": self.merchant,
                "message": self._message, "cancellable": self.cancellable, "at": time.time()}
        out = wevents.safe_event("handoff", data)
        if out is not None:
            try:
                self._emit(out[0], out[1])
            except Exception:  # noqa: BLE001  (a broken sink must not break a takeover)
                pass

    def _audit_do(self, action: str, **fields: Any) -> None:
        if self._audit:
            try:
                self._audit(action, **fields)
            except Exception:  # noqa: BLE001
                pass

    def _sleep(self, seconds: float) -> None:
        if self._nap is not None:
            self._nap(seconds)
        else:
            self._wake.wait(seconds)
            self._wake.clear()

    def _origin_ok(self) -> bool:
        if not self._allowed:
            return True
        try:
            o = self.page.origin()
        except Exception:  # noqa: BLE001
            return False
        return o is None or o in self._allowed or o in self._payment_origins

    def _probe(self, kind: str) -> str:
        try:
            r = self.page.probe(kind)
        except Exception:  # noqa: BLE001
            return "gone"
        return r if r in ("pending", "done", "failed", "wrong_code", "gone") else "pending"

    def _begin(self, state: State, purpose: str, key: str, cart_hash: str = "") -> int:
        if self._state.waiting or self._state is State.CONFIRMING_RESULT:
            raise HandoffError("a takeover is already in progress")
        if purpose == "payment" and not cart_hash:
            raise HandoffError("payment steps need the cart hash the user confirmed")
        self._wake.clear()
        self._purpose = purpose
        if cart_hash:
            self._cart_hash = cart_hash
        token = self.capture.pause(f"handoff:{state.value}")
        self._set(state, key)
        return token

    def _finish(self, token: int, result: HandoffResult) -> HandoffResult:
        self.capture.resume(token)
        self._cancelled = False
        self._set(result.state, text=result.message)
        return result

    def _end_cancel(self, token: int, key: str = "cancelled", reason: str = "user_cancelled") -> HandoffResult:
        return self._finish(token, HandoffResult(State.CANCELLED, False, reason, COPY[key]))

    def _wait_loop(self, state: State, kind: str, token: int, *, check_cvv: bool = False,
                   cancel_key: str = "cancelled") -> HandoffResult:
        """Poll until the user finishes, cancels, leaves the site, or (if configured) we give up. Never pays."""
        started = self._clock()
        last_nudge = started
        try:
            while True:
                if self._cancelled:
                    return self._end_cancel(token, cancel_key)
                if check_cvv:
                    with self._mu:
                        secret, self._cvv = self._cvv, None
                    if secret is not None:
                        ok = self._pass_cvv(secret)
                        if ok:
                            return self._finish(token, HandoffResult(State.DONE, True, "cvv_sent", ""))
                        self._set(state, "cvv_bad")
                if not self._origin_ok():
                    return self._end_cancel(token, "wrong_site", "wrong_site")
                if kind:
                    r = self._probe(kind)
                    if r == "done":
                        return self._finish(token, HandoffResult(State.DONE, True, "user_finished", ""))
                    if r == "failed":
                        return self._finish(token, HandoffResult(State.DONE, False, "failed", COPY["failed"]))
                    if r == "gone":
                        return self._finish(token, HandoffResult(State.UNCONFIRMED, False, "page_gone", COPY["gone"]))
                    if r == "wrong_code" and self._message != COPY["otp_wrong"]:
                        self._set(state, "otp_wrong")
                now = self._clock()
                if self.give_up_s is not None and now - started >= self.give_up_s:
                    return self._end_cancel(token, "gave_up", "gave_up")
                if self.nudge_s and now - last_nudge >= self.nudge_s:
                    last_nudge = now
                    self._set(state, "still_waiting")
                self._sleep(self.poll_s)
        finally:
            self.capture.resume(token)   # idempotent; covers an exception escaping the loop
            # Whatever happened, a CVV that was handed over but not used does not survive the wait.
            with self._mu:
                left, self._cvv = self._cvv, None
            if left is not None:
                left.wipe()

    def _pass_cvv(self, secret: SecretBuf) -> bool:
        try:
            digits = secret.expose_str()
            if not _CVV.match(digits) or self._cvv_sink is None:
                return False
            self._cvv_sink(secret)
            return True
        except Exception:  # noqa: BLE001
            return False
        finally:
            secret.wipe()

    # ---- the takeovers
    def wait_login_otp(self) -> HandoffResult:
        """Phone-OTP login: bring the code box into view; the user types the code; we watch only for logged-in."""
        token = self._begin(State.WAITING_USER_OTP, "login", "otp_login")
        try:
            shown = self.page.reveal_field("one-time-code")
        except Exception:  # noqa: BLE001
            shown = False
        if not shown:
            self._set(State.WAITING_USER_OTP, "otp_login_missing")
        return self._wait_loop(State.WAITING_USER_OTP, "login", token)

    def wait_payment_otp(self, cart_hash: str) -> HandoffResult:
        token = self._begin(State.WAITING_USER_OTP, "payment", "otp_pay", cart_hash)
        try:
            self.page.reveal_field("one-time-code")
        except Exception:  # noqa: BLE001
            pass
        return self._wait_loop(State.WAITING_USER_OTP, "payment", token, cancel_key="cancelled_paid_maybe")

    def wait_3ds(self, cart_hash: str) -> HandoffResult:
        token = self._begin(State.WAITING_USER_3DS, "payment", "3ds", cart_hash)
        try:
            self.page.reveal_field("3ds")
        except Exception:  # noqa: BLE001
            pass
        return self._wait_loop(State.WAITING_USER_3DS, "payment", token, cancel_key="cancelled_paid_maybe")

    def wait_upi(self, cart_hash: str) -> HandoffResult:
        """Desktop UPI: the merchant shows a QR, or sends a collect request to the user's UPI app."""
        try:
            self._upi = "qr" if self.page.upi_view() == "qr" else "app"
        except Exception:  # noqa: BLE001
            self._upi = "app"
        token = self._begin(State.WAITING_USER_UPI, "payment", "upi_qr" if self._upi == "qr" else "upi_app", cart_hash)
        if self._upi == "qr":
            try:
                self.page.reveal_field("upi-qr")
            except Exception:  # noqa: BLE001
                pass
        return self._wait_loop(State.WAITING_USER_UPI, "payment", token, cancel_key="cancelled_paid_maybe")

    def wait_cvv(self, cart_hash: str) -> HandoffResult:
        """The merchant asks for the CVV of a saved (tokenised) card. The user types it in Nimbus's native field."""
        if self._cvv_sink is None:
            raise HandoffError("no secret channel for the CVV")
        token = self._begin(State.WAITING_USER_CVV, "payment", "cvv", cart_hash)
        return self._wait_loop(State.WAITING_USER_CVV, "", token, check_cvv=True)

    def confirm_result(self) -> HandoffResult:
        """After the user finished: poll the page for the order id and ETA through the merchant adapter.
        Ends in DONE (placed or failed), CANCELLED, or UNCONFIRMED. A timeout is UNCONFIRMED, never a retry."""
        if self.adapter is None:
            raise HandoffError("no merchant adapter to read the result")
        token = self._begin(State.CONFIRMING_RESULT, "result", "confirming")
        started = self._clock()
        try:
            while True:
                if self._cancelled:
                    return self._end_cancel(token, "cancelled_paid_maybe")
                try:
                    res = clean_result(self.adapter.read_result(self.page.snapshot()))
                except Exception:  # noqa: BLE001
                    res = None
                if res and res["status"] == "placed":
                    r = HandoffResult(State.DONE, True, "placed", COPY["placed"], res.get("order_id", ""),
                                      res.get("eta", ""), res.get("total"))
                    self._audit_do("order_placed", merchant=self.merchant, task=self.task, order_id=r.order_id,
                                   outcome="ok", **({"total": r.total} if r.total is not None else {}),
                                   **({"cart_hash": self._cart_hash} if self._cart_hash else {}))
                    return self._finish(token, r)
                if res and res["status"] == "failed":
                    self._audit_do("order_placed", merchant=self.merchant, task=self.task, outcome="failed")
                    return self._finish(token, HandoffResult(State.DONE, False, "failed", COPY["failed"]))
                if self._clock() - started >= self.result_limit_s:
                    self._audit_do("order_placed", merchant=self.merchant, task=self.task, outcome="unconfirmed")
                    return self._finish(token, HandoffResult(State.UNCONFIRMED, False, "no_result", COPY["unconfirmed"]))
                self._sleep(self.result_poll_s)
        finally:
            self.capture.resume(token)   # idempotent; covers an exception escaping the loop
