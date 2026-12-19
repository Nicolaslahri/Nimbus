"""Windows start-up and polling costs, kept in one place.

Nothing here runs on its own: nimbusd.py calls install() once on Windows, and winsys.py asks for run_coro().

  which     shutil.which with a memory. On Windows every lookup tries each PATH folder with every PATHEXT ending
            (about 40 folders x 12 endings, a few hundred file checks that antivirus software likes to inspect), and
            Nimbus asks about two dozen tools while it starts and again on every status refresh.
  run_coro  runs a winrt coroutine on one long-lived event loop thread. asyncio.run() built and tore down a loop (and
            a COM apartment on its thread) for every media poll, which the daemon makes every 1.5 seconds.
"""
from __future__ import annotations

import os
import shutil
import sys
import threading
import time

# ---------------------------------------------------------------- which

_orig_which = shutil.which
FOUND_TTL = 300.0   # a found tool is re-checked with one stat each call; this only bounds how long a hit is trusted
MISSING_TTL = 15.0  # a missing tool is looked for again after this many seconds (an install shows up quickly)
_cache: dict = {}


def which(cmd, mode=os.F_OK | os.X_OK, path=None):
    """shutil.which, remembering the answer. Calls with an explicit path or mode go to the real thing."""
    if path is not None or mode != (os.F_OK | os.X_OK) or not isinstance(cmd, str):
        return _orig_which(cmd, mode, path)
    key = (cmd, os.environ.get("PATH", ""), os.environ.get("PATHEXT", ""), os.getcwd())
    now = time.monotonic()
    hit = _cache.get(key)
    if hit:
        stamp, found = hit
        if found is None:
            if now - stamp < MISSING_TTL:
                return None
        elif now - stamp < FOUND_TTL and os.path.exists(found):
            return found
    found = _orig_which(cmd)
    if len(_cache) > 512:
        _cache.clear()
    _cache[key] = (now, found)
    return found


def forget() -> None:
    """Drop every remembered answer (after something was installed)."""
    _cache.clear()


def install(force: bool = False) -> bool:
    """Make shutil.which the remembering one. Windows only (or force=True, for tests). True when it was installed."""
    if not (force or sys.platform.startswith("win")):
        return False
    if shutil.which is _orig_which:
        shutil.which = which
    return True


def uninstall() -> None:
    shutil.which = _orig_which
    forget()


# ---------------------------------------------------------------- one event loop for winrt

_loop = None
_thread = None
_lock = threading.Lock()


def _loop_forever(loop) -> None:
    import asyncio
    asyncio.set_event_loop(loop)
    loop.run_forever()


def _ensure_loop():
    global _loop, _thread
    with _lock:
        if _loop is None or _loop.is_closed() or _thread is None or not _thread.is_alive():
            import asyncio
            _loop = asyncio.new_event_loop()
            _thread = threading.Thread(target=_loop_forever, args=(_loop,), name="nimbus-winrt", daemon=True)
            _thread.start()
        return _loop


def run_coro(fn, *args, timeout: float = 30.0):
    """fn(*args) is a coroutine function: run it to completion on the shared loop and return its result."""
    import asyncio
    if threading.current_thread() is _thread:  # called from inside the loop itself: waiting here would deadlock
        raise RuntimeError("run_coro called from the winrt loop thread")
    fut = asyncio.run_coroutine_threadsafe(fn(*args), _ensure_loop())
    try:
        return fut.result(timeout)
    except BaseException:
        fut.cancel()
        raise
