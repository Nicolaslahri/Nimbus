"""The contract every After Effects skill builds on (same shape as editing/core.py, its OWN registries).

  @command("what_comp", r"what comp is this", examples=["what comp is this"])
  def what_comp(ctx): ...                  # instant: no AI. Returns what to tell the user (str).

  @tool("ae_state", "Read the open comp.", {"what": "comp|selection|layers"})
  def state_tool(ctx, what="comp"): ...    # the AI calls it: {"do":"ae_skill","name":"ae_state","args":{...}}

Rules: talk to After Effects only through ctx.ae(fn, args) or ctx.batch(steps) (host functions in
integrations/aftereffects/panel/src/host/nimbus/<skill>.jsx, every mutation inside _aeGroup so one call is one
AE undo entry); read state with ctx.snapshot(); raise SkillError for user-facing failures.
"""
from __future__ import annotations

import contextlib
import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, NamedTuple

from editing.core import NUM, NeedsApproval, SkillError, normalize, num  # noqa: F401  (re-exported)

# ================================================================ registry

LAYER = r"(?:layer \d+|(?:the )?[a-z0-9][\w'\-]*(?: [\w'\-]+){0,3}?)"
TIME = (r"(?:\d+:\d{2}(?::\d{2}(?:[:;]\d{2})?)?|\d+(?:\.\d+)?(?: ?(?:ms|s|secs?|seconds?|f|frames?))?"
        r"|(?:the )?(?:start|end|beginning))")

_EXPAND = (("{num}", NUM), ("{layer}", LAYER), ("{time}", TIME))


class Command:
    """patterns compile lazily; precompile() warms them in a thread."""

    def __init__(self, name: str, sources: list[str], handler: Callable, examples: list[str], module: str,
                 priority: int = 0):
        self.name, self.sources, self.handler, self.examples = name, list(sources), handler, examples
        self.module, self.priority = module, priority
        self._patterns: list[re.Pattern] | None = None

    @property
    def patterns(self) -> list[re.Pattern]:
        p = self._patterns
        if p is None:
            p = self._patterns = [_compile(x) for x in self.sources]
        return p

    def __repr__(self):
        return f"Command({self.name!r}, {self.module})"


@dataclass
class Tool:
    name: str
    description: str
    params: dict
    handler: Callable
    module: str
    keywords: list[str] = field(default_factory=list)


COMMANDS: list[Command] = []
TOOLS: dict[str, Tool] = {}
REWRITERS: list[Callable[[str], str]] = []                 # str -> str, applied in order by match() after normalize()
AFTER_RUN: list[Callable] = []                             # (kind, name, args, ctx, result); kind is "command" | "tool"


def _compile(p: str) -> re.Pattern:
    for k, v in _EXPAND:
        p = p.replace(k, v)
    return re.compile("^(?:" + p + ")$", re.I)


def command(name: str, *patterns: str, examples: list[str] | None = None, priority: int = 0):
    """Register an instant command. patterns are full-match regexes on normalized text; {num}, {layer} and {time}
    expand to number, layer and time phrases. Named groups become handler keyword arguments."""
    def wrap(fn):
        COMMANDS.append(Command(name, list(patterns), fn, list(examples or []), fn.__module__, priority))
        COMMANDS.sort(key=lambda c: -c.priority)
        return fn
    return wrap


def tool(name: str, description: str, params: dict | None = None, keywords: list[str] | None = None):
    """Register a tool the AI can call. params: {arg: "type or choices, meaning"}."""
    def wrap(fn):
        if name in TOOLS:
            raise ValueError(f"tool {name!r} registered twice ({TOOLS[name].module}, {fn.__module__})")
        TOOLS[name] = Tool(name, description, dict(params or {}), fn, fn.__module__, list(keywords or []))
        return fn
    return wrap


def precompile() -> None:
    for c in list(COMMANDS):
        c.patterns  # noqa: B018


def match(text: str) -> tuple[Command, dict] | None:
    t = normalize(text)
    for rw in list(REWRITERS):
        t = rw(t)
    for c in COMMANDS:
        for rx in c.patterns:
            m = rx.match(t)
            if m:
                return c, {k: v for k, v in m.groupdict().items() if v is not None}
    return None


