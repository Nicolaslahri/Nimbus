"""lazyboot: make the daemon's start-up cheap without changing what it does.

Two things dominate the time from `python3 nimbusd.py` to the "ready" event: compiling ~130 regular expressions
that sit at module level (about a quarter of the import) and importing modules that only the first command or
task needs (urllib.request with http.client and ssl, Pillow, email, imaplib, glob, the Premiere editing skills).

  install()     regular expressions of this project's modules compile on first use instead of at import, and
                the heavy modules in LAZY_MODULES load on first use of one of their attributes
  warm_async()  after "ready" a background thread does what install() postponed (compiles the patterns,
                loads the modules), so the first command does not pay for it either

Nothing here changes behaviour: a lazy pattern or module answers exactly like the real one. `install()` is called
by nimbusd_boot.py (and by nimbusd.py when it is run directly); tests and other importers are left alone.
"""
from __future__ import annotations

import importlib.machinery
import os
import re
import sys
import threading
import time
import types

ROOT = os.path.dirname(os.path.abspath(__file__))

# Modules that are expensive to import and not needed to reach "ready". Each is loaded the first time one of its
# attributes is used (see _LazyModule), or by warm_async() a moment after "ready".
LAZY_MODULES = (
    "urllib.request", "PIL.Image", "PIL.ImageDraw", "glob", "imaplib",
    "email", "email.header", "email.utils",
    "editing", "editing.core",
)

_installed = False
_real_compile = re.compile
_patterns: list["LazyPattern"] = []
_lock = threading.Lock()


# ------------------------------------------------------------------ lazy regular expressions

class LazyPattern:
    """A compiled-on-first-use stand-in for a re.Pattern (the methods and attributes the code base uses)."""

    __slots__ = ("_args", "_p")

    def __init__(self, pattern: str, flags: int) -> None:
        self._args = (pattern, flags)
        self._p = None

    def _get(self):
        p = self._p
        if p is None:
            p = self._p = _real_compile(*self._args)
        return p

    def match(self, *a, **k): return self._get().match(*a, **k)
    def search(self, *a, **k): return self._get().search(*a, **k)
    def fullmatch(self, *a, **k): return self._get().fullmatch(*a, **k)
    def sub(self, *a, **k): return self._get().sub(*a, **k)
    def subn(self, *a, **k): return self._get().subn(*a, **k)
    def split(self, *a, **k): return self._get().split(*a, **k)
    def findall(self, *a, **k): return self._get().findall(*a, **k)
    def finditer(self, *a, **k): return self._get().finditer(*a, **k)

    def __getattr__(self, name: str):  # pattern, flags, groups, groupindex, scanner...
        return getattr(self._get(), name)

    def __repr__(self) -> str:
        return f"LazyPattern({self._args[0]!r}, {self._args[1]!r})"

    def __copy__(self): return self
    def __deepcopy__(self, memo): return self


def _project_caller(depth: int = 2) -> bool:
    try:
        f = sys._getframe(depth)
    except ValueError:
        return False
    fn = f.f_code.co_filename
    return fn.startswith(ROOT + os.sep) and f.f_globals.get("__name__") != __name__


def _compile(pattern, flags=0):
    # only this project's own modules get lazy patterns; the standard library and Pillow compile as usual
    if isinstance(pattern, str) and _project_caller():
        lp = LazyPattern(pattern, flags)
        with _lock:
            _patterns.append(lp)
        return lp
    return _real_compile(pattern, flags)


# ------------------------------------------------------------------ lazy modules

class _LazyModule(types.ModuleType):
    """A module that has been found but not executed. The first attribute it does not have yet runs it.
    (importlib.util.LazyLoader does the same, but it also executes on a second `import x` of the same module,
    which is exactly what happens when two of our modules import it, so it postpones nothing here.)"""

    def __getattr__(self, name: str):
        if name in _PROBES:  # the import system and inspect tools asking what a module is; not use of it
            raise AttributeError(name)
        _load(self)
        return object.__getattribute__(self, name)


_PROBES = frozenset(("__loader__", "__package__", "__spec__", "__path__", "__file__", "__cached__", "__wrapped__"))
_load_lock = threading.RLock()
_loading: dict = {}  # module name -> real loader, while postponed or being executed
_after: dict = {}    # module name -> callbacks to run once it has really been loaded


def after_load(name: str, fn) -> None:
    """Run fn() when the lazy module `name` is really loaded (now, if it already is)."""
    with _load_lock:
        mod = sys.modules.get(name)
        if mod is not None and type(mod) is _LazyModule:
            _after.setdefault(name, []).append(fn)
            return
    fn()


def _load(mod: types.ModuleType) -> None:
    name = object.__getattribute__(mod, "__name__")
    with _load_lock:
        if type(mod) is not _LazyModule:
            return
        entry = _loading.get(name)
        if entry is None or entry[1]:  # not ours, or the module's own code is asking for itself half-way through
            return
        entry[1] = True
        try:
            real = entry[0]
            real.exec_module(mod)
        except BaseException:
            entry[1] = False
            raise
        mod.__loader__ = real
        spec = mod.__spec__
        if spec is not None:
            spec.loader = real
        mod.__class__ = types.ModuleType
        _loading.pop(name, None)
        for fn in _after.pop(name, []):
            try:
                fn()
            except Exception:  # noqa: BLE001  (a hook must never break the import it waited for)
                pass


class _Deferred:
    """The loader of a lazy module: creates the empty module, executes nothing."""

    def __init__(self, real) -> None:
        self.real = real

    def create_module(self, spec):
        mod = _LazyModule(spec.name)
        _loading[spec.name] = [self.real, False]
        return mod

    def exec_module(self, module) -> None:
        return None


class _LazyFinder:
    """Finds the modules in LAZY_MODULES (plain source modules) and hands out deferred ones."""

    @classmethod
    def find_spec(cls, name, path=None, target=None):
        if name not in LAZY_MODULES:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or not isinstance(spec.loader, importlib.machinery.SourceFileLoader):
            return None
        spec.loader = _Deferred(spec.loader)
        return spec


# ------------------------------------------------------------------ public API

def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    re.compile = _compile  # type: ignore[assignment]
    sys.meta_path.insert(0, _LazyFinder)


def uninstall() -> None:
    """Back to the plain behaviour for modules imported from now on (patterns already made stay lazy)."""
    global _installed
    if not _installed:
        return
    _installed = False
    if re.compile is _compile:
        re.compile = _real_compile  # type: ignore[assignment]
    try:
        sys.meta_path.remove(_LazyFinder)
    except ValueError:
        pass


def pending() -> dict:
    """What is still postponed: patterns not compiled yet, lazy modules not loaded yet (for tests and the debug report)."""
    mods = [n for n in LAZY_MODULES if type(sys.modules.get(n)) is _LazyModule]
    with _lock:
        pats = sum(1 for p in _patterns if p._p is None)
    return {"patterns": pats, "modules": mods}


def warm() -> None:
    """Do the postponed work now: load the lazy modules (their own patterns are lazy too), then compile the patterns."""
    for name in LAZY_MODULES:
        m = sys.modules.get(name)
        if type(m) is _LazyModule:
            try:
                _load(m)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0)  # let a command that arrived meanwhile run
    for p in list(_patterns):
        try:
            p._get()
        except Exception:  # noqa: BLE001  (a bad pattern raises when used, as it would have at import)
            pass
        time.sleep(0)
    uninstall()


def warm_async() -> None:
    if not _installed:
        return
    threading.Thread(target=warm, name="lazyboot-warm", daemon=True).start()
