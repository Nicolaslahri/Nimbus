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
import logging
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import premiere

log = logging.getLogger("nimbus.editing")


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
                 stopped: Callable | None = None, approved: bool = False, text: str = "", safety: bool = True):
        self.safety = safety    # False: groups skip the snapshot and timeline fingerprints (fake-bridge tests that count round trips)
        self._call = call or premiere.call
        self._explicit_call = call is not None
        self._bridge = None
        self.progress = progress or (lambda t: None)
        self.stopped = stopped or (lambda: False)
        self.approved = approved
        self.text = text
        self._timeline = None
        self._steps = 0         # changes made in the current group (see the `steps` property)
        self._tl_dirty = False  # a change happened since the cached timeline was read
        self._depth = 0         # nested group() depth; only the outermost group snapshots and records fingerprints
        self._inexact = False   # an estimate disagreed with the host's measured undoSteps inside the current group
        self.inverse = None     # set by a skill inside a group: the op's own way back, kept on its history entry (see undo.py)

    @property
    def steps(self) -> int:
        return self._steps

    @steps.setter
    def steps(self, v: int) -> None:
        if v > self._steps:
            self._tl_dirty = True       # skills that count `ctx.steps += n` themselves still invalidate the cached read
        self._steps = v

    # ---- the bridge
    @property
    def bridge(self):
        """The Bridge (editing.bridge.CepBridge, P08) when it can be built, else the plain premiere.call path.
        A Context built with an explicit `call` (tests, replays) always uses that call."""
        if self._bridge is None:
            b = None
            if not self._explicit_call:
                try:
                    from .bridge import CepBridge
                    b = CepBridge()
                except Exception:       # not built yet / different constructor: the current path still works
                    b = None
            self._bridge = b or _CallBridge(self._call)
        return self._bridge

    def pp(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        """One ExtendScript call. Raises SkillError with Premiere's own reason on failure."""
        if self.stopped():
            raise SkillError("stopped")
        try:
            return self.bridge.evaluate(fn, args or {}, timeout)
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
            self._tl_dirty = False
        return self._timeline

    def set_timeline(self, tl: dict) -> None:
        """Seed the per-request cache with a snapshot already fetched (e.g. inside a batch)."""
        self._timeline = tl
        self._tl_dirty = False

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

    def describe(self, target: dict) -> str:
        """A clip in words: 'A-cam at 00:12 on V1' (timecode on the sequence's frame grid; '+7f' when off a whole second)."""
        name = target.get("name") or "clip"
        out = f"{name} at {self.timecode(float(target.get('start', 0) or 0))}"
        t = target.get("track")
        if t is not None:
            kind = target.get("trackType") or "video"
            out += f" on {kind[0].upper()}{int(t) + 1}"
        return out

    def timecode(self, seconds: float) -> str:
        fps = self.fps
        total = self.frames(max(0.0, seconds))
        whole, fr = divmod(total, max(1, int(round(fps))))
        h, rem = divmod(whole, 3600)
        m, sec = divmod(rem, 60)
        base = f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
        return base + (f"+{fr}f" if fr else "")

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
    def group(self, label: str, snapshot: bool = True):
        """Changes inside count as one Nimbus operation for 'undo everything you just did'. The group is the unit of
        safety: on enter (outermost group only) editing.snapshot.ensure(ctx, label) takes a cheap, fingerprint-deduped
        snapshot when that module exists; on exit the history entry records the snapshot id and the timeline
        fingerprint before and after, so undo can tell when stepping Ctrl+Z would hit the user's own edits."""
        start = self.steps
        prev_inexact, self._inexact = self._inexact, False
        outer = self._depth == 0
        self._depth += 1
        sid = None
        if snapshot and outer and self.safety:
            sid = _ensure_snapshot(self, label)
        if sid is not None and self._timeline is None:
            self._timeline = _fresh_timeline(self)       # ensure() normally left it cached already
        fp_before = _fingerprint(self._timeline) if self._timeline is not None else None
        failed = True
        try:
            yield self
            failed = False
        finally:
            self._depth -= 1
            n = self.steps - start
            inexact = self._inexact
            self._inexact = prev_inexact or inexact
            tl = None
            if n:
                # the timeline as the group left it: the cached read when nothing changed since it (skills that verify
                # by reading back already paid for it), else one fresh read. Undo needs it to see the user's own edits.
                if self.safety:
                    tl = self._timeline if (self._timeline is not None and not self._tl_dirty) else _fresh_timeline(self)
                inverse = self.inverse if outer else None
                if sid is not None and outer and not failed and not inexact and _discard_snapshot(self, sid):
                    sid = None          # the op worked and counted its steps exactly: the safety copy is not left in the project
                HISTORY.push(label, n, snapshot_id=sid, fp_before=fp_before,
                             fp_after=_fingerprint(tl) if tl is not None else None, inexact=inexact, inverse=inverse)
            if outer:
                self.inverse = None
            if tl is not None:
                self._timeline = tl
            else:
                self.stale()

    def change(self, fn: str, args: dict | None = None, undo_steps=1, timeout: float = 30.0):
        """A call that changes the sequence: counted for undo. undo_steps is the caller's ESTIMATE of Premiere undo
        entries (int, callable(result) -> int, or None = "use what the host measured"). When the host result carries a
        `undoSteps` (the host's own count of the Premiere changes it made, not a reading of Premiere's undo stack, which has no API) it wins over the estimate, and a disagreement marks the group 'inexact' (undo then
        restores the group's snapshot instead of counting Ctrl+Z)."""
        r = self.pp(fn, args, timeout)
        measured = None
        if isinstance(r, dict) and r.get("undoSteps") is not None:
            try:
                measured = int(r["undoSteps"])
            except (TypeError, ValueError):
                measured = None
        if undo_steps is None:
            n = measured if measured is not None else 1
        else:
            est = int(undo_steps(r)) if callable(undo_steps) else int(undo_steps)
            n = est if (measured is None or est == 0) else measured   # undo_steps=0: the caller counts (ctx.steps += ...) or means "not an undo step"
            if est and measured is not None and measured != est:
                self._inexact = True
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


class _CallBridge:
    """The current path: one `call(fn, args, timeout=)` function (premiere.call, or a test fake)."""

    def __init__(self, call: Callable):
        self.call = call

    def evaluate(self, fn: str, args: dict | None = None, timeout: float = 30.0):
        return self.call(fn, args or {}, timeout=timeout)

    def batch(self, steps: list, stop_on_error: bool = True, timeout: float = 60.0):
        return self.evaluate("nimbusBatch", {"stepsJson": json.dumps([{"fn": f, "args": a or {}} for f, a in steps]),
                                             "stopOnError": bool(stop_on_error)}, timeout)

    def timeline(self):
        return self.evaluate("nimbusTimeline", {}, 20)


def _fingerprint(tl):
    try:
        from .undo import fingerprint
        return fingerprint(tl)
    except Exception:
        return None


def _fresh_timeline(ctx):
    """The timeline right now, or None (never fails the edit). Reads through the bridge directly, not ctx.pp, so a group
    that ends because the user pressed stop still records where it left the timeline."""
    try:
        tl = ctx.bridge.evaluate("nimbusTimeline", {}, 20)
    except Exception:
        return None
    ctx._timeline = tl
    ctx._tl_dirty = False
    return tl


def _ensure_snapshot(ctx, label: str):
    """editing.snapshot.ensure(ctx, label) when the module exists. Never fails the edit."""
    try:
        from . import snapshot
    except ImportError:
        return None
    try:
        return snapshot.ensure(ctx, label)
    except Exception as e:
        log.warning("snapshot before %r failed: %s", label, e)
        return None


def _discard_snapshot(ctx, sid) -> bool:
    """editing.snapshot.discard(ctx, id) when the module has it: delete the safety copy of an edit that succeeded, so
    'SNAP ...' sequences and the 'Nimbus Snapshots' bin do not pile up in the user's project. Never fails the edit."""
    try:
        from . import snapshot
        fn = getattr(snapshot, "discard", None)
        return bool(fn(ctx, sid)) if fn else False
    except Exception as e:  # noqa: BLE001
        log.warning("could not discard snapshot %s: %s", sid, e)
        return False


class Entry(tuple):
    """One history item. As a tuple it is the old (label, steps, time) so `for label, steps, ts in HISTORY.items`
    keeps working; indexes 3..5 and attributes give (snapshot_id, fingerprint_before, fingerprint_after) and
    `inexact` marks a group whose step estimate and host measurement disagreed. len() stays 3 on purpose."""

    def __new__(cls, label, steps, ts, snapshot_id=None, fp_before=None, fp_after=None, inexact=False, inverse=None):
        o = super().__new__(cls, (label, steps, ts))
        o.snapshot_id, o.fp_before, o.fp_after, o.inexact = snapshot_id, fp_before, fp_after, bool(inexact)
        o.inverse = inverse   # {"kind": ..., ...}: the op's own way back (speed, marker); None = Premiere's undo, `steps` times
        return o

    def __getitem__(self, i):
        if isinstance(i, int) and 3 <= i <= 5:
            return (self.snapshot_id, self.fp_before, self.fp_after)[i - 3]
        return tuple.__getitem__(self, i)

    def __getnewargs__(self):           # copy/pickle: tuple's default would call __new__ with one tuple argument
        return (self[0], self[1], self[2], self.snapshot_id, self.fp_before, self.fp_after, self.inexact, self.inverse)

    def as_tuple(self) -> tuple:
        return (self[0], self[1], self[2], self.snapshot_id, self.fp_before, self.fp_after)

    def with_steps(self, steps: int) -> "Entry":
        return Entry(self[0], steps, self[2], self.snapshot_id, self.fp_before, self.fp_after, self.inexact, self.inverse)


def entry_of(e) -> Entry:
    """Any history item (old 3-tuple, 6-tuple, Entry) as an Entry."""
    if isinstance(e, Entry):
        return e
    e = tuple(e)
    return Entry(e[0], e[1], e[2], *(e[3:6] if len(e) > 3 else ()), inverse=getattr(e, "inverse", None))


def history_path() -> str:
    """Where Nimbus's operation stack survives a daemon restart (the undo record). Under NIMBUS_DATA when that is set."""
    data = os.environ.get("NIMBUS_DATA", "").strip()
    if data:
        return os.path.join(os.path.abspath(os.path.expanduser(data)), "state", "premiere_ops.json")
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "nimbus", "premiere_ops.json")


