# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""The order flow: a state machine that takes a frozen intent to a placed order, stopping at the pay step.

    intent -> merchant check -> navigate -> login -> search + add -> address -> slot -> checkout
           -> read cart -> diff -> policy -> confirmation card -> (user yes) -> re-read -> pay -> handoff -> result

Each box is a call on the injected `driver` (extension-side, deterministic DOM code) or `ui`. The model supplies the
intent text and, when the matcher is unsure, nothing more: picks are made by `cart.pick_best` or by the user.
`press_pay` is reachable only through a `PayPermit` that `PayGate.redeem` hands out after a local yes and a fresh
cart read. There is no model-facing pay tool (see MODEL_TOOLS)."""
from __future__ import annotations

import dataclasses
import enum
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from .cart import (AddressExpectation, Candidate, CartParseError, CartSnapshot, ExtraLine, Finding, PickDecision, PickedProduct,
                   Verification, extras_only, find_extras, parse_candidates, parse_snapshot, pick_best, verify_cart)
from .confirm import (ApprovalRefused, AuditFailure, CardRefused, ConfirmationCard, PayGate, PayPermit, build_card)
from .history import HistItem, HistoryError, LimitExceeded, OrderHistory
from .intent import FrozenIntent, IntentError, ItemSpec, OrderIntent, clean_text, format_money, freeze
from .policy import OVER_DAY_LIMIT, Policy

# What the model may call. Nothing here pays, confirms, or fills a secret.
MODEL_TOOLS = ("shop.order", "shop.status", "shop.cancel")

MAX_ROUNDS = 3             # confirmation cards per order (a changed cart gets a fresh card, not a free pass)
RESULT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#/-]{3,39}$")


class FlowState(str, enum.Enum):
    INTENT = "intent"
    MERCHANT = "merchant_check"
    NAVIGATE = "navigate"
    LOGIN = "login"
    SEARCH = "search"
    CART = "add_to_cart"
    ADDRESS = "address"
    SLOT = "slot"
    CHECKOUT = "checkout"
    VERIFY = "verify"
    CONFIRM = "confirm"
    REREAD = "reread"
    PAY = "pay"
    HANDOFF = "handoff"
    RESULT = "result"
    RECORD = "record"
    DONE = "done"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    FAILED = "failed"


S = FlowState
_END = (S.DONE, S.BLOCKED, S.CANCELLED, S.FAILED)
TRANSITIONS: dict[FlowState, frozenset] = {
    S.INTENT: frozenset({S.MERCHANT}),
    S.MERCHANT: frozenset({S.NAVIGATE}),
    S.NAVIGATE: frozenset({S.LOGIN}),
    S.LOGIN: frozenset({S.SEARCH}),
    S.SEARCH: frozenset({S.CART}),
    S.CART: frozenset({S.SEARCH, S.ADDRESS}),
    S.ADDRESS: frozenset({S.SLOT}),
    S.SLOT: frozenset({S.CHECKOUT}),
    S.CHECKOUT: frozenset({S.VERIFY}),
    S.VERIFY: frozenset({S.CONFIRM}),
    S.CONFIRM: frozenset({S.REREAD}),
    S.REREAD: frozenset({S.VERIFY, S.PAY}),            # a changed cart goes back to a new card, never to PAY
    S.PAY: frozenset({S.HANDOFF, S.RESULT}),
    S.HANDOFF: frozenset({S.RESULT}),
    S.RESULT: frozenset({S.RECORD, S.HANDOFF}),          # a "waiting for payment" read goes back to the user, then reads again
    S.RECORD: frozenset({S.DONE}),
}
for _s in FlowState:
    if _s not in _END:
        TRANSITIONS[_s] = frozenset(TRANSITIONS.get(_s, ())) | frozenset({S.BLOCKED, S.CANCELLED, S.FAILED})


class DriverError(Exception):
    def __init__(self, reason: str = "driver_error") -> None:
        super().__init__(reason)
        self.reason = clean_text(reason, 60)


class NotClicked(DriverError):
    """The pay control was definitely not pressed."""


@dataclass(frozen=True)
class NavTicket:
    """Tells the extension this navigation is the user's own task, so a wallet fill is allowed on the target."""
    task_id: str
    origins: tuple[str, ...]
    issued_at: float