# ================================================================ time

def parse_time(text, fps: float = 30.0) -> float | None:
    """'1.5', '2s', '500ms', '12f', '1:30', '0:01:30', '1:02:03:12' (h:m:s:frames) -> seconds. None if not a time."""
    if text is None:
        return None
    t = str(text).strip().lower()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(ms|s|secs?|seconds?|f|frames?)?", t)
    if m:
        v, u = float(m.group(1)), m.group(2) or "s"
        return v / 1000 if u == "ms" else v / fps if u.startswith("f") else v
    m = re.fullmatch(r"(\d+):(\d{2})(?::(\d{2}))?(?:[:;](\d{2}))?", t)
    if m:
        a, b, c, d = (int(x) if x is not None else None for x in m.groups())
        if c is None:
            return a * 60 + b
        if d is None:
            return a * 3600 + b * 60 + c
        return a * 3600 + b * 60 + c + d / fps
    return None


def fmt_secs(s: float) -> str:
    s = float(s)
    return f"{s:.2f}".rstrip("0").rstrip(".") + " s"


# ================================================================ the context a handler gets

class Context:
    """One request's view of After Effects. Handlers get one; tests build one with a fake call."""

    def __init__(self, call: Callable | None = None, progress: Callable | None = None,
                 stopped: Callable | None = None, approved: bool = False, text: str = ""):
        self._call = call
        self.progress = progress or (lambda t: None)
        self.stopped = stopped or (lambda: False)
        self.approved = approved
        self.text = text
        self._snap: dict | None = None
        self._snap_light = False
        self.steps = 0          # undo entries made in the current group
        self._calls = 0

    # ---- the bridge
    def ae(self, fn: str, args: dict | None = None, timeout: float = 30.0, *, read: bool = False):
        """One ExtendScript call. Raises SkillError with After Effects' own reason on failure. read=True marks a call
        that makes no undo entry (snapshots), so a group around reads never records a phantom Nimbus operation."""
        if self.stopped():
            raise SkillError("stopped")
        if not read:
            self._calls += 1
        if self._call is not None:
            try:
                return self._call(fn, args or {}, timeout=timeout)
            except SkillError:
                raise
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "AEError":
                    raise SkillError(str(e)) from e
                raise
        import aftereffects                                 # lazy: tests need no socket
        try:
            return aftereffects.call(fn, args or {}, timeout, stopped=self.stopped)
        except aftereffects.AEError as e:
            raise SkillError(str(e)) from e

    def batch(self, steps: list[tuple[str, dict]], stop_on_error: bool = True, timeout: float = 60.0) -> list:
        """Several calls in one round trip (aeBatch in host/nimbus/00_core.jsx). Returns each result's data."""
        r = self.ae("aeBatch", {"stepsJson": json.dumps([{"fn": f, "args": a or {}} for f, a in steps]),
                                "stopOnError": bool(stop_on_error)}, timeout=timeout)
        out = []
        for i, row in enumerate(r.get("results", [])):
            if not row.get("ok") and stop_on_error:
                raise SkillError(f"step {i + 1} ({steps[i][0]}) failed: {row.get('error')}")
            out.append(row.get("data") if row.get("ok") else row)
        return out

    # ---- reading
    def snapshot(self, fresh: bool = False, light: bool = False) -> dict:
        """aeSnapshot (see host/nimbus/state.jsx), cached for this request; changes mark it stale. A cached full
        snapshot satisfies a light request, not the other way round."""
        if self._snap is None or fresh or (self._snap_light and not light):
            self._snap = self.ae("aeSnapshot", {"optionsJson": json.dumps({"light": bool(light)})}, timeout=20, read=True)
            self._snap_light = bool(light)
        return self._snap

    def set_snapshot(self, snap: dict, light: bool = False) -> None:
        self._snap, self._snap_light = snap, light

    def stale(self) -> None:
        self._snap = None

    def comp(self) -> dict:
        c = self.snapshot().get("comp")
        if not c:
            raise SkillError("open a composition first")
        return c

    # ---- frames
    @property
    def fps(self) -> float:
        c = self.snapshot().get("comp") or {}
        return float(c.get("fps") or c.get("frameRate") or 30)

    def frames(self, seconds: float) -> int:
        return int(round(seconds * self.fps))

    def snap(self, seconds: float) -> float:
        """A time on the comp's frame grid."""
        return self.frames(seconds) / self.fps

    # ---- changes
    @contextlib.contextmanager
    def group(self, label: str):
        """Changes inside count as one Nimbus operation for 'undo that'. Host skills wrap their work in _aeGroup, so a
        group of one call is exactly one AE undo entry; change() counts the entries of multi-call groups."""
        start, calls = self.steps, self._calls
        try:
            yield self
        finally:
            n = self.steps - start
            if n <= 0 and self._calls > calls:
                n = 1
            if n > 0:
                HISTORY.push(label, n)
            self.stale()

    def change(self, fn: str, args: dict | None = None, undo_steps=1, timeout: float = 30.0):
        """A call that changes the comp: counted for undo (undo_steps = AE undo entries it makes). undo_steps may be
        None (count the result's `undoSteps`, else 1) or a callable(result) -> int."""
        r = self.ae(fn, args, timeout)
        if undo_steps is None:
            n = int(r.get("undoSteps", 1)) if isinstance(r, dict) else 1
        elif callable(undo_steps):
            n = int(undo_steps(r))
        else:
            n = int(undo_steps)
        self.steps += n
        self.stale()
        return r


