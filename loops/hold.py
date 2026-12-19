"""State-holding loops with (nearly) zero CPU. None of them ever fakes mouse or keyboard input.

keep_awake    asks the OS not to idle or sleep: a held `systemd-inhibit ... sleep infinity` child on Linux, injected
              awake_start/awake_stop (SetThreadExecutionState) on Windows. params: for_s, until_loop.
hold_volume   re-applies one level at 2 Hz (kept from the core; restores the old level on stop).
volume_guard  clamps the master volume to a ceiling at 2 Hz; optional ducking lowers other apps while a call is on
              and puts back their exact previous levels when it ends or the loop stops.
sleep_timer   countdown, linear volume fade over the last 60 s, then pause_media(), then the volume goes back to
              its pre-fade level. faster/slower remove/add 5 minutes. Stops early if the user starts media again.

Everything is injected (see register): backends is a dict with any of
  spawn, awake_start, awake_stop, platform, get_volume, set_volume, call_active, list_apps, set_app_volume,
  pause_media, media_playing.
Every volume this module changes is put back on stop, including when the loop dies from an error.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading

from .runtime import Driver, LoopError

TICK_VOLUME = 0.5            # 2 Hz
FADE_S = 60.0
TIMER_STEP_S = 300.0         # faster/slower move the sleep timer by 5 minutes
MAX_TIMER_S = 12 * 3600


def _fmt(s: float) -> str:
    s = max(0, int(round(s)))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _num(x, default=None):
    if isinstance(x, bool) or x is None:
        return default
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _win_execution_state(on: bool) -> None:
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM, ES_DISPLAY = 0x80000000, 0x1, 0x2
    ctypes.windll.kernel32.SetThreadExecutionState(  # type: ignore[attr-defined]
        ES_CONTINUOUS | ES_SYSTEM | ES_DISPLAY if on else ES_CONTINUOUS)


def _win_hold():
    """Hold the execution state on ONE dedicated thread and return a function that releases it.
    SetThreadExecutionState(ES_CONTINUOUS) is per thread: set from a short-lived handler thread it vanishes when that
    thread exits, and clearing it from the stopping thread would not touch it. A keeper thread fixes both."""
    gate, release, err = threading.Event(), threading.Event(), []

    def keeper():
        try:
            _win_execution_state(True)
        except Exception as e:  # noqa: BLE001
            err.append(e)
            gate.set()
            return
        gate.set()
        release.wait()
        try:
            _win_execution_state(False)
        except Exception:  # noqa: BLE001
            pass

    t = threading.Thread(target=keeper, daemon=True, name="nimbus-awake")
    t.start()
    gate.wait(2.0)
    if err:
        raise LoopError(f"cannot keep the PC awake here: {err[0]}")

    def stop():
        release.set()
        t.join(1.0)
    return stop


# ---------------------------------------------------------------- keep_awake
class KeepAwakeDriver(Driver):
    kind = "keep_awake"
    label = "keeping the PC awake"
    icon = "awake"

    def __init__(self, spawn=None, win_state=None, awake_start=None, awake_stop=None, registry=None,
                 platform=None) -> None:
        if win_state is not None:
            awake_start = awake_start or (lambda: win_state(True))
            awake_stop = awake_stop or (lambda: win_state(False))
        self.spawn, self.awake_start, self.awake_stop = spawn, awake_start, awake_stop
        self.registry = registry
        self.platform = platform or sys.platform
        self.win_forced = win_state is not None
        self.proc = None
        self.win = False
        self._win_stop = None
        self.until = None
        self._loop = None

    def _is_win(self) -> bool:
        return self.win_forced or self.platform.startswith("win")

    def _acquire(self) -> None:
        if self._is_win():
            if self.awake_start is not None:
                self.awake_start()
            else:
                self._win_stop = _win_hold()
            self.win = True
            return
        spawn = self.spawn
        if spawn is None:
            if shutil.which("systemd-inhibit") is None:
                raise LoopError("cannot keep the PC awake here: systemd-inhibit is not installed")
            # bounded, not `sleep infinity`: if the daemon dies without stop() the inhibitor must still end by itself
            left = self._loop.remaining_s if self._loop is not None else 3600.0
            secs = str(int(min(max(left, 30.0), 86400.0)) + 30)
            spawn = lambda: subprocess.Popen(  # noqa: E731
                ["systemd-inhibit", "--what=idle:sleep", "--who=Nimbus", "--why=Nimbus", "--mode=block",
                 "sleep", secs], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.proc = spawn()
        except OSError as e:
            raise LoopError(f"cannot keep the PC awake here: {e}")

    def _release(self) -> None:
        if self.win:
            self.win = False
            ws, self._win_stop = self._win_stop, None
            try:
                if ws is not None:
                    ws()
                else:
                    (self.awake_stop or (lambda: _win_execution_state(False)))()
            except Exception:  # noqa: BLE001
                pass
        if self.proc is not None:
            p, self.proc = self.proc, None
            try:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except Exception:  # noqa: BLE001
                    p.kill()
            except Exception:  # noqa: BLE001
                pass

    def start(self, loop) -> None:
        self._loop = loop
        until = loop.params.get("until_loop")
        if until:
            self.until = str(until)
            if self.registry is not None and self.registry.find(self.until) is None:
                raise LoopError(f"no loop called '{until}' to keep awake for")
        for_s = _num(loop.params.get("for_s"))
        if for_s is not None and for_s > 0:
            loop.limits["max_s"] = for_s
        self._acquire()

    def tick(self, loop):
        if self.until and self.registry is not None:
            other = self.registry.find(self.until)
            if other is None or other is loop:
                self.registry.stop(loop, "the loop I was waiting for ended")
                return 1.0
        if self.proc is not None and getattr(self.proc, "poll", None) and self.proc.poll() is not None:
            raise RuntimeError("the sleep inhibitor exited")
        return 1.0 if self.until else 10.0

    def pause(self, loop) -> None:
        self._release()

    def resume(self, loop) -> None:
        self._acquire()

    def stop(self, loop, why: str) -> None:
        self._release()

    def status(self, loop) -> dict:
        return {"speed": None, "detail": "until " + self.until + " ends" if self.until else ""}


# ---------------------------------------------------------------- hold_volume (core)
class HoldVolumeDriver(Driver):
    kind = "hold_volume"
    label = "holding the volume"
    icon = "volume"
    adjustable = True

    def __init__(self, get=None, set_=None) -> None:
        self.get, self.set = get, set_
        self.saved = None

    def start(self, loop) -> None:
        if self.get is None or self.set is None:
            raise LoopError("no volume control available")
        self.saved = self.get()

    def tick(self, loop):
        want = int(loop.params.get("level", 25))
        if self.get() != want:
            self.set(want)
        return 2.0

    def adjust(self, loop, op, amount=None) -> dict:
        lvl = int(loop.params.get("level", 25))
        if op in ("faster", "more"):
            return {"level": min(100, lvl + (5 if amount == "half" else 10))}
        if op in ("slower", "less"):
            return {"level": max(0, lvl - (5 if amount == "half" else 10))}
        if op == "set" and isinstance(amount, (int, float)):
            return {"level": int(amount)}
        return {}

    def stop(self, loop, why: str) -> None:
        if self.saved is not None and self.set is not None:
            try:
                self.set(self.saved)
            except Exception:  # noqa: BLE001
                pass
            self.saved = None

    def status(self, loop) -> dict:
        return {"speed": None, "detail": f"{loop.params.get('level', 25)}%"}


# ---------------------------------------------------------------- volume_guard
class VolumeGuardDriver(Driver):
    kind = "volume_guard"
    label = "guarding the volume"
    icon = "volume"
    adjustable = True

    def __init__(self, be: dict | None = None) -> None:
        be = be or {}
        self.get, self.set = be.get("get_volume"), be.get("set_volume")
        self.call_active = be.get("call_active")
        self.list_apps, self.set_app = be.get("list_apps"), be.get("set_app_volume")
        self.orig = None          # master level before our first clamp
        self.last_set = None      # what we last wrote to the master
        self.ducked: dict = {}    # app id -> {"prev": level, "set": level we wrote}
        self.off_since = None     # when the call was last seen to end (grace before un-ducking)

    def start(self, loop) -> None:
        if self.get is None or self.set is None:
            raise LoopError("no volume control available")
        if loop.params.get("duck") and not (self.call_active and self.list_apps and self.set_app):
            raise LoopError("cannot duck other apps here: no per-app volume or call detection")

    # -- master clamp
    def _ceiling(self, loop) -> float:
        c = _num(loop.params.get("ceiling", loop.params.get("level")), 50.0)
        return min(100.0, max(0.0, c))

    def _clamp(self, loop) -> None:
        cur, ceil = self.get(), self._ceiling(loop)
        if cur is not None and cur > ceil + 0.5:
            if self.orig is None:
                self.orig = cur
            self.set(ceil)
            self.last_set = ceil

    # -- ducking
    def _duck_to(self, loop) -> float:
        return min(100.0, max(0.0, _num(loop.params.get("duck_to"), 20.0)))

    def _duck(self, loop) -> None:
        apps = self.list_apps() or {}
        skip = {str(x) for x in (loop.params.get("exclude") or [])}
        for gone in [a for a in self.ducked if a not in apps]:
            del self.ducked[gone]          # the app closed: nothing to restore
        target = self._duck_to(loop)
        for app, vol in apps.items():
            if app in self.ducked or str(app) in skip or vol is None or vol <= target:
                continue
            self.ducked[app] = {"prev": vol, "set": target}
            self.set_app(app, target)

    def _unduck(self) -> None:
        """Put every app we lowered back to its exact previous level. An app the user moved meanwhile is left alone."""
        if not self.ducked:
            return
        try:
            apps = self.list_apps() or {}
        except Exception:  # noqa: BLE001
            apps = None
        recs, self.ducked = self.ducked, {}
        for app, rec in recs.items():
            if apps is not None:
                cur = apps.get(app)
                if cur is None or abs(cur - rec["set"]) > 1:
                    continue
            try:
                self.set_app(app, rec["prev"])
            except Exception:  # noqa: BLE001
                pass

    def tick(self, loop):
        self._clamp(loop)
        if loop.params.get("duck") and self.call_active:
            if self.call_active():
                self.off_since = None
                self._duck(loop)
            elif self.ducked:
                now = loop.clock()
                if self.off_since is None:
                    self.off_since = now
                if now - self.off_since >= (_num(loop.params.get("release_s"), 1.5) or 0.0):
                    self._unduck()
                    self.off_since = None
        return TICK_VOLUME

    def pause(self, loop) -> None:
        self._unduck()       # a paused guard does not leave other apps lowered
        self.off_since = None

    def adjust(self, loop, op, amount=None) -> dict:
        c = self._ceiling(loop)
        step = 5 if amount == "half" else 10
        if op in ("faster", "more"):
            return {"ceiling": min(100, c + step)}
        if op in ("slower", "less"):
            return {"ceiling": max(0, c - step)}
        if op == "set" and _num(amount) is not None:
            return {"ceiling": max(0, min(100, _num(amount)))}
        return {}

    def stop(self, loop, why: str) -> None:
        try:
            self._unduck()
        finally:
            if self.orig is not None and self.set is not None:
                orig, self.orig = self.orig, None
                try:
                    cur = self.get()
                except Exception:  # noqa: BLE001
                    cur = self.last_set
                if cur is None or self.last_set is None or abs(cur - self.last_set) <= 1:
                    try:
                        self.set(orig)
                    except Exception:  # noqa: BLE001
                        pass

    def status(self, loop) -> dict:
        d = f"max {int(self._ceiling(loop))}%"
        if self.ducked:
            d += f", {len(self.ducked)} app(s) ducked"
        return {"speed": None, "detail": d}


# ---------------------------------------------------------------- sleep_timer
class SleepTimerDriver(Driver):
    kind = "sleep_timer"
    label = "sleep timer"
    icon = "timer"
    adjustable = True

    def __init__(self, be: dict | None = None, registry=None) -> None:
        be = be or {}
        self.get, self.set = be.get("get_volume"), be.get("set_volume")
        self.pause_media, self.media_playing = be.get("pause_media"), be.get("media_playing")
        self.registry = registry
        self.base = None          # volume before the fade began
        self.last_set = None
        self.seen_playing = False
        self._idle = False
        self.done = False

    @staticmethod
    def total(loop) -> float:
        return float(loop.params.get("for_s") or 0)

    def start(self, loop) -> None:
        p = loop.params
        total = _num(p.get("for_s"))
        if total is None and _num(p.get("minutes")) is not None:
            total = _num(p.get("minutes")) * 60
        if total is None or total <= 0:
            raise LoopError("how long should the sleep timer run?")
        p["for_s"] = min(total, MAX_TIMER_S)
        if self.pause_media is None:
            raise LoopError("no way to pause media here")
        loop.limits["max_s"] = max(float(loop.limits.get("max_s", 0)), p["for_s"] + 120)

    def remaining(self, loop) -> float:
        return self.total(loop) - loop.elapsed_s

    def _fade_s(self, loop) -> float:
        return min(FADE_S, self.total(loop))

    def _restore(self) -> None:
        if self.base is not None and self.set is not None:
            base, last, self.base, self.last_set = self.base, self.last_set, None, None
            if last is not None and self.get is not None:
                try:
                    cur = self.get()
                except Exception:  # noqa: BLE001
                    cur = None
                if cur is not None and abs(cur - last) > 2:
                    return       # the user moved the volume during the fade: theirs wins
            self.set(base)

    def tick(self, loop):
        if self.done:
            return None
        loop.limits["max_s"] = max(float(loop.limits["max_s"]), self.total(loop) + 120)  # after "slower"
        if self.media_playing is not None:
            playing = bool(self.media_playing())
            if playing and not self.seen_playing:
                self.seen_playing = True
            elif playing and self._idle:
                self._finish(loop, "you started playing again", pause=False)
                return None
            self._idle = not playing
        r, fade = self.remaining(loop), self._fade_s(loop)
        if r > fade:
            if self.base is not None:          # time was added during the fade: back to full volume
                self._restore()
            return max(0.2, min(5.0, r - fade))
        if r <= 0:
            self._finish(loop, "sleep timer finished", pause=True)
            return None
        if self.get is not None and self.set is not None:
            if self.base is None:
                self.base = self.get()
            if self.base is not None:
                lvl = fade_level(self.base, r, fade)
                if lvl != self.last_set:
                    self.set(lvl)
                    self.last_set = lvl
        return min(1.0, max(0.05, r))

    def _finish(self, loop, why: str, pause: bool) -> None:
        self.done = True
        try:
            if pause:
                self.pause_media()
        finally:
            try:
                self._restore()
            finally:
                if self.registry is not None:
                    self.registry.stop(loop, why)

    def pause(self, loop) -> None:
        self._restore()      # a paused timer does not leave the volume lowered

    def adjust(self, loop, op, amount=None) -> dict:
        total = self.total(loop)
        step = TIMER_STEP_S / 2 if amount == "half" else TIMER_STEP_S
        if op in ("faster", "more"):
            return {"for_s": max(loop.elapsed_s + 10, total - step)}
        if op in ("slower", "less"):
            return {"for_s": min(MAX_TIMER_S, total + step)}
        if op == "set" and _num(amount) is not None and _num(amount) > 0:
            return {"for_s": min(MAX_TIMER_S, _num(amount) * 60)}
        return {}

    def stop(self, loop, why: str) -> None:
        self.done = True
        try:
            self._restore()
        except Exception:  # noqa: BLE001
            pass

    def status(self, loop) -> dict:
        return {"speed": None, "detail": _fmt(self.remaining(loop)) + " left"}


def fade_level(base, remaining: float, fade_s: float):
    """Linear fade: base at the start of the fade window, 0 when time is up."""
    if fade_s <= 0:
        return 0
    lvl = base * max(0.0, min(1.0, remaining / fade_s))
    return int(round(lvl)) if isinstance(base, int) else round(lvl, 2)


# ---------------------------------------------------------------- registration
def register(registry, backends: dict | None = None) -> None:
    """Add keep_awake, hold_volume, volume_guard and sleep_timer to registry.drivers."""
    be = dict(backends or {})
    registry.drivers["keep_awake"] = lambda: KeepAwakeDriver(
        spawn=be.get("spawn"), awake_start=be.get("awake_start"), awake_stop=be.get("awake_stop"),
        registry=registry, platform=be.get("platform"))
    registry.drivers["hold_volume"] = lambda: HoldVolumeDriver(be.get("get_volume"), be.get("set_volume"))
    registry.drivers["volume_guard"] = lambda: VolumeGuardDriver(be)
    registry.drivers["sleep_timer"] = lambda: SleepTimerDriver(be, registry)


def install(registry, volume_get=None, volume_set=None, **more) -> None:
    """Entry point the core calls (loops.install)."""
    register(registry, {"get_volume": volume_get, "set_volume": volume_set, **more})
