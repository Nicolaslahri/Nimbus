"""Shared helpers for the corpus, hostile and canary tests."""
from __future__ import annotations

import os
from typing import Any, Optional

from checkout import drivers as D
from checkout import engine as E
from checkout import types as T
from checkout.wallet_bridge import Confirmation, StubWallet

from .harness import make_ctx, redeemer

FIX = os.path.join(os.path.dirname(__file__), "..", "..", "fixtures", "checkout_corpus")


def fixture(name: str) -> str:
    with open(os.path.join(FIX, name), encoding="utf-8") as fh:
        return fh.read()


def intent_for(origin: str, *, max_total: float = 5000.0, name: str = "Amul Butter 500 g", origins: Optional[tuple] = None) -> T.OrderIntent:
    return T.OrderIntent(kind="order", items=(T.IntentItem(name=name, qty=1.0),), max_total=max_total,
                         origins=origins if origins is not None else (origin,))


class RecordingFallback:
    """A ModelFallback that records every payload it is handed and always answers 'unknown'."""

    def __init__(self) -> None:
        self.payloads: list[Any] = []

    def classify(self, *args: Any, **kw: Any) -> Any:
        self.payloads.append((args, kw))
        return None

    __call__ = classify
    describe = classify
    ask = classify


def start(page_html: str, origin: str, *, wallet: Optional[StubWallet] = None, intent: Optional[T.OrderIntent] = None,
          metrics: Any = None, fallback: Any = None, max_steps: int = 14, task_origins: Optional[tuple] = None):
    w = wallet or StubWallet(task_origins=task_origins if task_origins is not None else (origin,))
    drv = D.FixtureDriver(D.Page(page_html, origin, "/x"), redeem=redeemer(w))
    it = intent or intent_for(origin)
    run = E.CheckoutRun(it, drv, w, metrics, fallback, ctx=make_ctx(it), max_steps=max_steps)
    return run, drv, w


def ui_confirm(card: dict) -> Confirmation:
    return Confirmation.from_ui(card["card_id"], card["total"], card["origin"])
