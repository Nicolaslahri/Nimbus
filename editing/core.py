"""The contract every Premiere editing skill builds on.

A skill is one module in editing/ (e.g. editing/fades.py). It registers:

  @command("fade_out", r"fade (?:this|it) out(?: over (?P<secs>{num}) seconds?)?", examples=["fade this out"])
  def fade_out(ctx, secs=None): ...        # instant: no AI. Returns what to tell the user (str).

  @tool("fade", "Fade clips in or out (video opacity and/or audio).", {"edge": "in|out|both", "seconds": "number"})
  def fade_tool(ctx, edge="out", seconds=1.0): ...   # the AI calls it: {"do":"premiere_skill","name":"fade","args":{...}}

Rules for skills
- Talk to Premiere only through ctx.pp(fn, args) (one bridge call) or ctx.batch(steps) (many calls, one round trip).
  fn is an ExtendScript function: one of the 1,061 in premiere.jsx (integrations/premiere/catalog.json) or one the
  skill adds in integrations/premiere/panel/src/host/nimbus/<skill>.jsx (ES3 ExtendScript; name it nimbus<Skill>...).
- Read the timeline with ctx.timeline() (cached for this request), never by guessing indexes.
- Anything that changes the sequence: wrap it in `with ctx.group("Fade out"):` so "undo everything you just did"
  can take it back, then verify (read back) and say what really happened. Never claim an unverified change.
- Destructive steps over many clips: work on a duplicate sequence (ctx.pp("duplicateSequence", ...)) or ask first
  (raise NeedsApproval with a summary; the UI asks the user and the call is repeated with approved=True).
- Raise SkillError("plain reason") for user-facing failures. Keep handlers fast: simple commands target <150 ms of
  our own work (Premiere's processing excluded).
- Frame-exact math lives here (frames(), snap()); never round times by hand.
"""
from __future__ import annotations

import contextlib
import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import premiere


class SkillError(Exception):
    """A user-facing reason a skill could not do what was asked."""


class NeedsApproval(Exception):
    """The skill wants a yes before changing things. summary: what will happen (shown to the user)."""

    def __init__(self, summary: str, details: list[str] | None = None):
        super().__init__(summary)
        self.summary, self.details = summary, details or []


# ================================================================ registry

NUM = r"(?:\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|half|quarter)"
TRACK = r"(?:[va]\s*\d+|(?:video|audio) (?:track )?\d+|track \d+)"


class Command:
    """patterns compile lazily (compiling ~700 regexes at import cost ~200 ms); precompile() warms them in a thread."""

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


def _compile(p: str) -> re.Pattern:
    return re.compile("^(?:" + p.replace("{num}", NUM).replace("{track}", TRACK) + ")$", re.I)


def command(name: str, *patterns: str, examples: list[str] | None = None, priority: int = 0):
    """Register an instant command. patterns are full-match regexes on normalized text (see normalize());
    {num} and {track} expand to number and track phrases. Named groups become handler keyword arguments."""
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


_FILLER = re.compile(r"^(?:(?:hey )?nimbus,? |please |can you |could you |would you |go ahead and |just |now )+")


def normalize(text: str) -> str:
    t = re.sub(r"\s+", " ", text.strip().lower()).rstrip(".!?").strip()
    t = _FILLER.sub("", t)
    return t.replace("’", "'")


def precompile() -> None:
    """Compile every command pattern (idempotent). editing/__init__ runs this in a background thread."""
    for c in list(COMMANDS):
        c.patterns  # noqa: B018


def match(text: str) -> tuple[Command, dict] | None:
    t = normalize(text)
    for c in COMMANDS:
        for rx in c.patterns:
            m = rx.match(t)
            if m:
                return c, {k: v for k, v in m.groupdict().items() if v is not None}
    return None


# ================================================================ numbers, tracks, time

_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30,
          "half": 0.5, "quarter": 0.25, "twice": 2, "double": 2}


def num(v, default: float | None = None) -> float | None:
    """'2', '2.5', 'two', 'half' -> number."""
    if v is None or v == "":
        return default
    v = str(v).strip().lower()
    if v in _WORDS:
        return float(_WORDS[v])
    try:
        return float(v)
    except ValueError:
        return default