def _entry_json(e: "Entry") -> dict:
    return {"label": e[0], "steps": e[1], "ts": e[2], "snapshot_id": e.snapshot_id, "fp_before": e.fp_before,
            "fp_after": e.fp_after, "inexact": e.inexact, "inverse": e.inverse}


def _entry_from_json(d: dict) -> "Entry":
    return Entry(str(d["label"]), int(d["steps"]), float(d["ts"]), d.get("snapshot_id"), d.get("fp_before"),
                 d.get("fp_after"), bool(d.get("inexact")), d.get("inverse"))


class _History:
    """Nimbus's own operations, newest last: Entry (label, Premiere undo steps, time) + snapshot id and fingerprints.
    The stack is saved to history_path() after every change and read back on first use, so 'undo that' still knows what
    Nimbus did after the daemon restarted."""

    def __init__(self, persist: bool = False):
        self._items: list[tuple] = []
        self._loaded = not persist
        self._persist = persist
        self.lock = threading.RLock()

    # -- the list
    @property
    def items(self) -> list[tuple]:
        with self.lock:
            self._load()
            return self._items

    @items.setter
    def items(self, v) -> None:
        with self.lock:
            self._loaded = True
            self._items = list(v)
            self._save()

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(history_path(), encoding="utf-8") as f:
                rows = json.load(f)
            # only ops with their own way back outlive the daemon: step counts belong to one Premiere session's undo stack
            self._items = [e for e in (_entry_from_json(r) for r in rows) if e.inverse][-50:]
        except (OSError, ValueError, KeyError, TypeError):
            self._items = []

    def _save(self) -> None:
        if not self._persist:
            return
        path = history_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump([_entry_json(entry_of(e)) for e in self._items], f, ensure_ascii=False)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError) as e:
            log.warning("could not save the undo record: %s", e)

    def push(self, label: str, steps: int, snapshot_id=None, fp_before=None, fp_after=None, inexact: bool = False,
             ts: float | None = None, inverse=None) -> None:
        with self.lock:
            self._load()
            e = Entry(label, steps, stamp() if ts is None else ts, snapshot_id, fp_before, fp_after, inexact, inverse)
            self._items = (self._items + [e])[-50:]
            self._save()

    def pop(self):
        with self.lock:
            self._load()
            out = self._items.pop() if self._items else None
            self._save()
            return out


