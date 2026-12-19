"""Premiere editing skills: every module here registers instant commands and AI tools (see editing/core.py).

A skill that fails to import is skipped and logged, so one broken skill never takes Nimbus down."""
import importlib
import pkgutil
import sys
import threading

from . import core
from .core import (COMMANDS, GUIDE, HISTORY, TOOLS, Context, NeedsApproval, SkillError, command,  # noqa: F401
                   find_tools, match, normalize, run_command, run_tool, tool)

LOAD_ERRORS: dict[str, str] = {}
for _m in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
    if _m.name in ("core", "testing") or _m.name.startswith("_"):
        continue
    try:
        importlib.import_module(f"{__name__}.{_m.name}")
    except Exception as _e:  # noqa: BLE001
        LOAD_ERRORS[_m.name] = f"{type(_e).__name__}: {_e}"
        print(f"editing skill {_m.name} failed to load: {LOAD_ERRORS[_m.name]}", file=sys.stderr)

threading.Thread(target=core.precompile, name="editing-precompile", daemon=True).start()
