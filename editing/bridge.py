"""The thin layer between Nimbus's editing skills and the application's scripting host.

    from editing import bridge
    b = bridge.get()                      # CepBridge unless NIMBUS_PREMIERE_BRIDGE=uxp
    b.evaluate("nimbusTimeline", {})      # one ExtendScript call
    b.batch([("razorAllTracks", {...}), ...])   # many calls, one round trip (nimbusBatch)
    b.timeline()                          # the active sequence snapshot (nimbusTimeline)
    b.stats()                             # {"nimbusTimeline": {"count": 12, "p50": 41.2, "p95": 77.0, ...}}

Today only the CEP panel exists (premiere.call over a WebSocket, ExtendScript inside Premiere). UXP is the later
replacement for CEP: UxpBridge is the placeholder, so skills written against Bridge need no change when it lands.

Latency: every premiere.call and ping reports to premiere.ON_CALL; this module keeps the last 1000 timings per
function in memory, whichever way the call was made (ctx.pp, ctx.batch or the bridge directly).

Remote Premiere (premiere.HOST is not loopback): file paths in call arguments are translated with
premiere.map_path, which raises when no pair in ~/.nimbus/premiere.json covers a path, never guesses.
"""
from __future__ import annotations

import json
import os
import re
import threading
from collections import deque

import premiere
from .core import SkillError, command

KEEP = 1000  # timings kept per function

# Argument names that carry a file path. Only values that look like an absolute path are translated, so a bin
# path such as "Nimbus Snapshots/Clip" is never touched. UNVERIFIED: names of every host function's path argument;
# a path under a name not listed here reaches Premiere untranslated (the real-app smoke script reports it).
PATH_KEYS = frozenset({"lutPath", "mediaPath", "filePath", "outputPath", "outPath", "importPath", "projectPath",
                       "presetPath", "srtPath", "xmlPath", "folderPath", "inputPath", "destination", "paths",
                       "filePaths", "files", "path", "sourcePath", "templatePath", "outputDir", "aepPath", "dir", "extraDirs"})

# Arguments that carry JSON as a string (host functions take one string): decoded, translated inside, encoded again.
# Anything named *Json is tried the same way, so a spec such as {"outputDir": ...} inside "specJson" is covered.


# ================================================================ latency statistics

