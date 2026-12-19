"""Optional site hints. Hints only speed things up; the engine verifies everything identically.

A hint can: add expected origins, nudge which advance control to prefer, name labels to avoid, and say
which states a site usually skips. A hint can never fill a field, click a control that the engine would
refuse, relax a limit, or bypass the origin policy: the machine consults it only to order choices.
"""
from __future__ import annotations

import importlib
import pkgutil
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Protocol, Sequence, runtime_checkable
from urllib.parse import urlsplit

_MAX_LABELS = 24


@dataclass(frozen=True)
class Hints:
    name: str = ""
    origins: tuple[str, ...] = ()  # hosts or origins that belong to this merchant
    prefer_advance: tuple[str, ...] = ()  # label substrings, earlier = stronger
    avoid_labels: tuple[str, ...] = ()  # extra label substrings never to click
    skip_states: tuple[str, ...] = ()  # informational: states the site usually skips
    start_url: str = ""
    psp: tuple[str, ...] = ()  # extra payment-provider hosts the site is known to use (must still pass frame checks)
    notes: str = ""

    def advance_rank(self, label: str) -> int:
        """Lower is better; len(prefer_advance) means not preferred."""
        lab = (label or "").lower()
        for i, p in enumerate(self.prefer_advance):
            if p and p.lower() in lab:
                return i
        return len(self.prefer_advance)

    def avoids(self, label: str) -> bool:
        lab = (label or "").lower()
        return any(a and a.lower() in lab for a in self.avoid_labels)


@runtime_checkable
class HintProvider(Protocol):
    def hints_for(self, origin: str, intent: Any = None) -> Optional[Hints]: ...


def _host(origin: str) -> str:
    o = origin if "://" in origin else "https://" + origin
    return (urlsplit(o).hostname or "").lower()


def _clean_tuple(v: Any) -> tuple[str, ...]:
    if v is None:
        return ()
    if isinstance(v, str):
        v = (v,)
    try:
        return tuple(str(x)[:80] for x in list(v)[:_MAX_LABELS] if isinstance(x, (str, int)))
    except TypeError:
        return ()


def coerce_hints(obj: Any, name: str = "") -> Optional[Hints]:
    """Best-effort conversion of whatever a merchant module exposes into Hints."""
    if obj is None:
        return None
    if isinstance(obj, Hints):
        return obj
    get = obj.get if isinstance(obj, dict) else (lambda k, d=None: getattr(obj, k, d))
    origins = _clean_tuple(get("origins") or get("ORIGINS") or get("hosts") or get("domains") or get("origin") or get("host"))
    return Hints(
        name=str(get("name", name) or name),
        origins=origins,
        prefer_advance=_clean_tuple(get("prefer_advance") or get("advance_labels")),
        avoid_labels=_clean_tuple(get("avoid_labels") or get("avoid")),
        skip_states=_clean_tuple(get("skip_states")),
        start_url=str(get("start_url", "") or "")[:300],
        psp=_clean_tuple(get("psp")),
        notes=str(get("notes", "") or "")[:200],
    )


class MerchantHintLoader:
    """Consults `shop.merchants` (or any package) if present. Failure to import is normal and silent."""

    def __init__(self, package: str = "shop.merchants", extra: Iterable[Any] = ()):
        self.package = package
        self._cache: dict[str, Optional[Hints]] = {}
        self._providers: list[Any] = list(extra)
        self._modules: Optional[list[Any]] = None

    def _load_modules(self) -> list[Any]:
        if self._modules is not None:
            return self._modules
        mods: list[Any] = []
        try:
            pkg = importlib.import_module(self.package)
            paths = getattr(pkg, "__path__", None)
            if paths:
                for info in pkgutil.iter_modules(paths):
                    if info.name.startswith("_"):
                        continue
                    try:
                        mods.append(importlib.import_module(f"{self.package}.{info.name}"))
                    except Exception:
                        continue
            else:
                mods.append(pkg)
        except Exception:
            pass
        self._modules = mods
        return mods

    def _module_hints(self, mod: Any) -> Optional[Hints]:
        for attr in ("HINTS", "hints", "CHECKOUT_HINTS", "MERCHANT"):
            v = getattr(mod, attr, None)
            if callable(v):
                try:
                    v = v()
                except Exception:
                    v = None
            h = coerce_hints(v, getattr(mod, "__name__", "").rsplit(".", 1)[-1])
            if h and h.origins:
                return h
        origins = getattr(mod, "ORIGINS", None) or getattr(mod, "HOSTS", None) or getattr(mod, "DOMAINS", None)
        if origins:
            return coerce_hints({"origins": origins, "name": getattr(mod, "__name__", "").rsplit(".", 1)[-1]})
        return None

    def hints_for(self, origin: str, intent: Any = None) -> Optional[Hints]:
        host = _host(origin)
        if not host:
            return None
        if host in self._cache:
            return self._cache[host]
        found: Optional[Hints] = None
        for p in self._providers:
            try:
                found = p.hints_for(origin, intent) if hasattr(p, "hints_for") else coerce_hints(p(origin, intent))
            except Exception:
                found = None
            if found:
                break
        if not found:
            for mod in self._load_modules():
                h = self._module_hints(mod)
                if h and any(host == _host(o) or host.endswith("." + _host(o)) for o in h.origins if _host(o)):
                    found = h
                    break
        self._cache[host] = found
        return found


def verify_hint_label(hints: Optional[Hints], label: str) -> bool:
    """A hint may reorder choices; it never makes a refused label acceptable. Returns True if hint allows."""
    return not (hints and hints.avoids(label))