class HistoryEntry(NamedTuple):
    label: str
    time: float
    steps: int


class _History:
    """Nimbus's own operations, newest last: (label, time, AE undo entries)."""

    def __init__(self):
        self.items: list[HistoryEntry] = []
        self.lock = threading.Lock()

    def push(self, label: str, steps: int = 1) -> None:
        with self.lock:
            self.items = (self.items + [HistoryEntry(label, time.time(), steps)])[-50:]

    def pop(self):
        with self.lock:
            return self.items.pop() if self.items else None


HISTORY = _History()


# ================================================================ running and discovery

def _after(kind: str, name: str, args: dict, ctx: Context, result) -> None:
    for h in list(AFTER_RUN):
        try:
            h(kind, name, args, ctx, result)
        except Exception:  # noqa: BLE001  a hook must never break the skill
            pass


def run_command(cmd: Command, slots: dict, ctx: Context | None = None) -> str:
    ctx = ctx or Context()
    r = cmd.handler(ctx, **slots)
    out = str(r) if r is not None else "Done"
    _after("command", cmd.name, slots, ctx, out)
    return out


def run_tool(name: str, args: dict, ctx: Context | None = None):
    t = TOOLS.get(name)
    if not t:
        raise SkillError(f"no After Effects skill named {name!r}; look one up with ae_find")
    ctx = ctx or Context()
    allowed = t.handler.__code__.co_varnames[1:t.handler.__code__.co_argcount]
    kw = {k: v for k, v in (args or {}).items() if k in allowed}
    r = t.handler(ctx, **kw)
    _after("tool", name, kw, ctx, r)
    return r


def _words(s: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in ("the", "a", "an", "to", "of", "and", "or", "this", "it")]


def find_tools(query: str, limit: int = 8) -> list[dict]:
    """BM25 over the skills' names, descriptions, params and keywords."""
    docs = [(t, _words(" ".join([t.name, t.description, " ".join(t.params), " ".join(t.keywords)]))) for t in TOOLS.values()]
    if not docs:
        return []
    q = _words(query)
    n = len(docs)
    avg = sum(len(d) for _, d in docs) / n or 1
    df: dict[str, int] = {}
    for _, d in docs:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    scored = []
    for t, d in docs:
        s = 0.0
        for w in q:
            f = d.count(w)
            if f:
                idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(d) / avg))
        if s > 0:
            scored.append((s, t))
    scored.sort(key=lambda x: -x[0])
    return [{"name": t.name, "does": t.description, "args": t.params} for _, t in scored[:limit]]


GUIDE = """After Effects skills (tested multi-step operations; prefer them to raw functions):
  {"do":"ae_skill","name":"<skill>","args":{...}}   the result comes back next turn
The skills that fit this request are listed under "skills"; others: {"do":"ae_find","query":"words"}."""