@dataclass(frozen=True)
class UserAnswer:
    yes: bool
    source: str = "local_ui"
    acknowledged: tuple[str, ...] = ()


@dataclass(frozen=True)
class Refine:
    """The user answered a variant question with something else ("no, get Mother Dairy toned milk"): search this instead,
    on the same site, and ask again if there is still a real choice."""
    query: str


MAX_REFINES = 3

# Answers to "your cart also has ...": the user's own choice, read by the UI from a click or a spoken number.
EXTRAS_REMOVE, EXTRAS_KEEP, EXTRAS_STOP = "remove", "keep", "stop"
MAX_EXTRA_ASKS = 2         # per order: a cart that grows again after the answer is asked about once more, then stops


@dataclass(frozen=True)
class FlowResult:
    status: str                  # placed | unconfirmed | blocked | cancelled | failed
    reason: str = ""
    state: str = ""
    order_id: str = ""
    eta: str = ""
    total_paise: Optional[int] = None
    findings: tuple[Finding, ...] = ()
    record_id: str = ""
    card_id: str = ""


class Driver(Protocol):
    """Implemented by merchant adapters over the extension. Every method is deterministic page code; none returns raw
    page text beyond bounded titles and prices, and none accepts a secret (logins go by handle)."""
    def open(self, origin: str, ticket: NavTicket) -> None: ...
    def current_origin(self) -> str: ...
    def tab_ref(self) -> "tuple[Optional[int], Optional[int]]": ...
    def logged_in(self) -> bool: ...
    def login_mode(self) -> str: ...                       # "password" | "phone_otp"
    def login(self, handle: str) -> None: ...
    def search(self, query: str) -> Sequence[Mapping]: ...
    def add_to_cart(self, product_id: str, quantity: int) -> None: ...
    def set_address(self, handle: str) -> None: ...
    def choose_slot(self, preference: Optional[str]) -> Optional[str]: ...
    def go_to_checkout(self) -> None: ...
    def read_cart(self) -> Mapping: ...
    def press_pay(self, permit: PayPermit) -> None: ...
    def payment_handoff_kind(self) -> Optional[str]: ...   # waiting_user_otp | _upi | _3ds | _cvv | None
    def read_result(self) -> Mapping: ...


class ShopUi(Protocol):
    def show_intent(self, intent: OrderIntent) -> None: ...
    def show_pick(self, item: ItemSpec, chosen: Candidate) -> None: ...
    def ask_pick(self, item: ItemSpec, ranked: Sequence[Any]) -> "Optional[Candidate | Refine]": ...
    def confirm(self, card: ConfirmationCard) -> UserAnswer: ...
    def cart_changed(self, findings: Sequence[Finding], reasons: Sequence[str]) -> None: ...
    # Optional: def ask_extras(self, extras: Sequence[ExtraLine]) -> Optional[str]  -> "remove" | "keep" | "stop" | None.
    # A UI without it keeps today's behaviour: extras stop the order.
    def handoff(self, kind: str, merchant: str) -> bool: ...
    def show_result(self, result: "FlowResult") -> None: ...


class _Stop(Exception):
    def __init__(self, result: FlowResult) -> None:
        super().__init__(result.reason)
        self.result = result


def parse_result(raw: Any) -> tuple[str, str, str]:
    """Order result read from the page -> (status, order_id, eta). Status is "placed", "failed" or "unknown"."""
    if not isinstance(raw, Mapping):
        return "unknown", "", ""
    status = str(raw.get("status", "unknown")).lower()
    status = status if status in ("placed", "failed") else "unknown"
    oid = clean_text(raw.get("order_id"), 40)
    return status, (oid if RESULT_ID.match(oid) else ""), clean_text(raw.get("eta"), 60)


