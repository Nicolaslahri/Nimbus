"""Nimbus learning system: every module in this package registers itself with the Learner (see core.py).

A module that fails to import is skipped and logged in LOAD_ERRORS, so one broken module never takes Nimbus down.
Modules are listed in MODULES (name -> module object); core.open() calls each module's register(L)."""
import importlib
import pkgutil
import sys

from .core import (Draft, Episode, Handled, Host, Item, Kind, Learner, Match, Op, Origin, Plan,  # noqa: F401
                   PromptNote, Risk, Signal, Status, Store, TurnCtx, Trust, Verdict, get, make_test_learner,
                   make_turn_ctx, new_id, normalize, open, risk_max, trust_for)

LOAD_ERRORS: dict[str, str] = {}
MODULES: dict[str, object] = {}
for _m in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
    if _m.name in ("core", "testing") or _m.name.startswith("_"):
        continue
    try:
        MODULES[_m.name] = importlib.import_module(f"{__name__}.{_m.name}")
    except Exception as _e:  # noqa: BLE001
        LOAD_ERRORS[_m.name] = f"{type(_e).__name__}: {_e}"
        print(f"learning module {_m.name} failed to load: {LOAD_ERRORS[_m.name]}", file=sys.stderr)