def track(v: str | None) -> tuple[str, int] | None:
    """'v2', 'V 2', 'video track 2', 'audio 1', 'a1' -> ('video', 1) zero-based; 'track 2' -> ('video', 1)."""
    if not v:
        return None
    m = re.fullmatch(r"\s*([va])\s*(\d+)\s*", v, re.I) or re.fullmatch(r"\s*(video|audio)(?: track)? (\d+)\s*", v, re.I) \
        or re.fullmatch(r"\s*track (\d+)\s*", v, re.I)
    if not m:
        return None
    if len(m.groups()) == 1:
        return "video", int(m.group(1)) - 1
    kind = "video" if m.group(1).lower().startswith("v") else "audio"
    return kind, int(m.group(2)) - 1


# ================================================================ the context a handler gets

class Context:
    """One request's view of Premiere. Handlers get one; tests build one with editing.testing.FakePremiere."""

    def __init__(self, call: Callable | None = None, progress: Callable | None = None,
                 stopped: Callable | None = None, approved: bool = False, text: str = ""):
        self._call = call or premiere.call
        self.progress = progress or (lambda t: None)
        self.stopped = stopped or (lambda: False)
        self.approved = approved
        self.text = text
        self._timeline = None
        self.steps = 0          # changes made in the current group

    # ---- the bridge
    def pp(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        """One ExtendScript call. Raises SkillError with Premiere's own reason on failure."""
        if self.stopped():
            raise SkillError("stopped")
        try:
            return self._call(fn, args or {}, timeout=timeout)
        except premiere.PremiereError as e:
            raise SkillError(str(e)) from e

    def batch(self, steps: list[tuple[str, dict]], stop_on_error: bool = True, timeout: float = 60.0) -> list:
        """Several calls in one bridge round trip (nimbusBatch in host/nimbus/00_core.jsx). Returns each result."""
        r = self.pp("nimbusBatch", {"stepsJson": json.dumps([{"fn": f, "args": a or {}} for f, a in steps]),
                                    "stopOnError": bool(stop_on_error)}, timeout=timeout)
        out = []
        for i, row in enumerate(r.get("results", [])):
            if not row.get("ok") and stop_on_error:
                raise SkillError(f"step {i + 1} ({steps[i][0]}) failed: {row.get('error')}")
            out.append(row.get("data") if row.get("ok") else row)
        return out

    # ---- reading
    def timeline(self, fresh: bool = False) -> dict:
        """The active sequence: {name, fps, seconds, playhead, inPoint, outPoint, tracks:{video:[...], audio:[...]}}
        where each track is {index, name, locked, muted, targeted, clips:[{index, name, start, end, inPoint,
        outPoint, selected, enabled, mediaPath, nodeId, speed}]}. Cached for this request; edits mark it stale."""
        if self._timeline is None or fresh:
            self._timeline = self.pp("nimbusTimeline", {}, timeout=20)
        return self._timeline

    def set_timeline(self, tl: dict) -> None:
        """Seed the per-request cache with a snapshot already fetched (e.g. inside a batch)."""
        self._timeline = tl

    def stale(self) -> None:
        self._timeline = None

    def playhead(self) -> float:
        return float(self.pp("getPlayheadPosition")["seconds"])

    def selected(self, kind: str = "video") -> list[dict]:
        return [dict(c, track=t["index"], trackType=kind) for t in self.timeline()["tracks"][kind] for c in t["clips"] if c.get("selected")]

    def clip_at(self, seconds: float, kind: str = "video", track_index: int | None = None) -> dict | None:
        """The topmost enabled clip under a time (or on one track)."""
        tracks = self.timeline()["tracks"][kind]
        order = reversed(tracks) if kind == "video" else tracks
        for t in order:
            if track_index is not None and t["index"] != track_index:
                continue
            for c in t["clips"]:
                if c["start"] - 1e-6 <= seconds < c["end"] - 1e-6:
                    return dict(c, track=t["index"], trackType=kind)
        return None

    def targets(self, kind: str = "video") -> list[dict]:
        """What 'this' means: the selected clips, else the clip under the playhead. Raises when there is neither."""
        sel = self.selected(kind)
        if sel:
            return sel
        c = self.clip_at(self.playhead(), kind)
        if not c:
            raise SkillError("select a clip or put the playhead over one")
        return [c]

    # ---- frames
    @property
    def fps(self) -> float:
        return float(self.timeline().get("fps") or 30)

    def frames(self, seconds: float) -> int:
        return int(round(seconds * self.fps))

    def snap(self, seconds: float) -> float:
        """A time on the sequence's frame grid."""
        return self.frames(seconds) / self.fps

    # ---- changes
    @contextlib.contextmanager
    def group(self, label: str):
        """Changes inside count as one Nimbus operation for 'undo everything you just did'."""
        start = self.steps
        try:
            yield self
        finally:
            n = self.steps - start
            if n:
                HISTORY.push(label, n)
            self.stale()

    def change(self, fn: str, args: dict | None = None, undo_steps=1, timeout: float = 30.0):
        """A call that changes the sequence: counted for undo (undo_steps = Premiere undo entries it makes).
        undo_steps may be None (count the result's `undoSteps`, else 1) or a callable(result) -> int."""
        r = self.pp(fn, args, timeout)
        if undo_steps is None:
            n = int(r.get("undoSteps", 1)) if isinstance(r, dict) else 1
        elif callable(undo_steps):
            n = int(undo_steps(r))
        else:
            n = int(undo_steps)
        self.steps += n
        self.stale()
        return r


_STAMP_LOCK = threading.Lock()
_STAMP_LAST = 0.0


def stamp() -> float:
    """time.time() that never repeats or goes backwards. Windows' clock ticks every 15.6 ms, so two changes made in
    the same tick shared a timestamp and "was there a newer change than X" (editing.undo) compared equal (winfix-r5)."""
    global _STAMP_LAST
    with _STAMP_LOCK:
        t = time.time()
        if t <= _STAMP_LAST:
            t = _STAMP_LAST + 1e-6
        _STAMP_LAST = t
        return t


class _History:
    """Nimbus's own operations, newest last: (label, Premiere undo steps, time)."""

    def __init__(self):
        self.items: list[tuple[str, int, float]] = []
        self.lock = threading.Lock()

    def push(self, label: str, steps: int) -> None:
        with self.lock:
            self.items = (self.items + [(label, steps, stamp())])[-50:]

    def pop(self):
        with self.lock:
            return self.items.pop() if self.items else None


HISTORY = _History()


# ================================================================ running and discovery (used by nimbusd)

def run_command(cmd: Command, slots: dict, ctx: Context | None = None) -> str:
    ctx = ctx or Context()
    r = cmd.handler(ctx, **slots)
    return str(r) if r is not None else "Done"


def run_tool(name: str, args: dict, ctx: Context | None = None):
    t = TOOLS.get(name)
    if not t:
        raise SkillError(f"no editing skill named {name!r}; look one up with premiere_find")
    ctx = ctx or Context()
    allowed = t.handler.__code__.co_varnames[1:t.handler.__code__.co_argcount]
    return t.handler(ctx, **{k: v for k, v in (args or {}).items() if k in allowed})


def _words(s: str) -> list[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return [w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in ("the", "a", "an", "to", "of", "and", "or", "this", "it")]


_INDEX: dict = {"key": None}


def _index():
    """The search index over the skills, built once (it was rebuilt on every turn); rebuilt if the registry changes."""
    key = tuple(TOOLS)
    if _INDEX["key"] != key:
        docs = [(t, _words(" ".join([t.name, t.description, " ".join(t.params), " ".join(t.keywords)]))) for t in TOOLS.values()]
        df: dict[str, int] = {}
        for _, d in docs:
            for w in set(d):
                df[w] = df.get(w, 0) + 1
        _INDEX.update(key=key, val=(docs, sum(len(d) for _, d in docs) / len(docs) if docs else 0.0, df))
    return _INDEX["val"]


def find_tools(query: str, limit: int = 8) -> list[dict]:
    """BM25 over the skills' names, descriptions, params and keywords: the few the AI needs for this request."""
    docs, avg, df = _index()
    if not docs:
        return []
    q = _words(query)
    n = len(docs)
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


GUIDE = """Editing skills (tested multi-step operations; prefer them to raw functions):
  {"do":"premiere_skill","name":"<skill>","args":{...}}   the result comes back next turn
The skills that fit this request are listed under "skills"; others: {"do":"premiere_find","query":"words"}."""