HISTORY = _History(persist=True)


# ================================================================ running and discovery (used by nimbusd)

# Hooks called after a command/tool succeeded: hook(kind "command"|"tool", name, args, ctx, result). A failing hook is
# logged, never raised.
AFTER_RUN: list[Callable] = []


def _after_run(kind: str, name: str, args: dict, ctx: Context, result) -> None:
    for h in list(AFTER_RUN):
        try:
            h(kind, name, args, ctx, result)
        except Exception as e:
            log.warning("AFTER_RUN hook %r failed on %s %s: %s", getattr(h, "__name__", h), kind, name, e)


def run_command(cmd: Command, slots: dict, ctx: Context | None = None) -> str:
    ctx = ctx or Context()
    r = cmd.handler(ctx, **slots)
    out = str(r) if r is not None else "Done"
    _after_run("command", cmd.name, dict(slots or {}), ctx, out)
    return out


def run_tool(name: str, args: dict, ctx: Context | None = None):
    t = TOOLS.get(name)
    if not t:
        raise SkillError(f"no editing skill named {name!r}; look one up with premiere_find")
    ctx = ctx or Context()
    allowed = t.handler.__code__.co_varnames[1:t.handler.__code__.co_argcount]
    r = t.handler(ctx, **{k: v for k, v in (args or {}).items() if k in allowed})
    _after_run("tool", name, dict(args or {}), ctx, r)
    return r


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
