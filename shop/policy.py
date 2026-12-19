# SPDX-License-Identifier: MIT
# Copyright (c) Nimbus contributors. See LICENSE.
"""Spending policy: limits, merchant allow-list, extra confirmations, and the things Nimbus never does.

Limits are user-set (defaults are conservative). Going over a limit, ordering from a merchant for the first time, or
sending an order to a different address than last time is not forbidden but needs an explicit extra confirmation on
the card. A BLOCK finding from the cart diff is never overridable."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .cart import CartSnapshot, Finding, Severity
from .history import COUNTED, HistoryError, OrderHistory
from .intent import OrderIntent, format_money

DEFAULT_PER_ORDER_PAISE = 1000 * 100
DEFAULT_PER_DAY_PAISE = 3000 * 100

# Extra confirmations, by code. The card lists them and the user must acknowledge each one.
FIRST_TIME_MERCHANT = "first_time_merchant"
OVER_ORDER_LIMIT = "over_order_limit"
OVER_DAY_LIMIT = "over_day_limit"
ADDRESS_CHANGED = "address_changed"
WARNINGS_PRESENT = "warnings_present"
POSSIBLE_DUPLICATE = "possible_duplicate"
DUPLICATE_WINDOW_S = 30 * 60      # an order like one placed or still pending in this window needs a second look

# Actions Nimbus never performs on a shop, whatever the page offers or the model asks.
FORBIDDEN_ACTIONS = frozenset({"apply_coupon", "add_tip", "donate", "subscribe", "add_addon", "enable_autopay",
                               "save_card", "change_payment_default"})

MERCHANT_NOTICE = ("Nimbus will operate this site for you (search, cart, checkout) and stop before paying. "
                   "Some merchants restrict automated use in their terms. Nimbus has not checked them for this site. "
                   "Continue?")


class ForbiddenAction(Exception):
    pass


def assert_action_allowed(action: str) -> None:
    if action in FORBIDDEN_ACTIONS:
        raise ForbiddenAction(f"Nimbus never performs {action}")


def origin_key(value: str) -> str:
    """Allow-list entries may be written as a bare host or an https origin; compare as exact https origins."""
    v = (value or "").strip().lower().rstrip("/")
    if not v:
        return ""
    return v if v.startswith("https://") else "https://" + v


@dataclass(frozen=True)
class Limits:
    per_order_paise: int = DEFAULT_PER_ORDER_PAISE
    per_day_paise: int = DEFAULT_PER_DAY_PAISE
    hard_per_order_paise: Optional[int] = None   # optional ceiling that no confirmation can lift
    hard_per_day_paise: Optional[int] = None

    def __post_init__(self) -> None:
        for v in (self.per_order_paise, self.per_day_paise):
            if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                raise ValueError("limits must be positive integers (paise)")


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool                                  # False: do not show a card
    blocks: tuple[str, ...] = ()
    extra_confirms: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()                  # shown on the card, one per extra confirm
    day_spent_paise: int = 0
    first_time_merchant: bool = False

    @property
    def needs_extra_confirm(self) -> bool:
        return bool(self.extra_confirms)


class Policy:
    def __init__(self, limits: Optional[Limits] = None, allowed_merchants: Iterable[str] = ()) -> None:
        self.limits = limits or Limits()
        self._allowed = {origin_key(m) for m in allowed_merchants if origin_key(m)}

    @classmethod
    def from_settings(cls, s: Any) -> "Policy":
        """Build from `wallet.config.Settings` (rupee floats)."""
        return cls(Limits(int(round(s.per_order_limit * 100)), int(round(s.per_day_limit * 100))), s.merchant_allowlist)

    # ---- merchants
    def merchant_allowed(self, origin: str) -> bool:
        return origin_key(origin) in self._allowed

    def allow_merchant(self, origin: str) -> None:
        """Record the user's opt-in (call only after the user accepted the merchant notice)."""
        k = origin_key(origin)
        if k:
            self._allowed.add(k)

    @property
    def allowed_merchants(self) -> tuple[str, ...]:
        return tuple(sorted(self._allowed))

    # ---- evaluation
    def evaluate(self, intent: OrderIntent, snap: CartSnapshot, findings: Iterable[Finding], history: OrderHistory,
                 *, now: Optional[float] = None) -> PolicyDecision:
        blocks: list[str] = []
        extra: list[str] = []
        reasons: list[str] = []
        findings = tuple(findings)
        if not self.merchant_allowed(intent.merchant_origin):
            blocks.append("merchant_not_allowed")
        for f in findings:
            if f.severity == Severity.BLOCK:
                blocks.append(f.kind.value)
        total = snap.total_paise
        if total is None:
            blocks.append("total_unreadable")
        try:
            spent = history.spent_today(now)
            first_time = not history.has_ordered_from(intent.merchant_origin)
            last = history.last_order(intent.merchant_origin)
            now_t = time.time() if now is None else now
            names = sorted(i.name.lower() for i in snap.items)
            duplicate = any(r.merchant_origin == intent.merchant_origin and r.status in COUNTED
                            and 0 <= now_t - r.created_at <= DUPLICATE_WINDOW_S
                            and (r.total_paise == snap.total_paise or sorted(i.name.lower() for i in r.items) == names)
                            for r in history.all())
        except HistoryError:
            blocks.append("history_unreadable")      # fail closed: the day budget cannot be known
            spent, first_time, last, duplicate = 0, False, None, False
        if total is not None:
            hp, hd = self.limits.hard_per_order_paise, self.limits.hard_per_day_paise
            if hp is not None and total > hp:
                blocks.append("over_hard_order_limit")
            if hd is not None and spent + total > hd:
                blocks.append("over_hard_day_limit")
            if total > self.limits.per_order_paise:
                extra.append(OVER_ORDER_LIMIT)
                reasons.append(f"Total {format_money(total)} is over your per-order limit of {format_money(self.limits.per_order_paise)}.")
            if spent + total > self.limits.per_day_paise:
                extra.append(OVER_DAY_LIMIT)
                reasons.append(f"With today's {format_money(spent)} this goes over your daily limit of {format_money(self.limits.per_day_paise)}.")
        if first_time:
            extra.append(FIRST_TIME_MERCHANT)
            reasons.append(f"First order from {intent.merchant_name}.")
        elif last is not None and last.address_handle != intent.address_handle:
            extra.append(ADDRESS_CHANGED)
            reasons.append("The delivery address is different from your last order here.")
        if duplicate:
            extra.append(POSSIBLE_DUPLICATE)
            reasons.append("You placed a very similar order here in the last 30 minutes (or one is still waiting for its result).")
        if any(f.severity == Severity.WARN for f in findings):
            extra.append(WARNINGS_PRESENT)
            reasons.append("The cart has differences from your request (see the list).")
        return PolicyDecision(allowed=not blocks, blocks=tuple(dict.fromkeys(blocks)),
                              extra_confirms=tuple(dict.fromkeys(extra)), reasons=tuple(reasons),
                              day_spent_paise=spent, first_time_merchant=first_time)
