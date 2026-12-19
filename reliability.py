"""Failure handling for the daemon: crash logging, log rotation, a watchdog for stuck tasks, a supervisor for the
command loop, and the rules for which model errors are worth one more try.

Kept apart from nimbusd.py so the daemon only needs small hooks, and so every piece can be tested with injected
failures (a brain that raises, a bridge that drops) and a fake clock.
"""
from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
import traceback

# ---------------------------------------------------------------- log with rotation

_log_lock = threading.Lock()


def append_log(path: str, line: str, max_bytes: int = 5_000_000, keep: int = 3, opener=None) -> None:
    """Append one dated line. Past max_bytes the file becomes path.1, path.1 becomes path.2... (keep files in all).
    Locked: many threads log at once, and an unlocked rotate could lose lines or rename a file in use."""
    try:
        with _log_lock:
            try:
                if os.path.getsize(path) > max_bytes:
                    for i in range(keep - 1, 0, -1):
                        if os.path.exists(f"{path}.{i}"):
                            os.replace(f"{path}.{i}", f"{path}.{i + 1}")
                    os.replace(path, path + ".1")
            except OSError:
                pass
            with open(path, "a", encoding="utf-8", opener=opener) as f:
                f.write(f"{time.strftime('%m-%d %H:%M:%S')} {line}\n")
    except OSError:
        pass


# ---------------------------------------------------------------- uncaught exceptions

def install_excepthooks(log_error_line) -> None:
    """A thread that dies with an exception used to leave only a traceback on stderr (which nobody reads). Log it, with
    the thread's name, where the debug report finds it. log_error_line(where, trace) writes one log record."""
    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        trace = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        log_error_line(f"thread {getattr(args.thread, 'name', '?')}", trace)

    def main_hook(tp, val, tb):
        log_error_line("main", "".join(traceback.format_exception(tp, val, tb)))
        sys.__excepthook__(tp, val, tb)
    threading.excepthook = thread_hook
    sys.excepthook = main_hook


def error_record(where: str, trace: str) -> str:
    return json.dumps({"ev": "traceback", "data": {"where": where, "trace": trace[-3000:]}})


# ---------------------------------------------------------------- which failures deserve another try

def is_transient(exc: BaseException) -> bool:
    """A dropped connection or an overloaded server: asking again may work. Timeouts are not here on purpose (a second
    wait of the same length helps nobody) and neither are sign-in problems or bad requests."""
    if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, http.client.RemoteDisconnected,
                        http.client.IncompleteRead)):
        return True
    return getattr(exc, "code", 0) in (429, 500, 502, 503, 504)


def brain_died(exc: BaseException) -> bool:
    """The model process or connection was lost before it answered (not the user stopping it, not a sign-in problem)."""
    text = str(exc)
    if "not signed in" in text or "sign in" in text.lower():
        return False
    if isinstance(exc, TimeoutError):
        return True
    return isinstance(exc, RuntimeError) and text.startswith(("Claude stopped", "MiniMax Code stopped"))


# ---------------------------------------------------------------- progress and the task watchdog

_last_progress = [time.time()]
_abandoned: set[int] = set()
_tl = threading.local()


def touch() -> None:
    """Something visible happened (an event reached the bar): the running task is alive."""
    _last_progress[0] = time.time()


def last_progress() -> float:
    return _last_progress[0]


def abandon(thread_ident: int | None) -> None:
    """Events from this thread are dropped from now on (its task was written off and a new one may be running)."""
    if thread_ident:
        _abandoned.add(thread_ident)


def is_abandoned() -> bool:
    return threading.get_ident() in _abandoned


def note_exit() -> None:
    _tl.exited = True


def clear_exit() -> None:
    _tl.exited = False


def exit_was_sent() -> bool:
    return bool(getattr(_tl, "exited", False))


def human(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds} seconds" if seconds < 120 else f"{round(seconds / 60)} minutes"


class Watchdog:
    """Watches the running task. Two ways to be stuck: nothing reached the bar for stall_s, or the task has run longer
    than max_s. Either way it asks the task to stop (ending the model turn). If the task thread still has not finished
    grace_s later (it is blocked in something that cannot be interrupted), it is written off: force(task, message) tells
    the bar. The same grace applies to a Stop the user pressed that the task ignores."""

    def __init__(self, get_task, force, stall_s: float = 180, max_s: float = 1800, grace_s: float = 8,
                 clock=time.time, progress=last_progress, log_error=None) -> None:
        self.log_error = log_error
        self.get_task, self.force = get_task, force
        self.stall_s, self.max_s, self.grace_s = stall_s, max_s, grace_s
        self.clock, self.progress = clock, progress
        self.cur = None
        self.began = 0.0
        self.stop_at: float | None = None
        self.why = ""

    def check(self) -> str:
        """One look. Returns "" (fine), "stopping" (asked it to stop) or "forced" (wrote it off)."""
        t = self.get_task()
        now = self.clock()
        if t is None or not getattr(t, "_running", False):
            self.cur, self.stop_at = None, None
            return ""
        if t is not self.cur:
            self.cur, self.began, self.stop_at, self.why = t, now, None, ""
        if self.stop_at is None and not t.stopped:
            idle = now - max(self.progress(), self.began)
            if idle > self.stall_s:
                self.why = f"it made no progress for {human(idle)}"
            elif now - self.began > self.max_s:
                self.why = f"it ran for more than {human(self.max_s)}"
            else:
                return ""
            self.stop_at = now
            t.stop(f"Nimbus stopped the task: {self.why}")
            return "stopping"
        if self.stop_at is None:  # stopped by the user or Esc: start the grace clock now
            self.stop_at = now
            return ""
        if now - self.stop_at > self.grace_s:
            msg = t.why or f"Nimbus stopped the task: {self.why or 'it did not respond to Stop'}"
            if not self.why:
                msg = "The task did not respond to Stop and was abandoned."
            self.cur, self.stop_at = None, None
            self.force(t, msg)
            return "forced"
        return ""

    def run(self, every: float = 2.0) -> None:
        while True:
            time.sleep(every)
            try:
                self.check()
            except Exception:  # noqa: BLE001  (the watchdog itself must never die)
                if self.log_error:
                    self.log_error("watchdog", traceback.format_exc())

    def start(self) -> threading.Thread:
        th = threading.Thread(target=self.run, name="watchdog", daemon=True)
        th.start()
        return th


# ---------------------------------------------------------------- command loop supervisor

def supervise(fn, on_error, max_crashes: int = 8, window_s: float = 60, clock=time.time) -> bool:
    """Run fn (which reads commands until the bar closes). If it raises, report it and run it again, so one bad command
    does not end the daemon. More than max_crashes within window_s means something is badly wrong: give up (returns
    False) so the caller can exit and let the bar start a fresh daemon. Returns True when fn ended normally."""
    crashes: list[float] = []
    while True:
        try:
            fn()
            return True
        except Exception as e:  # noqa: BLE001
            now = clock()
            crashes = [t for t in crashes if now - t < window_s] + [now]
            on_error(e)
            if len(crashes) > max_crashes:
                return False
