"""Nimbus listening v2 package.

Importing the package loads core and then every known module inside a
try/except: a broken or missing module never stops the others (or listen.py)
from loading. Failures are recorded in LOAD_ERRORS, modules not written yet in
MISSING. No threads, I/O or model loads happen at import.
"""
from __future__ import annotations

import importlib

from . import core
from .core import *  # noqa: F401,F403
from .core import __all__ as _core_all

MODULES = (
    "config", "capture_linux", "capture_win", "capture", "aec", "selfvoice", "vad",
    "endpoint", "speaker", "wakeword", "context", "asr_worker", "asr_pool", "textnorm",
    "hallucination", "lexical", "barge", "intentgate", "addressee", "followup",
    "protocol", "ptt", "eventlog", "adapt", "peek", "pipeline", "supervisor", "harness", "corpus",
)

LOAD_ERRORS: dict[str, str] = {}
MISSING: list[str] = []
LOADED: list[str] = []


def _load_all() -> None:
    for m in MODULES:
        full = f"{__name__}.{m}"
        try:
            importlib.import_module(full)
            LOADED.append(m)
        except ModuleNotFoundError as e:
            if e.name == full:
                MISSING.append(m)
            else:
                LOAD_ERRORS[m] = f"{type(e).__name__}: {e}"
        except BaseException as e:           # a module must never take the package down
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            LOAD_ERRORS[m] = f"{type(e).__name__}: {e}"


_load_all()

__all__ = list(_core_all) + ["core", "MODULES", "LOAD_ERRORS", "MISSING", "LOADED"]
