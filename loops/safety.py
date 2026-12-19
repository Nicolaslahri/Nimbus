"""Safety guards for loops: takeover (the user moves the mouse or types), game mode, window closed, focus switched
away, and a CPU watchdog. Time limits, the 90% warning and per-loop errors live in the registry itself. Everything the
guards read is injected, so tests need no real devices.

    sf = install(registry, pointer=..., hands=..., input_idle=..., game_probe=..., active_window=..., clock=...)
"""
from __future__ import annotations

import re
import threading
import time
from typing import Callable, Iterable

GRACE_S = 1.5            # after Nimbus's own input, pointer movement is not a takeover
MOVE_PX = 6              # a takeover is more than this many pixels of movement
SAMPLE_S = 0.1
BLUR_S = 1.0             # focus must stay elsewhere this long before "switched away"
IDLE_MS = 400            # fresh real keyboard/mouse input younger than this is a takeover (non-injecting loops)
MAX_TICK_HZ = 250        # a loop ticking faster than this ...
MAX_TICK_SUSTAIN_S = 2.0  # ... for this long is runaway and gets stopped
TICK_SAMPLE_S = 0.25
POINTER_KINDS = ("scroll", "scroll_native", "click", "click_every")
PROBE_TTL_S = {"game": 1.0, "active": 0.25, "windows": 0.5, "alive": 0.5, "idle": 0.1}   # guards run on every tick

TAKEOVER_WHY = "you took the mouse"
BLUR_WHY = "you switched away"
CLOSED_WHY = "the window closed"
GAME_WHY = "game mode"
RUNAWAY_WHY = "runaway loop (too many ticks)"

KIND_DEFAULTS = {
    "scroll": {"max_s": 1800, "stop_on": ["blur", "takeover", "end"]},
    "click": {"max_s": 3600, "stop_on": ["blur", "takeover"]},
    "skip_ads": {"max_s": 4 * 3600, "stop_on": []},
    "refresh": {"max_s": 8 * 3600, "stop_on": ["takeover"]},
    "watch": {"max_s": 8 * 3600, "stop_on": []},
    "keep_awake": {"max_s": 8 * 3600, "stop_on": []},
    "hold_volume": {"max_s": 4 * 3600, "stop_on": []},
    "scroll_native": {"max_s": 1800, "stop_on": ["blur", "takeover", "end"]},
    "click_every": {"max_s": 3600, "stop_on": ["blur", "takeover"]},
    "read_along": {"max_s": 3600, "stop_on": ["blur", "takeover", "end"]},
    "refresh_native": {"max_s": 8 * 3600, "stop_on": ["takeover"]},
    "volume_guard": {"max_s": 4 * 3600, "stop_on": []},
    "sleep_timer": {"max_s": 12 * 3600, "stop_on": []},
}

# Process names / window classes that mean "a game (or its anti-cheat) is running". Case-insensitive regexes,
# matched with search against each process name or window class.
GAME_HINTS = (
    # anti-cheat and launchers
    r"easyanticheat", r"^eac_", r"battleye", r"beservice", r"^beclient", r"vgc\b", r"vanguard", r"faceit",
    r"esportal", r"xigncode", r"gameguard", r"punkbuster", r"^eossdk", r"riotclientservices",
    # engines / runtimes that games use for their window class
    r"unrealwindow", r"unitywndclass", r"^sdl_app$", r"gamescope", r"^steam_app_\d+", r"^gamemoded?$",
    # common titles
    r"valorant", r"^cs2$", r"^csgo", r"fortnite", r"gta5", r"gtav", r"eldenring", r"^dota2", r"leagueoflegends",
    r"league of legends", r"overwatch", r"r5apex", r"apexlegends", r"rocketleague", r"destiny2", r"cyberpunk2077",
    r"witcher3", r"rdr2", r"minecraft", r"roblox", r"genshinimpact", r"hogwartslegacy", r"baldur", r"bg3",
    r"warzone", r"modernwarfare", r"cod\.exe", r"pubg", r"tslgame", r"rainbowsix", r"r6siege", r"escapefromtarkov",
    r"helldivers", r"palworld", r"starfield", r"forzahorizon", r"eurotruck", r"terraria", r"stardewvalley",
)
_HINT_RES = tuple(re.compile(p, re.I) for p in GAME_HINTS)