class Stats:
    """Per-function timings in milliseconds; thread-safe."""

    def __init__(self, keep: int = KEEP):
        self.keep = keep
        self._lock = threading.Lock()
        self._ms: dict[str, deque] = {}
        self._fail: dict[str, int] = {}

    def record(self, fn: str, seconds: float, ok: bool = True) -> None:
        with self._lock:
            self._ms.setdefault(fn, deque(maxlen=self.keep)).append(seconds * 1000.0)
            if not ok:
                self._fail[fn] = self._fail.get(fn, 0) + 1

    def reset(self) -> None:
        with self._lock:
            self._ms.clear()
            self._fail.clear()

    @staticmethod
    def percentile(values, q: float) -> float:
        """Nearest-rank percentile (q in 0..100) of a non-empty sequence."""
        ordered = sorted(values)
        rank = max(1, -(-len(ordered) * q // 100))  # ceil
        return ordered[int(rank) - 1]

    def snapshot(self) -> dict:
        with self._lock:
            rows = {fn: (list(v), self._fail.get(fn, 0)) for fn, v in self._ms.items() if v}
        return {fn: {"count": len(v), "failed": bad, "p50": round(self.percentile(v, 50), 2),
                     "p95": round(self.percentile(v, 95), 2), "last": round(v[-1], 2), "max": round(max(v), 2)}
                for fn, (v, bad) in rows.items()}


STATS = Stats()


def _observe(name: str, seconds: float, ok: bool) -> None:
    STATS.record(name, seconds, ok)


if _observe not in premiere.ON_CALL:
    premiere.ON_CALL.append(_observe)


# ================================================================ paths

def _absolute(value: str) -> bool:
    return value.startswith("/") or bool(re.match(r"^[A-Za-z]:[\\/]|^\\\\", value))


def _already_remote_style(value: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]|^\\\\", value))


def map_paths(value, key: str | None = None):
    """Translate file paths inside call arguments for a remote Premiere (see module docstring). Local: unchanged."""
    if not premiere.is_remote():
        return value
    if isinstance(value, dict):
        return {k: map_paths(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [map_paths(v, key) for v in value]
    if isinstance(value, str):
        if key and key.endswith("Json"):
            try:
                inner = json.loads(value)
            except ValueError:
                return value
            if isinstance(inner, (dict, list)):
                return json.dumps(map_paths(inner, "extraDirs" if key == "extraDirsJson" else None))
            return value
        if key in PATH_KEYS and _absolute(value):
            if _already_remote_style(value) and not premiere.WIN \
                    and premiere._swap_prefix(value, premiere.PATHS) is None:
                return value  # a Windows path on a non-Windows Nimbus is Premiere's own (it reported it): keep
            return premiere.map_path(value)
    return value


# ================================================================ bridges

class Bridge:
    """What a skill may ask of the application. Subclasses supply evaluate(); the rest is built on it."""

    name = "base"

    def evaluate(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        raise NotImplementedError

    def batch(self, steps: list, stop_on_error: bool = True, timeout: float = 60.0) -> list:
        """steps: [(fn, args), ...] in one round trip. Returns each step's data; a failed step raises SkillError
        when stop_on_error, otherwise its row {"ok": False, "error": ...} stands in for the data."""
        r = self.evaluate("nimbusBatch", {"stepsJson": json.dumps([{"fn": f, "args": a or {}} for f, a in steps]),
                                          "stopOnError": bool(stop_on_error)}, timeout=timeout)
        out = []
        for i, row in enumerate((r or {}).get("results", [])):
            if not row.get("ok") and stop_on_error:
                raise SkillError(f"step {i + 1} ({steps[i][0]}) failed: {row.get('error')}")
            out.append(row.get("data") if row.get("ok") else row)
        return out

    def timeline(self, timeout: float = 20.0) -> dict:
        return self.evaluate("nimbusTimeline", {}, timeout=timeout)

    def stats(self) -> dict:
        return STATS.snapshot()

    def describe(self) -> dict:
        return {"bridge": self.name}


class CepBridge(Bridge):
    """The CEP panel inside Premiere, over premiere.call (WebSocket on premiere.HOST:PORT)."""

    name = "cep"

    def evaluate(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        try:
            return premiere.call(fn, map_paths(args or {}), timeout=timeout)
        except premiere.PremiereError as e:
            raise SkillError(str(e)) from e

    def describe(self) -> dict:
        return {"bridge": self.name, "host": premiere.HOST, "port": premiere.PORT, "remote": premiere.is_remote()}


class UxpBridge(Bridge):
    """Placeholder for the UXP plugin that will replace the CEP panel."""

    name = "uxp"
    MESSAGE = "the UXP bridge is not built yet"

    def evaluate(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        raise SkillError(self.MESSAGE)

    def batch(self, steps: list, stop_on_error: bool = True, timeout: float = 60.0) -> list:
        raise SkillError(self.MESSAGE)

    def timeline(self, timeout: float = 20.0) -> dict:
        raise SkillError(self.MESSAGE)


BRIDGES = {"cep": CepBridge, "uxp": UxpBridge}
_instances: dict[str, Bridge] = {}


def get(name: str | None = None) -> Bridge:
    """The bridge named by NIMBUS_PREMIERE_BRIDGE (default cep), or by `name`."""
    key = (name or os.environ.get("NIMBUS_PREMIERE_BRIDGE") or "cep").strip().lower()
    if key not in BRIDGES:
        raise SkillError(f"unknown Premiere bridge {key!r}; use one of: {', '.join(sorted(BRIDGES))}")
    if key not in _instances:
        _instances[key] = BRIDGES[key]()
    return _instances[key]


# ================================================================ "premiere connection"

def connection_report(ping=None, bridge: Bridge | None = None) -> str:
    """One plain sentence: where Premiere is, which bridge, how fast it answers."""
    b = bridge or get()
    where = premiere.address()
    place = f"on {premiere.HOST}" if premiere.is_remote() else "on this machine"
    if isinstance(b, UxpBridge):
        return f"Premiere {place} ({where}), bridge uxp: {UxpBridge.MESSAGE}"
    try:
        ms = (ping or premiere.ping_ms)()
    except premiere.PremiereError as e:
        return str(e)
    except Exception:  # noqa: BLE001
        return f"Premiere panel at {where} did not answer"
    row = STATS.snapshot().get("ping")
    spread = f", p50 {row['p50']:.0f} ms, p95 {row['p95']:.0f} ms over {row['count']}" if row and row["count"] > 2 else ""
    return f"Premiere {place} ({where}), bridge {b.name}, last answer {ms:.0f} ms{spread}"


@command("premiere_connection",
         r"premiere (?:connection|host|bridge)(?: info)?",
         r"where(?: is|'s) (?:adobe )?premiere(?: pro)?(?: running)?",
         r"which (?:machine|computer|pc) is premiere (?:on|running on)",
         examples=["premiere connection", "where is premiere", "which machine is premiere on"])
def premiere_connection(ctx):
    return connection_report()
