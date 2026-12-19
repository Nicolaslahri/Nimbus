"""Backend registry. Each module in this package defines one class with a module-level
`BACKEND = ClassName()`. discover() imports every sibling module and returns the BACKEND objects
usable on this OS, so adding a source is dropping in one file (no registry edit, no shared file)."""
from __future__ import annotations

import importlib
import pkgutil
import sys


def discover(os_name: str) -> list:
    out = []
    for m in pkgutil.iter_modules(__path__):
        try:
            mod = importlib.import_module(f"{__name__}.{m.name}")
        except Exception as e:  # a broken backend must not take the others down
            print(f"installer backend {m.name} failed to load: {e}", file=sys.stderr)
            continue
        b = getattr(mod, "BACKEND", None)
        if b is not None and os_name in b.os:
            out.append(b)
    return out