def is_game(proc_names: Iterable[str] | str | None) -> bool:
    """True when any process name / window class looks like a game or anti-cheat."""
    if not proc_names:
        return False
    if isinstance(proc_names, str):
        proc_names = [proc_names]
    for n in proc_names:
        n = str(n or "").strip()
        if n.lower().endswith(".exe"):
            n = n[:-4]
        if n and any(r.search(n) for r in _HINT_RES):
            return True
    return False


def _num(v, default=None):
    """An attribute that may be a timestamp, a callable returning one, or missing."""
    try:
        if callable(v):
            v = v()
        return float(v) if v is not None and not isinstance(v, bool) else default
    except Exception:  # noqa: BLE001
        return default


class Safety:
    def __init__(self, registry, pointer: Callable[[], tuple | None] | None = None,
                 game_mode: Callable[[], bool] | None = None, active_window: Callable[[], str] | None = None,
                 window_alive: Callable[[str], bool] | None = None, clock=time.monotonic, *,
                 hands=None, bridge=None, input_idle: Callable[[], float | None] | None = None,
                 game_probe: Callable[[], object] | None = None, watch=None,
                 windows: Callable[[], Iterable[str]] | None = None) -> None:
        self.reg, self.pointer, self.clock = registry, pointer, clock
        self.game_mode = game_probe if game_probe is not None else game_mode
        self.active_window, self.window_alive, self.windows = active_window, window_alive, windows
        self.hands, self.bridge, self.input_idle, self.watch = hands, bridge, input_idle, watch
        self._own_until = 0.0
        self._last_pt: tuple | None = None
        self._last_sample = -1e9
        self._seq = 0                       # bumped each time a pointer takeover is seen
        self._seen: dict[str, int] = {}     # per loop: last takeover seq it has been judged against
        self._blur_since: dict[str, float] = {}
        self._game_paused: set[str] = set()
        self._ticks: dict[str, list] = {}   # loop id -> [t0, ticks0, over_since]
        self._lock = threading.Lock()
        self._probes: dict = {}             # (name, key) -> (taken_at, value): a probe may be a process listing
        for k, v in KIND_DEFAULTS.items():
            registry.kind_defaults.setdefault(k, dict(v))
        registry.add_guard(self.guard)
        try:    # a stopped loop leaves nothing behind in the per-loop tables
            registry.on_event(lambda ev: self.forget(ev["loop"]["id"]) if ev.get("type") == "stopped" else None)
        except Exception:  # noqa: BLE001
            pass

    def _cached(self, name: str, key, fn):
        """fn() at most once per PROBE_TTL_S[name] (per key). A probe that raises is not cached and re-raises."""
        now = self.clock()
        with self._lock:
            hit = self._probes.get((name, key))
        if hit is not None and 0 <= now - hit[0] < PROBE_TTL_S[name]:
            return hit[1]
        v = fn()
        with self._lock:
            self._probes[(name, key)] = (now, v)
        return v

    # ---- Nimbus's own input
    def own_input(self) -> None:
        """Nimbus is about to inject input: ignore the pointer for a moment (call from Hands wrappers)."""
        self._own_until = self.clock() + GRACE_S
        self._last_pt = None

    def _own_recent(self, now: float) -> bool:
        if now < self._own_until:
            return True
        if self.hands is not None:
            for attr in ("moved", "esc_at"):
                t = _num(getattr(self.hands, attr, None))
                if t is not None and 0 <= now - t < GRACE_S:
                    return True
        return False

    # ---- pointer takeover
    def _takeover(self) -> bool:
        """Sample the pointer (rate limited). True when this sample saw the user move it."""
        if self.pointer is None:
            return False
        now = self.clock()
        if now - self._last_sample < SAMPLE_S:
            return False
        self._last_sample = now
        try:
            pt = self.pointer()
        except Exception:  # noqa: BLE001
            return False
        if pt is None:
            return False
        if self._own_recent(now):
            self._last_pt = pt
            return False
        last, self._last_pt = self._last_pt, pt
        if last is None:
            return False
        if abs(pt[0] - last[0]) + abs(pt[1] - last[1]) > MOVE_PX:
            self._seq += 1
            return True
        return False

    def _took_mouse(self, loop) -> bool:
        with self._lock:
            seen = self._seen.setdefault(loop.id, self._seq)
            self._takeover()
            if self._seq > seen:
                self._seen[loop.id] = self._seq
                return True
        return False

    def _watch_triggered(self) -> bool:
        w = self.watch
        if w is None:
            return False
        try:
            return bool(getattr(w, "triggered", False))
        except Exception:  # noqa: BLE001
            return False

    def _typed(self, loop) -> bool:
        """Real keyboard/mouse input just now (Windows GetLastInputInfo). Only trusted for loops that do not inject
        input themselves, since their own events would reset the idle timer too."""
        if self.input_idle is None or getattr(loop.driver, "injects_input", False):
            return False
        if self._own_recent(self.clock()):
            return False
        try:
            idle = self._cached("idle", None, self.input_idle)
        except Exception:  # noqa: BLE001
            return False
        return idle is not None and 0 <= float(idle) < IDLE_MS

    def _wants_takeover(self, loop) -> bool:
        return "takeover" in loop.limits["stop_on"] and loop.state == "running"

    # ---- game mode
    def _gaming(self) -> bool:
        if self.game_mode is None:
            return False
        try:
            r = self._cached("game", None, self.game_mode)
        except Exception:  # noqa: BLE001
            return False
        if isinstance(r, (list, tuple, set, frozenset)):
            return is_game(r)
        return bool(r)

    # ---- runaway ticks
    def _runaway(self, loop) -> bool:
        now = self.clock()
        st = self._ticks.get(loop.id)
        if loop.state != "running":
            self._ticks.pop(loop.id, None)
            return False
        if st is None:
            self._ticks[loop.id] = [now, loop.ticks, None]
            return False
        dt = now - st[0]
        if dt < TICK_SAMPLE_S:
            return False
        rate = (loop.ticks - st[1]) / dt
        st[0], st[1] = now, loop.ticks
        if rate > MAX_TICK_HZ:
            if st[2] is None:
                st[2] = now - dt
            return now - st[2] >= MAX_TICK_SUSTAIN_S
        st[2] = None
        return False

    def forget(self, loop_id: str) -> None:
        with self._lock:
            for d in (self._seen, self._blur_since, self._ticks):
                d.pop(loop_id, None)
            self._game_paused.discard(loop_id)

    # ---- the guard
    def guard(self, loop) -> str | None:
        inject = bool(getattr(loop.driver, "injects_input", False))
        if loop.state not in ("running", "paused"):
            self.forget(loop.id)
            return None

        with self._lock:
            if self._runaway(loop):
                return RUNAWAY_WHY

        if self._wants_takeover(loop):
            if self._watch_triggered():
                return TAKEOVER_WHY
            if (inject or loop.kind in POINTER_KINDS) and self._took_mouse(loop):
                return TAKEOVER_WHY
            if self._typed(loop):
                return TAKEOVER_WHY

        if inject and self.game_mode is not None:
            gaming = self._gaming()
            if gaming and loop.state == "running":
                self._game_paused.add(loop.id)
                return "pause:" + GAME_WHY
            if not gaming and loop.id in self._game_paused and loop.state == "paused":
                self._game_paused.discard(loop.id)
                self.reg.resume(loop)

        if loop.window:
            if self._closed(loop):
                return CLOSED_WHY
            if "blur" in loop.limits["stop_on"] and self.active_window is not None and loop.state == "running":
                try:
                    cur = self._cached("active", None, self.active_window)
                except Exception:  # noqa: BLE001
                    cur = loop.window
                if isinstance(cur, (list, tuple, set, frozenset)):
                    cur = cur[0] if cur else ""
                if cur and cur != loop.window:
                    since = self._blur_since.setdefault(loop.id, self.clock())
                    if self.clock() - since >= BLUR_S:   # alt-tab flicker is not leaving
                        return BLUR_WHY
                else:
                    self._blur_since.pop(loop.id, None)
        return None

    def _closed(self, loop) -> bool:
        if self.windows is not None:
            try:
                if loop.window not in set(self._cached("windows", None, lambda: list(self.windows()))):
                    return True
            except Exception:  # noqa: BLE001
                pass
        if self.window_alive is not None:
            try:
                if not self._cached("alive", loop.window, lambda: self.window_alive(loop.window)):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False


def install(registry, **kw) -> Safety:
    return Safety(registry, **kw)
