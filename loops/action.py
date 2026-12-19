"""The model/fast-path action {"do":"loop",...}: start a loop or control one. Returns the text the task sees."""
from __future__ import annotations

from . import controller
from .runtime import LoopError


def run(act: dict, owner) -> str:
    """owner: the Daemon (has .loops) or a LoopRegistry."""
    reg = getattr(owner, "loops", owner)
    if reg is None:
        return "loops are not available"
    op = act.get("op")
    if op:
        r = controller.handle_cmd(act, reg)
        return r["say"]
    spec = {"kind": act.get("kind"), "name": act.get("name"), "params": act.get("params") or {},
            "limits": act.get("limits") or {}}
    for k in ("tab", "window"):
        if act.get(k) is not None:
            spec[k] = act[k]
    try:
        loop = reg.start(spec)
    except LoopError as e:
        return f"could not start: {e}"
    return f"started {loop.name} ({loop.label}); say stop to end it"
