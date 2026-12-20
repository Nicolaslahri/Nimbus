"""Speed helpers for the Claude CLI brain (nimbusd.Brain): the fastest launch flags and environment, the rules for
when a finished Claude process may serve the next task, and a small latency log.

Kept apart from nimbusd.py so the policy is testable without a real `claude`."""
from __future__ import annotations

import hashlib
import os
import threading
import time

# A finished process is handed to the next task only while its conversation is short: every earlier screenshot stays
# in a process's history and is sent (cached) with each request.
MAX_REUSE_ASKS = 4         # model turns (incl. the warm-up) one process serves before it is retired (history grows: +70% first-turn latency by 14)
MAX_AGE = 30 * 60          # seconds
IDLE_RETIRE = 15 * 60      # an unused spare process is ended after this long (memory); the next activity re-arms it

# Marks the start of a reused process's next task, so nothing of the finished one leaks in.
RESET_NOTE = {"new_task": True, "note": (
    "A NEW task starts with this message. Everything before it belonged to finished tasks: their screens, windows, "
    "plans and 'done' states are history. Use only this message's screenshot, windows and task.")}

# Telemetry, update checks and error reporting only add network chatter at start-up.
FAST_ENV = {"MAX_THINKING_TOKENS": "0", "DISABLE_AUTOUPDATER": "1", "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1"}


def child_env(base: dict | None = None) -> dict:
    return {**(os.environ if base is None else base), **FAST_ENV}


def launch_args(model: str, system: str, env: dict | None = None, bare: bool = True) -> list[str]:
    """Everything after the executable. Nothing but the model: no tools, MCP servers, skills, hooks or thinking.
    --bare (skips hooks, plugin sync, auto-memory, keychain reads and other start-up work) is used only with an API
    key: it never reads the plan's sign-in."""
    env = os.environ if env is None else env
    args = ["-p", "--model", model, "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages", "--no-session-persistence",
            "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands",
            "--setting-sources", "", "--settings", '{"alwaysThinkingEnabled":false}']
    if bare and env.get("ANTHROPIC_API_KEY"):
        args.append("--bare")
    return args + ["--system-prompt", system]


def system_key(system: str) -> str:
    return hashlib.sha1(system.encode("utf-8", "replace")).hexdigest()[:12]


def reusable(*, alive: bool, dirty: bool, closed: bool, asks: int, born: float, model: str, want_model: str,
             skey: str, want_skey: str, now: float | None = None) -> bool:
    """May this finished process serve the next task? Only a healthy, young one on the same model and system prompt."""
    now = time.time() if now is None else now
    return (alive and not dirty and not closed and model == want_model and skey == want_skey
            and asks < MAX_REUSE_ASKS and now - born < MAX_AGE)


class Stats:
    """Ring of recent latencies in ms, by kind: 'spawn' (start to first output), 'warm', 'turn', 'take' (what the
    task waited to get a brain)."""

    def __init__(self, keep: int = 60) -> None:
        self.keep, self.lock, self.data = keep, threading.Lock(), {}

    def add(self, kind: str, ms: float) -> None:
        with self.lock:
            xs = self.data.setdefault(kind, [])
            xs.append(round(ms))
            del xs[:-self.keep]

    def summary(self) -> dict:
        with self.lock:
            out = {}
            for k, xs in self.data.items():
                s = sorted(xs)
                out[k] = {"n": len(s), "median_ms": s[len(s) // 2], "max_ms": s[-1], "last_ms": xs[-1]}
            return out


STATS = Stats()
