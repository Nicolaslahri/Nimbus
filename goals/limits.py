"""Caps on a goal loop: cycles, minutes, cost, and idle time. Wired to the config keys goal_max_*."""
from __future__ import annotations

import time
from typing import Callable

DEFAULT_CALL_COST = 0.01   # USD per model call when a paid provider's price is unknown (deliberately high)


class CostMeter:
    def __init__(self, paid: bool = False, price: tuple[float, float] | None = None) -> None:
        self.paid, self.price, self.total = paid, price, 0.0   # price: USD per 1M (input, output) tokens

    def add(self, usage: dict | None) -> float:
        """Record one model call's cost; local and engine decisions (paid False) cost nothing."""
        if not self.paid:
            return 0.0
        if usage and self.price:
            c = (usage.get("prompt_tokens", 0) * self.price[0] + usage.get("completion_tokens", 0) * self.price[1]) / 1e6
        else:
            c = DEFAULT_CALL_COST
        self.total += c
        return c


class Limits:
    def __init__(self, max_cycles: int = 500, max_minutes: float = 120, max_cost: float = 0.0,
                 idle_stop_minutes: float = 20, clock: Callable[[], float] = time.time) -> None:
        self.max_cycles, self.max_minutes, self.max_cost, self.idle_stop = max_cycles, max_minutes, max_cost, idle_stop_minutes
        self.clock = clock
        self.t0 = clock()
        self.last_change = self.t0
        self.why = ""

    @classmethod
    def from_config(cls, cfg: dict, paid: bool, clock: Callable[[], float] = time.time) -> "Limits":
        cost = float(cfg.get("goal_max_cost", 1.0 if paid else 0.0))
        return cls(int(cfg.get("goal_max_cycles", 500)), float(cfg.get("goal_max_minutes", 120)),
                   cost if paid else 0.0, float(cfg.get("goal_idle_stop_minutes", 20)), clock)

    def changed(self) -> None:
        self.last_change = self.clock()

    def elapsed(self) -> float:
        return self.clock() - self.t0

    def check(self, cycles: int, cost: float) -> bool:
        """True while the goal may continue; otherwise why is set (spoken as 'stopped: ...')."""
        now = self.clock()
        if cycles >= self.max_cycles:
            self.why = "cycle limit"
        elif (now - self.t0) / 60 >= self.max_minutes:
            self.why = "time limit"
        elif self.max_cost and cost >= self.max_cost:
            self.why = "cost limit"
        elif self.idle_stop and (now - self.last_change) / 60 >= self.idle_stop:
            self.why = "nothing changed for a while"
        else:
            return True
        return False
