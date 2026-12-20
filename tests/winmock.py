"""Run Nimbus's Windows code paths on any OS, for tests.

Several modules decide `WIN = sys.platform.startswith("win")` once, at import. `as_windows()` fakes the platform and
the Windows environment variables, reloads those modules so they take their Windows branches, and puts everything
back (and reloads again as the real platform) on exit.

What this proves: the Windows branches import, pick the right paths and build the right commands. What it cannot
prove: that Win32, COM, winrt or PowerShell behave as the code expects. The windows-latest job in
.github/workflows/tests.yml and a manual run on a real PC cover that.

It swaps module state globally, so a lock makes concurrent users take turns (a second thread waits, it does not see
half-faked modules). Code under test that runs threads of its own still sees the fake platform while the block is open.
"""
from __future__ import annotations

import contextlib
import importlib
import os
import shutil
import sys
import tempfile
import threading
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

_LOCK = threading.RLock()  # re-entrant: one thread may nest as_windows() blocks
# Ambient settings of a developer's real Nimbus install; a test of the default paths must not see them.
ISOLATE_ENV = ("NIMBUS_DATA", "NIMBUS_CONFIG", "NIMBUS_STATE", "NIMBUS_CACHE", "NIMBUS_VENV", "NIMBUS_CEP_DIR", "NIMBUS_LOG")  # winfix-r3:isolation


# Import order matters: the later ones import the earlier ones.
MODULES = ("win_store", "memory", "desktop", "winsys", "quick", "integrations", "updater", "nimbusd")


def _reload_all():
    for name in MODULES:
        try:
            importlib.reload(importlib.import_module(name))
        except ImportError:
            pass  # a module this branch does not have


@contextlib.contextmanager
def as_windows(env: dict | None = None):
    """Yield a temp dir that stands in for the user profile; %APPDATA% and %LOCALAPPDATA% live under it."""
    with _LOCK:
        with _as_windows(env) as home:
            yield home


@contextlib.contextmanager
def _as_windows(env):
    for name in MODULES:  # import once as the real platform so the reload below has something to reload
        try:
            importlib.import_module(name)
        except ImportError:
            pass
    home = tempfile.mkdtemp(prefix="nimbus-win-")
    fake_env = {
        "APPDATA": os.path.join(home, "AppData", "Roaming"),
        "LOCALAPPDATA": os.path.join(home, "AppData", "Local"),
        "USERPROFILE": home,
        "SystemRoot": r"C:\Windows",
        **(env or {}),
    }
    winapi = types.SimpleNamespace(NeedCurrentDirectoryForExePath=lambda exe: False)
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(sys, "platform", "win32"))
        stack.enter_context(mock.patch.dict(os.environ, fake_env))
        for k in ISOLATE_ENV:  # winfix-r2:tests-premiere; an explicit env= from the caller wins
            if k not in (env or {}):
                os.environ.pop(k, None)  # restored by the patch.dict above on exit
        stack.enter_context(mock.patch.object(shutil, "_winapi", winapi, create=True))  # shutil.which on win32
        try:
            _reload_all()
            yield home
        finally:
            stack.close()  # platform and environment back first, so the reload below sees the real ones
            try:
                _reload_all()  # rebuild the modules the way Linux (or macOS) sees them
            finally:
                shutil.rmtree(home, ignore_errors=True)
