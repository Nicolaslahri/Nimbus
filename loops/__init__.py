"""Nimbus continuous loops. Importing this package has no side effects beyond importing the parts; a part that fails
to import is listed in LOAD_ERRORS instead of breaking the daemon.

    from loops import install
    reg = install(emit=send_json, bridge=bridge, ...)   # a LoopRegistry with every driver and guard in place
"""
from __future__ import annotations

import importlib

from .runtime import (INPUT_LOCK, SPEED_LADDER, Driver, Loop, LoopError, LoopRegistry,  # noqa: F401
                      ladder_step, register_driver, speed_value)

LOAD_ERRORS: dict[str, str] = {}
PARTS = ("controller", "phrases", "action", "safety", "webdrv", "nativescroll", "hold")
_mods: dict = {}
for _p in PARTS:
    try:
        _mods[_p] = importlib.import_module(f"{__name__}.{_p}")
    except Exception as _e:  # noqa: BLE001
        LOAD_ERRORS[_p] = f"{type(_e).__name__}: {_e}"


def part(name: str):
    return _mods.get(name)


def install(emit=None, bridge=None, **ctx) -> LoopRegistry:
    """Build the registry and give every part a chance to register its drivers and guards.
    ctx: pointer, game_mode, active_window, window_alive (safety); sink_factory (native scroll);
    volume_get/volume_set (hold); clock (tests)."""
    import time
    clock = ctx.get("clock", time.monotonic)
    reg = LoopRegistry(emit=emit, clock=clock, drivers=dict(_drivers_snapshot()))
    nat = _mods.get("nativescroll")
    if nat:
        nat.install(reg, ctx.get("sink_factory"))
    native_factory = (lambda: nat.NativeScrollDriver(ctx.get("sink_factory"))) if nat else None
    if bridge is not None and "webdrv" in _mods:
        _mods["webdrv"].install(reg, bridge, native_factory)
    elif native_factory:
        reg.drivers["scroll"] = native_factory
    if "hold" in _mods:
        _mods["hold"].install(reg, ctx.get("volume_get"), ctx.get("volume_set"))
    if "safety" in _mods:
        reg.safety = _mods["safety"].install(reg, pointer=ctx.get("pointer"), game_mode=ctx.get("game_mode"),
                                             active_window=ctx.get("active_window"), window_alive=ctx.get("window_alive"), clock=clock)
    return reg


def _drivers_snapshot() -> dict:
    from .runtime import _DRIVERS
    return _DRIVERS
