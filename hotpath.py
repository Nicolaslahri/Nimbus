"""Keeps the instant-command path (nimbusd.fast_path, looks_like_command, the voice intent check) off slow
external work.

The regex work of one request is microseconds; what costs milliseconds is everything it touches: a `hyprctl
clients` call per window lookup (up to three in one request), a scan of every .desktop file for "open X", a
`flatpak info` process for "play X by Y", D-Bus round trips. This module does three things about it:

* request_scope(): within one request, a window list (and the MPRIS player list) is fetched at most once.
  The scope is per thread, so the background presence watcher and running tasks still see live data.
* desktop_apps is remembered until an applications directory changes (its mtime is the key).
* warm_up(): runs a set of typical phrases once at start-up so every regex of the path is compiled before the
  first real request (the first request after a start otherwise pays ~5 ms of compiling).
"""
from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import threading
import time

_local = threading.local()


class _Scope:
    def __init__(self, seed: dict | None = None) -> None:
        self.depth = 0
        self.cache: dict = dict(seed or {})


def request_scope(seed: dict | None = None):
    """`with request_scope():` — reentrant; the cache lives until the outermost scope ends."""
    return _ScopeCtx(seed)


class _ScopeCtx:
    def __init__(self, seed: dict | None) -> None:
        self.seed = seed

    def __enter__(self) -> None:
        s = getattr(_local, "scope", None)
        if s is None:
            s = _local.scope = _Scope(self.seed)
        elif self.seed:
            s.cache.update(self.seed)
        s.depth += 1

    def __exit__(self, *exc) -> None:
        s = _local.scope
        s.depth -= 1
        if s.depth == 0:
            _local.scope = None


def scoped(fn):
    """Run `fn` inside a request scope (nested calls share the outer one)."""
    @functools.wraps(fn)
    def wrapper(*a, **k):
        with request_scope():
            return fn(*a, **k)
    return wrapper


_recent: dict = {}
_recent_lock = threading.Lock()


def once_per_request(name: str, ttl: float = 0.0):
    """Decorator: inside a request scope, call the function once per distinct arguments and reuse the answer
    (a copy of lists, so a caller that edits it cannot spoil the next lookup). Outside a scope: always live.

    ttl > 0 (argument-less functions only): the last live answer is also reused by the *next* request scope for
    that many seconds. The voice intent check and the task that follows it judge the same sentence a few
    milliseconds apart, and a window list is a ~10-30 ms `hyprctl` call. Code that runs actions is never in a
    scope, so it always sees live windows, and every live answer refreshes the remembered one."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a):
            s = getattr(_local, "scope", None)
            if s is None:
                v = fn(*a)
                if ttl and not a:
                    with _recent_lock:
                        _recent[name] = (time.monotonic(), v)
                return _copy(v)
            key = (name, a)
            if key not in s.cache:
                hit = _recent.get(name) if ttl and not a else None
                if hit and time.monotonic() - hit[0] < ttl:
                    s.cache[key] = hit[1]
                else:
                    s.cache[key] = fn(*a)
                    if ttl and not a:
                        with _recent_lock:
                            _recent[name] = (time.monotonic(), s.cache[key])
            return _copy(s.cache[key])
        wrapper.uncached = fn
        return wrapper
    return deco


def _copy(v):
    return [dict(x) if isinstance(x, dict) else x for x in v] if isinstance(v, list) else v


def forget_recent() -> None:
    """Drop remembered answers (after something that changes windows, and in tests)."""
    with _recent_lock:
        _recent.clear()


def seed(**values) -> dict:
    """Pre-filled scope entries, e.g. request_scope(seed(list_windows=[], mpris_players=[]))."""
    return {(k, ()): v for k, v in values.items()}


# ---------------------------------------------------------------- .desktop files

def _dirs_signature() -> tuple:
    dirs = [os.path.join(os.path.expanduser("~"), ".local/share/applications")] + [
        os.path.join(d, "applications") for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")]
    sig = []
    for d in dirs:
        try:
            sig.append((d, os.stat(d).st_mtime_ns))
        except OSError:
            sig.append((d, 0))
    return tuple(sig)


def remember_while_unchanged(fn):
    """Cache a zero-argument directory scan until one of the application directories changes."""
    state: dict = {}

    @functools.wraps(fn)
    def wrapper():
        sig = _dirs_signature()
        if state.get("sig") != sig:
            state["value"] = fn()
            state["sig"] = sig
        return [(stem, list(names)) for stem, names in state["value"]]
    wrapper.uncached = fn
    return wrapper


# ---------------------------------------------------------------- Spotify on disk

_spotify_disk = {"t": -1e9, "v": False}


def spotify_on_disk(ttl: float = 300.0) -> bool:
    """Is the Spotify app (binary or flatpak) installed? `flatpak info` is a process of ~50 ms, so remember it."""
    if time.monotonic() - _spotify_disk["t"] < ttl:
        return _spotify_disk["v"]
    v = bool(shutil.which("spotify") or shutil.which("flatpak") and
             subprocess.run(["flatpak", "info", "com.spotify.Client"], capture_output=True).returncode == 0)
    _spotify_disk.update(t=time.monotonic(), v=v)
    return v


# ---------------------------------------------------------------- start-up warming

WARM_PHRASES = [
    "what time is it", "set a timer for 5 minutes", "remind me in 10 minutes to call mom", "what's the weather",
    "calculate 12 * 15", "convert 5 miles to km", "take a screenshot", "turn off wifi", "mute my mic", "lock the screen",
    "what's eating my gpu", "battery", "what song is this", "skip forward 30 seconds", "what's on my calendar",
    "take a note buy milk", "minimize this window", "close spotify", "pause", "next song", "volume up", "set volume to 40",
    "scroll down", "new tab", "workspace 2", "open youtube", "open github in a new tab", "open chrome", "launch spotify",
    "play Blinding Lights on spotify", "play lofi on youtube", "search youtube for cats", "google best laptop",
    "go to nickflix.in", "skip the ad", "speed up the video", "type hello in claude", "ask chatgpt what a monad is",
    "message Rahul on whatsapp I'm late", "message Priya on discord hi", "open claude and go to the work chat",
    "trim this from 0:10 to 0:45", "cut the silences", "add captions", "make it vertical", "auto grade this clip",
    "check the premiere connection", "turn proxies on", "pause. what's eating my gpu", "save a debug report",
    "hey nimbus what time is it", "can you open youtube", "mom I'm coming downstairs", "what's the capital of France",
    "explain how a transformer works", "tell claude to fix the build", "clear that", "fullscreen", "close the window",
]


def warm_up(fast_path, looks_like_command, bridge) -> float:
    """Compile every regex of the instant path (and fill the .desktop and Spotify caches) before a real request
    has to. No window or player is queried (the scope is pre-filled with empty lists); nothing is executed.
    Returns the seconds it took."""
    t0 = time.perf_counter()
    with request_scope(seed(list_windows=[], mpris_players=[])):
        for p in WARM_PHRASES:
            for fn in (fast_path, looks_like_command):
                try:
                    fn(p, bridge)
                except Exception:  # noqa: BLE001
                    pass
    return time.perf_counter() - t0