PENDING_ROUNDS = 3


class OrderFlow:
    def _read_result(self) -> "tuple[str, str, str, bool]":
        """-> (status, order id, eta, still pending). Never raises: an unreadable page is "unknown", not "failed"."""
        try:
            raw = self.driver.read_result()
        except Exception:  # noqa: BLE001
            return "unknown", "", "", False
        pending = isinstance(raw, Mapping) and str(raw.get("status", "")).lower() == "pending"
        return (*parse_result(raw), pending)

    def __init__(self, frozen: FrozenIntent, *, driver: Driver, ui: ShopUi, policy: Policy, history: OrderHistory,
                 gate: PayGate, audit: Any, address_for: Callable[[str], Optional[AddressExpectation]],
                 payment_hint: Callable[[Optional[str]], str] = lambda h: "",
                 emit: Callable[[str, dict], None] = lambda ev, data: None,
                 wall: Callable[[], float] = time.time) -> None:
        self.frozen, self.driver, self.ui, self.policy, self.history = frozen, driver, ui, policy, history
        self.gate, self.audit, self.address_for, self.payment_hint = gate, audit, address_for, payment_hint
        self.emit, self.wall = emit, wall
        self.state = S.INTENT
        self.trail: list[FlowState] = [S.INTENT]
        self.picks: dict[int, PickedProduct] = {}
        self._cancel = threading.Event()
        self._past_pay = False
        self._extra_asks = 0
        self.approved_extras: list[str] = []       # extras the user chose to keep: "name xN (Rs P)"

    # ---- control surface used by the daemon (never by the model for pay)
    def cancel(self) -> bool:
        """User cancel. Ignored once Pay was pressed: the money may already be moving."""
        if self._past_pay:
            return False
        self._cancel.set()
        return True

    # ---- plumbing
    def _goto(self, new: FlowState, message: str = "") -> None:
        if new not in TRANSITIONS.get(self.state, ()):
            raise _Stop(self._result("failed", "bad_transition:%s>%s" % (self.state.value, new.value), state=new))
        self.state = new
        self.trail.append(new)
        i = self.frozen.intent
        self.emit("shop_state", {"task": i.task_id, "state": new.value, "step": new.value, "merchant": i.merchant_name,
                                 "origin": i.merchant_origin, "items": len(i.items), "message": clean_text(message, 200),
                                 "at": self.wall()})

    def _result(self, status: str, reason: str = "", *, state: Optional[FlowState] = None, **kw: Any) -> FlowResult:
        return FlowResult(status=status, reason=reason, state=(state or self.state).value, **kw)

    def _stop(self, status: str, reason: str, **kw: Any) -> "_Stop":
        end = {"blocked": S.BLOCKED, "cancelled": S.CANCELLED, "failed": S.FAILED}.get(status)
        if end is not None and self.state not in _END:
            self.state = end
            self.trail.append(end)
        return _Stop(FlowResult(status=status, reason=reason, state=self.state.value, **kw))

    def _checkpoint(self) -> None:
        if self._cancel.is_set() and not self._past_pay:
            raise self._stop("cancelled", "user_cancelled")

    def _log(self, action: str, **f: Any) -> None:
        i = self.frozen.intent
        try:
            self.audit.append(action, task=i.task_id, merchant=i.merchant_origin.split("://", 1)[-1],
                              origin=i.merchant_origin, **f)
        except Exception as e:  # noqa: BLE001
            raise AuditFailure("audit log unavailable") from e

    def _require_origin(self) -> None:
        cur = self.driver.current_origin()
        if cur != self.frozen.intent.merchant_origin:
            raise self._stop("blocked", "origin_mismatch")

    def _snapshot(self) -> CartSnapshot:
        self._require_origin()
        tab, frame = self.driver.tab_ref()
        try:
            return parse_snapshot(self.driver.read_cart(), origin=self.driver.current_origin(), tab=tab, frame=frame, now=self.wall())
        except CartParseError:
            raise self._stop("blocked", "cart_unreadable") from None

    # ---- run
    def run(self) -> FlowResult:
        try:
            res = self._run()
        except _Stop as s:
            res = s.result
        except DriverError as e:
            res = self._unexpected("driver:" + e.reason)
        except IntentError:
            res = self._unexpected("intent_changed")
        except AuditFailure:
            res = self._unexpected("audit_unavailable")
        except Exception:  # noqa: BLE001 - never leak page or secret text through an exception message
            res = self._unexpected("internal_error")
        try:
            self.ui.show_result(res)
        except Exception:  # noqa: BLE001
            pass
        return res

    def _unexpected(self, reason: str) -> FlowResult:
        if self._past_pay:
            return self._result("unconfirmed", reason)       # Pay was pressed: never report "failed" for money in flight
        if self.state not in _END:
            self.state = S.FAILED
            self.trail.append(S.FAILED)
        return self._result("failed", reason)

    def _run(self) -> FlowResult:
        intent = self.frozen.assert_intact()
        drv, ui = self.driver, self.ui
        ui.show_intent(intent)
        self._log("order_started", mode=intent.source)

        self._goto(S.MERCHANT)
        self._checkpoint()

        ctx = getattr(drv, "set_context", None)
        if callable(ctx):                                      # hints for a model-driven driver; nothing here is a secret
            ctx(payment_pref=intent.payment_pref or "")
        self._goto(S.NAVIGATE)
        drv.open(intent.merchant_origin, NavTicket(intent.task_id, (intent.merchant_origin,), self.wall()))
        self._require_origin()

        self._goto(S.LOGIN)
        if not drv.logged_in():
            mode = drv.login_mode()
            if mode == "phone_otp":
                if not ui.handoff("waiting_user_otp", intent.merchant_name):
                    raise self._stop("cancelled", "login_cancelled")
            elif mode == "password" and intent.login_handle:
                drv.login(intent.login_handle)
            else:
                raise self._stop("failed", "login_required")
            self._require_origin()
            if not drv.logged_in():
                raise self._stop("failed", "login_failed")
        self._checkpoint()

        # search, pick (always shown), add
        running = 0
        for idx, item in enumerate(intent.items):
            want = item
            for attempt in range(MAX_REFINES + 1):
                if attempt == 0:
                    self._goto(S.SEARCH, want.query)
                cands = parse_candidates(drv.search(want.query))
                dec: PickDecision = pick_best(want, cands)
                if dec.kind == "none":
                    raise self._stop("failed", f"not_found:{idx}")
                if dec.kind != "ask":
                    chosen = dec.chosen
                    break
                chosen = ui.ask_pick(want, dec.ranked)
                self._checkpoint()
                if isinstance(chosen, Refine):                       # something else entirely: a new search on this site
                    if attempt >= MAX_REFINES:
                        raise self._stop("cancelled", "no_pick")
                    want = ItemSpec(query=chosen.query, quantity=item.quantity, max_unit_price_paise=item.max_unit_price_paise)
                    continue
                if chosen is None:
                    raise self._stop("cancelled", "no_pick")
                if chosen not in [c for c, _ in dec.ranked]:
                    raise self._stop("failed", "pick_not_offered")
                break
            assert chosen is not None
            ui.show_pick(item, chosen)
            running += chosen.unit_price_paise * item.quantity
            if running > intent.max_total_paise:
                raise self._stop("blocked", "items_over_cap")
            self._goto(S.CART)
            drv.add_to_cart(chosen.product_id, item.quantity)
            self.picks[idx] = PickedProduct(idx, chosen.product_id, chosen.title, chosen.unit_price_paise, item.quantity, chosen.image)
            self._require_origin()
            self._checkpoint()

        self._goto(S.ADDRESS)
        drv.set_address(intent.address_handle)
        self._require_origin()
        self._goto(S.SLOT)
        drv.choose_slot(intent.slot_pref)
        self._goto(S.CHECKOUT)
        drv.go_to_checkout()                                   # nothing is applied: the driver has no coupon, tip or add-on call
        self._require_origin()
        return self._confirm_and_pay(intent)

    def _confirm_and_pay(self, intent: OrderIntent) -> FlowResult:
        baseline: Optional[dict] = None
        last_findings: tuple[Finding, ...] = ()
        for rnd in range(1, MAX_ROUNDS + 1):
            self._checkpoint()
            self._goto(S.VERIFY, f"round {rnd}")
            snap = self._snapshot()
            addr = self.address_for(intent.address_handle)
            ver = verify_cart(self.frozen, snap, picks=self.picks, address=addr, fee_baseline=baseline)
            decision = self.policy.evaluate(intent, snap, ver.findings, self.history, now=self.wall())
            while (extras_only(ver.findings) and self._extra_asks < MAX_EXTRA_ASKS
                   and callable(getattr(self.ui, "ask_extras", None))):
                new_intent = self._resolve_extras(intent, snap, ver)
                if new_intent is None:                           # stop (or no answer): the order stops as it always did
                    break
                intent = new_intent
                snap = self._snapshot()                          # whatever the answer did, the cart is read and checked again
                addr = self.address_for(intent.address_handle)
                ver = verify_cart(self.frozen, snap, picks=self.picks, address=addr, fee_baseline=baseline)
                decision = self.policy.evaluate(intent, snap, ver.findings, self.history, now=self.wall())
            last_findings = ver.findings
            if not ver.ok or not decision.allowed:
                self.ui.cart_changed(ver.findings, decision.blocks)
                raise self._stop("blocked", "cart_changed" if ver.blocking else ",".join(decision.blocks)[:80] or "policy",
                                 findings=ver.findings)
            try:
                card = build_card(ver, self.frozen, decision, address_hint=addr.hint if addr else "",
                                  payment_hint=self.payment_hint(intent.payment_pref), wall=self.wall)
            except CardRefused as e:
                raise self._stop("blocked", e.reason) from None
            baseline = {r.kind: r.amount_paise for r in snap.fees}

            self._goto(S.CONFIRM)
            self.gate.present(card, self.frozen, tab=snap.tab, frame=snap.frame, picks=self.picks, address=addr, fee_baseline=None)
            ev = card.to_event()
            img = next((p.image for _, p in sorted(self.picks.items()) if p.image), "")
            if img:
                ev["image"] = img                                   # the product's own photo for the orb's cover; not part of the card hash
            self.emit("confirm_card", ev)
            answer = self.ui.confirm(card)
            if not answer.yes:
                raise self._stop("cancelled", "user_declined", card_id=card.card_id)
            self._checkpoint()                                  # a cancel while the card was open beats a late yes
            try:
                token = self.gate.approve(card.card_id, source=answer.source, acknowledged=answer.acknowledged)
            except ApprovalRefused as e:
                if e.reason in ("card_expired",) and rnd < MAX_ROUNDS:
                    self._goto(S.REREAD)
                    continue
                raise self._stop("blocked", "approval_refused:" + e.reason[:40], card_id=card.card_id) from None

            self._goto(S.REREAD)
            rec = self._reserve(intent, card, snap)            # day budget checked and held before the token is spent
            try:
                if self._cancel.is_set():
                    raise self._stop("cancelled", "user_cancelled", card_id=card.card_id)
                reread = self._snapshot()
                res = self.gate.redeem(token, reread=reread, origin=self.driver.current_origin(), tab=reread.tab, frame=reread.frame)
            except BaseException:
                self.history.update(rec.record_id, status="cancelled")   # nothing was paid: give the budget back
                raise
            if not res.ok:
                self.history.update(rec.record_id, status="cancelled")
                findings = res.findings or last_findings
                self.ui.cart_changed(findings, (res.reason,))
                if res.retryable and rnd < MAX_ROUNDS:
                    continue
                raise self._stop("blocked", res.reason, findings=findings, card_id=card.card_id)
            if self._cancel.is_set():                          # cancelled during the re-read: nothing is pressed
                self.history.update(rec.record_id, status="cancelled")
                raise self._stop("cancelled", "user_cancelled", card_id=card.card_id)
            return self._pay(intent, card, rec, res.permit)  # type: ignore[arg-type]
        raise self._stop("blocked", "too_many_cards", findings=last_findings)

    def _resolve_extras(self, intent: OrderIntent, snap: CartSnapshot, ver: Verification) -> Optional[OrderIntent]:
        """The cart holds things the user did not ask for and nothing else is wrong: ask once (remove / keep / stop).
        -> the intent to carry on with, or None for stop. Removal and keeping both end in a fresh read and a full verify."""
        extras = find_extras(intent, snap, self.picks)
        if not extras:
            return None
        self._extra_asks += 1
        try:
            choice = self.ui.ask_extras(extras)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            choice = None
        self._checkpoint()
        if choice == EXTRAS_KEEP:
            return self._keep_extras(intent, extras, ver)
        if choice == EXTRAS_REMOVE:
            self._remove_extras(extras, ver)
            return self.frozen.intent
        return None

    def _remove_extras(self, extras: Sequence[ExtraLine], ver: Verification) -> None:
        remover = getattr(self.driver, "remove_from_cart", None)
        try:
            if not callable(remover):
                raise DriverError("no_remove")
            for ex in extras:
                remover(ex.name, ex.quantity, ex.whole_line)      # the driver never touches a pay control
                self._checkpoint()
        except _Stop:
            raise
        except Exception:  # noqa: BLE001
            self.ui.cart_changed(ver.findings, ("extras_not_removed",))
            raise self._stop("blocked", "extras_not_removed", findings=ver.findings) from None

    def _keep_extras(self, intent: OrderIntent, extras: Sequence[ExtraLine], ver: Verification) -> OrderIntent:
        """The user said keep: the intent grows by exactly the lines and quantities seen, so the card, the hashes and the pay
        token all cover the full cart. The cap, address and fee rules are unchanged."""
        items = list(intent.items)
        picks = dict(self.picks)
        try:
            for ex in extras:
                if ex.item_index is not None:
                    i = ex.item_index
                    items[i] = dataclasses.replace(items[i], quantity=ex.cart_quantity)
                    if i in picks:
                        picks[i] = dataclasses.replace(picks[i], quantity=ex.cart_quantity)
                else:
                    items.append(ItemSpec(query=ex.name, quantity=ex.cart_quantity, max_unit_price_paise=ex.unit_price_paise))
                    i = len(items) - 1
                    picks[i] = PickedProduct(i, ex.product_id, ex.name, ex.unit_price_paise, ex.cart_quantity)
            new = dataclasses.replace(intent, items=tuple(items))
            frozen = freeze(new, approved=True)                       # the user just said yes to exactly these lines
        except IntentError:
            self.ui.cart_changed(ver.findings, ("extras_not_acceptable",))
            raise self._stop("blocked", "extras_not_acceptable", findings=ver.findings) from None
        self.frozen, self.picks = frozen, picks
        self.approved_extras.extend(f"{e.name} x{e.quantity} ({format_money(e.price_paise)})" for e in extras)
        return frozen.intent

    def _reserve(self, intent: OrderIntent, card: ConfirmationCard, snap: CartSnapshot) -> Any:
        rec = self.history.new_record(
            merchant_origin=intent.merchant_origin, merchant_name=intent.merchant_name,
            items=tuple(HistItem(i.name, i.quantity, i.unit_price_paise) for i in snap.items),
            total_paise=card.total_paise, address_handle=intent.address_handle, payment_label=card.payment_hint,
            cart_hash=card.cart_hash, intent_hash=card.intent_hash, task_id=intent.task_id)
        lim = self.policy.limits
        per_day = lim.hard_per_day_paise if OVER_DAY_LIMIT in card.extra_confirms else lim.per_day_paise
        try:
            return self.history.reserve(rec, per_day_paise=per_day)      # budget check and "pending" record in one step
        except LimitExceeded:
            raise self._stop("blocked", "over_day_limit", card_id=card.card_id) from None
        except HistoryError:
            raise self._stop("failed", "history_unavailable", card_id=card.card_id) from None

    def _pay(self, intent: OrderIntent, card: ConfirmationCard, rec: Any, permit: PayPermit) -> FlowResult:
        self._goto(S.PAY, format_money(card.total_paise))
        if not permit.consume():
            self.history.update(rec.record_id, status="cancelled")
            raise self._stop("failed", "permit_used", card_id=card.card_id)
        self._past_pay = True
        try:
            self.driver.press_pay(permit)
        except NotClicked:
            self._past_pay = False
            self.history.update(rec.record_id, status="failed")
            raise self._stop("failed", "pay_not_pressed", card_id=card.card_id) from None
        except Exception:  # noqa: BLE001 - may or may not have gone through: stay pending, read the result
            pass

        finished = True
        try:
            kind = self.driver.payment_handoff_kind()
        except Exception:  # noqa: BLE001
            kind = None
        if kind:
            self._goto(S.HANDOFF)
            finished = bool(self.ui.handoff(kind, intent.merchant_name))
        self._goto(S.RESULT)
        status, order_id, eta, pending = self._read_result()
        # The shop shows "waiting for payment" while the user approves in their UPI app or bank page: wait for them (their
        # Continue), then read again. A few rounds at most; a user who walks away leaves the order unconfirmed, never retried.
        for _ in range(PENDING_ROUNDS):
            if status != "unknown" or not pending or not finished:
                break
            self._goto(S.HANDOFF)
            finished = bool(self.ui.handoff("waiting_user_upi", intent.merchant_name))
            self._goto(S.RESULT)
            status, order_id, eta, pending = self._read_result()

        self._goto(S.RECORD)
        if status == "placed":
            self.history.update(rec.record_id, status="placed", order_id=order_id, eta_text=eta)
            try:                                              # best effort: the order is already placed
                self._log("order_placed", order_id=order_id or None, cart_hash=card.cart_hash, total=card.total_paise / 100)
            except AuditFailure:
                pass
            self._goto(S.DONE)
            return self._result("placed", order_id=order_id, eta=eta, total_paise=card.total_paise,
                                record_id=rec.record_id, card_id=card.card_id)
        if status == "failed":
            self.history.update(rec.record_id, status="failed")
            self._goto(S.DONE)
            return self._result("failed", "payment_failed", total_paise=card.total_paise, record_id=rec.record_id, card_id=card.card_id)
        self._goto(S.DONE)
        return self._result("unconfirmed", "payment_cancelled_or_unreadable" if not finished else "result_unreadable",
                            total_paise=card.total_paise, record_id=rec.record_id, card_id=card.card_id)


def model_tool_specs() -> list[dict]:
    """The only shop tools the model sees. No tool pays, confirms, fills a wallet item or reads a secret."""
    return [
        {"name": "shop.order", "params": {"request": "str"}, "doc": "Start an order from the user's words. Stops at a confirmation card."},
        {"name": "shop.status", "params": {"task": "str"}, "doc": "State of an order: step, total, result."},
        {"name": "shop.cancel", "params": {"task": "str"}, "doc": "Cancel an order that has not been paid."},
    ]
