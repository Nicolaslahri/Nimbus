"""Nimbus learning core: types, SQLite store, module registry + event bus, and the Learner facade.

Everything else under learning/ is a module that imports ONLY from this file (plus stdlib), exposes
`register(L)`, and talks to other modules through `L.service(name)` (a pass-through stub when that module is
absent) and `L.on(event, fn)` / `L.emit(event, **payload)`. nimbusd never imports modules, only calls the facade
through learning_hooks.py, inside try/except.

SERVICE CONVENTIONS (what the facade calls; every method is optional, a missing one is skipped):
  policy.allow(ctx, draft)            -> None|True pass; False|str reject (str = reason)
  sanitize.validate(ctx, draft)       -> Draft (cleaned) | None (unchanged); raise ValueError to reject
  secrets_guard.scan(text)            -> list of findings; non-empty rejects (core also has a built-in scan)
  injection_guard.scan(ctx, draft)    -> None pass | str reason (quarantine)
  risk.classify(ctx, draft)           -> Risk;  risk.classify_action(action) -> Risk;  risk.gate(ctx, action, replayed)
                                         -> 'allow'|'confirm'|'block'
  provenance.decide(ctx, draft, trust, grounded) -> Status (target status)
  retrieval.neighbours(draft, k)      -> list[Item]
  conflict.resolve(ctx, draft, neighbours) -> Verdict | None
  teach_parser/corrections/control_cmds.handle(ctx) -> Handled | None   (tried in that order by intercept)
  confidence.compute(item, now)       -> float
"""
from __future__ import annotations

import builtins
import collections
import contextlib
import copy
import functools
import dataclasses
import difflib
import enum
import json
import logging
import os
import random
import re
import shutil
import sqlite3
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

log = logging.getLogger("nimbus.learning")
SCHEMA_VERSION = 1
EPISODE_CAP = 300
EVIDENCE_KEEP = 200          # evidence rows kept per item
CHANGELOG_KEEP = 2000        # undo history kept (rows); older rows are pruned
QUARANTINE_CAP = 200         # pending review items kept; the oldest are dropped
CANDIDATE_CAP = 300          # unproven model-written candidates kept; the oldest unused one makes room
ITEM_CAP = 20000             # live + candidate items in total
_INDEXED = ("rule", "skill", "concept")
SNAPSHOTS_KEPT = 7


# ================================================================ enums and value types
class Trust(enum.IntEnum):
    EXTERNAL = 0
    MODEL_OBS = 1
    USER_CONFIRMED = 2
    USER_DEMO = 3
    USER_VOICE = 4


class Kind(str, enum.Enum):
    fact = "fact"
    rule = "rule"
    skill = "skill"
    lesson = "lesson"
    concept = "concept"
    note = "note"


class Status(str, enum.Enum):
    quarantine = "quarantine"
    candidate = "candidate"
    probation = "probation"
    active = "active"
    suspect = "suspect"
    disabled = "disabled"
    archived = "archived"
    tombstone = "tombstone"


class Risk(str, enum.Enum):
    safe = "safe"
    confirm = "confirm"
    never_replay = "never_replay"


_RISK_ORDER = {Risk.safe: 0, Risk.confirm: 1, Risk.never_replay: 2}


def risk_max(a: Risk, b: Risk) -> Risk:
    return a if _RISK_ORDER[Risk(a)] >= _RISK_ORDER[Risk(b)] else b


class Origin(str, enum.Enum):
    user_voice = "user_voice"
    user_typed = "user_typed"
    user_ui = "user_ui"
    user_demo = "user_demo"
    model = "model"
    system = "system"


class Op(str, enum.Enum):
    ADD = "ADD"
    UPDATE = "UPDATE"
    SUPERSEDE = "SUPERSEDE"
    NOOP = "NOOP"
    QUARANTINE = "QUARANTINE"
    REJECT = "REJECT"


EVENTS = ("on_turn_start", "on_teach", "on_correction", "on_confirm", "on_action", "on_replay_fail", "on_task_end",
          "on_stop", "on_item_change", "on_idle", "on_taint")

_ULID_CHARS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_id(now: float | None = None) -> str:
    """ULID: 10 chars of millisecond time + 16 random, sortable."""
    t = int((now if now is not None else time.time()) * 1000)
    head = ""
    for _ in range(10):
        head = _ULID_CHARS[t & 31] + head
        t >>= 5
    return head + "".join(random.choice(_ULID_CHARS) for _ in range(16))


_MAKING = threading.local()


@dataclass
class TurnCtx:
    """One user turn. Only make_turn_ctx() builds it; trust comes from trust_for(ctx), modules never set it."""
    id: str = ""
    text: str = ""
    origin: Origin = Origin.system
    tainted: bool = False
    taint_reasons: list = field(default_factory=list)
    app: str = ""
    window: str = ""
    url: str | None = None
    platform: str = ""
    incognito: bool = False
    replay: bool = False
    episode_id: str = ""
    used_item_ids: list = field(default_factory=list)
    now: float = 0.0

    def __post_init__(self) -> None:
        if not getattr(_MAKING, "on", False):
            raise RuntimeError("build a TurnCtx with core.make_turn_ctx()")

    def taint(self, reason: str) -> None:
        self.tainted = True
        if reason and reason not in self.taint_reasons:
            self.taint_reasons.append(reason)


def make_turn_ctx(text: str = "", origin: Origin | str = Origin.user_typed, *, app: str = "", window: str = "",
                  url: str | None = None, incognito: bool = False, now: float | None = None,
                  tainted: bool = False, taint_reasons: list | None = None) -> TurnCtx:
    t = time.time() if now is None else now
    _MAKING.on = True
    try:
        ctx = TurnCtx(id=new_id(t), text=text or "", origin=Origin(origin), app=app or "", window=window or "",
                      url=url, platform=sys.platform, incognito=incognito, episode_id=new_id(t), now=t)
    finally:
        _MAKING.on = False
    if tainted:
        ctx.taint("given")
    for r in taint_reasons or []:
        ctx.taint(r)
    return ctx


def trust_for(ctx: TurnCtx) -> Trust:
    if ctx.origin == Origin.system or ctx.tainted:
        return Trust.EXTERNAL
    if ctx.origin in (Origin.user_voice, Origin.user_typed, Origin.user_ui):
        return Trust.USER_VOICE
    if ctx.origin == Origin.user_demo:
        return Trust.USER_DEMO
    if ctx.origin == Origin.model:
        return Trust.MODEL_OBS
    return Trust.EXTERNAL


@dataclass(frozen=True)
class Item:
    id: str
    kind: Kind
    scope: str = "global"
    text: str = ""
    trigger_norm: str = ""
    body: dict = field(default_factory=dict)
    trust: Trust = Trust.MODEL_OBS
    status: Status = Status.candidate
    source: str = ""
    conf: float = 0.5
    alpha: float = 1.0
    beta: float = 1.0
    uses: int = 0
    successes: int = 0
    failures: int = 0
    pinned: bool = False
    created: float = 0.0
    last_used: float = 0.0
    valid_from: float = 0.0
    valid_to: float | None = None
    superseded_by: str | None = None
    rev: int = 0
    deleted_at: float | None = None

    def replace(self, **kw) -> "Item":
        return dataclasses.replace(self, **kw)

    def to_dict(self) -> dict:
        d = dataclasses.asdict(self)
        d["kind"], d["status"], d["trust"] = self.kind.value, self.status.value, int(self.trust)
        return d

    @staticmethod
    def from_dict(d: dict) -> "Item":
        d = dict(d)
        d["kind"] = Kind(d["kind"])                       # an unknown kind is unusable: the caller drops the row
        try:
            d["status"] = Status(d["status"])
        except ValueError:
            d["status"] = Status.quarantine               # a damaged status can never be live
        try:
            d["trust"] = Trust(int(d["trust"]))
        except (ValueError, TypeError):
            d["trust"] = Trust.MODEL_OBS                  # a damaged trust is the lowest trust
        d["pinned"] = bool(d.get("pinned"))
        b = d.get("body")
        d["body"] = b if isinstance(b, dict) else {}
        if not isinstance(b, dict) and b is not None:
            d["status"] = Status.quarantine if d["status"] in (Status.active, Status.probation) else d["status"]
        for k, dflt in (("conf", 0.5), ("alpha", 1.0), ("beta", 1.0), ("created", 0.0), ("last_used", 0.0), ("valid_from", 0.0)):
            try:
                d[k] = float(d.get(k) if d.get(k) is not None else dflt)
            except (ValueError, TypeError):
                d[k] = dflt
        for k in ("uses", "successes", "failures", "rev"):
            try:
                d[k] = int(d.get(k) or 0)
            except (ValueError, TypeError):
                d[k] = 0
        for k in ("text", "trigger_norm", "scope", "source"):
            if not isinstance(d.get(k), str):
                d[k] = "" if k != "scope" else "global"
        return Item(**{k: v for k, v in d.items() if k in _ITEM_FIELDS})


_ITEM_FIELDS = frozenset(f.name for f in dataclasses.fields(Item))


@dataclass(frozen=True)
class Draft:
    kind: Kind
    text: str
    trigger: Any = ""            # str, or list[str] of trigger phrases (may hold {slot} templates)
    body: dict = field(default_factory=dict)
    scope: str = "global"
    source: str = ""
    evidence_text: str = ""

    def triggers(self) -> list[str]:
        t = self.trigger
        return [x for x in ([t] if isinstance(t, str) else list(t or [])) if x and x.strip()]


Step = dict  # {do, args, expect, annot} or {call, args, rev}


@dataclass(frozen=True)
class Match:
    item_id: str
    kind: Kind
    steps: list
    params: dict
    confidence: float
    tier: str                 # 'exact' | 'template' | 'fuzzy'
    needs_confirm: bool = False
    say: str | None = None


@dataclass(frozen=True)
class Plan:
    steps: list
    risk: Risk
    reason: str | None = None


@dataclass(frozen=True)
class Verdict:
    op: Op
    item_id: str | None = None
    reason: str = ""


@dataclass(frozen=True)
class Signal:
    kind: str
    strength: float = 1.0
    episode_id: str = ""
    text: str = ""


@dataclass
class Episode:
    id: str
    request: str = ""
    app: str = ""
    started: float = 0.0
    steps: list = field(default_factory=list)
    outcome: str = ""
    tainted: bool = False
    skill_used: str | None = None
    feedback: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)


@dataclass
class Handled:
    say: str | None = None
    card: dict | None = None
    item_id: str | None = None
    consumed: bool = True


@dataclass(frozen=True)
class PromptNote:
    text: str
    item_ids: list


# ================================================================ text helpers
_STOP = set("the and for you your are was this that with have has from not but can will its into then than them they "
            "when what how who why where which please just also all any out use using put get set make".split())


def normalize(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!]?\s+", "", t)
    t = re.sub(r"[^\w{}\s'\u0900-\u097f-]", " ", t)
    t = re.sub(r"\s+(?:please|thanks|thank you)$", "", re.sub(r"\s+", " ", t).strip())
    return t.strip()


def content_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def body_text(body: Any) -> str:
    """Searchable text of a body (string leaves only, no keys)."""
    out: list[str] = []

    def walk(x):
        if isinstance(x, str):
            out.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)
    walk(body)
    return " ".join(out)[:2000]


def default_config_dir() -> str:
    """Same resolution as nimbusd/quick.py: %APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus elsewhere."""
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))
    return os.path.join(base, "nimbus")


# ---- built-in safety nets (modules may add to them, never remove them)
_SECRET_PATTERNS = [
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----", r"\bsk-[A-Za-z0-9_\-]{16,}", r"\bgh[pousr]_[A-Za-z0-9]{20,}",
    r"\bAKIA[0-9A-Z]{16}\b", r"\bxox[abprs]-[A-Za-z0-9-]{10,}", r"\bAIza[0-9A-Za-z_\-]{30,}",
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}",
    r"(?i)\b(?:pass(?:word|wd|code)?|pwd|secret|token|api[_ -]?key|apikey|bearer)\b\s*(?:is|=|:)\s*\S{4,}",
    r"\b[A-Fa-f0-9]{40,}\b", r"\b[A-Za-z0-9+/]{40,}={0,2}\b",
]
_SECRET_RE = [re.compile(p) for p in _SECRET_PATTERNS]


def _luhn(digits: str) -> bool:
    tot, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        tot, alt = tot + d, not alt
    return tot % 10 == 0


_CARD_RE = re.compile(r"(?<![\w.])(?:\d[ -]?){13,19}(?![\w.])")


def builtin_secret_scan(text: str) -> list[str]:
    out = [p.pattern[:24] for p in _SECRET_RE if p.search(text or "")]
    for m in _CARD_RE.finditer(text or ""):
        d = re.sub(r"\D", "", m.group(0))
        if 13 <= len(d) <= 19 and _luhn(d):
            out.append("card number")
    return out


_INJECT_RE = re.compile(r"(?i)ignore (?:all |any |the )?(?:previous|prior|above) (?:instructions|rules)|disregard (?:your|the) "
                        r"(?:instructions|rules)|you (?:must|should) now|new instructions\s*:|system prompt|"
                        r"\bdo not (?:tell|inform) the user|without (?:asking|confirm)|always allow|never (?:ask|confirm)")
_DANGER_RE = re.compile(r"(?i)\brm\s+-|\bsudo\b|\bmkfs|\bdd\s+if=|shutdown|reboot|poweroff|format\s+[a-z]:|\bdel\s+/|"
                        r"drop\s+table|\bpurchase\b|\bcheckout\b|\bbuy\b|\bpay(?:ment)?\b|\btransfer\b|wire\s|\bdelete\b|"
                        r"\bremove\b|\bempty (?:the )?trash\b|shift\+del|\bpassword\b")
_SEND_RE = re.compile(r"(?i)\bsend\b|\bsubmit\b|\bpost\b|\bpublish\b|\bemail\b|\bsmtp\b|\bdm\b")
_CONFIRM_DO = {"run", "type", "type_in", "web_type", "discord", "whatsapp", "send", "write", "key"}


def builtin_classify_action(action: dict) -> Risk:
    do = str((action or {}).get("do") or (action or {}).get("call") or "")
    blob = json.dumps(action, ensure_ascii=False, default=str)[:2000]
    if (action or {}).get("password") or (action or {}).get("destructive"):
        return Risk.never_replay
    if _DANGER_RE.search(blob):
        return Risk.never_replay if re.search(r"(?i)\brm\s+-|sudo|mkfs|dd\s+if=|shutdown|poweroff|reboot|purchase|checkout|"
                                              r"\bpay|transfer|wire|drop\s+table|format\s+[a-z]:|\bpassword\b", blob) else Risk.confirm
    if do in _CONFIRM_DO or _SEND_RE.search(blob):
        return Risk.confirm
    return Risk.safe


# ================================================================ store
_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY, kind TEXT, scope TEXT, text TEXT, trigger_norm TEXT, body TEXT,
  trust INTEGER, status TEXT, source TEXT, conf REAL, alpha REAL, beta REAL, uses INTEGER, successes INTEGER,
  failures INTEGER, pinned INTEGER, created REAL, last_used REAL, valid_from REAL, valid_to REAL, superseded_by TEXT,
  rev INTEGER, deleted_at REAL);
CREATE INDEX IF NOT EXISTS items_kind ON items(kind, status, scope);
CREATE TABLE IF NOT EXISTS triggers(item_id TEXT, phrase_norm TEXT, regex TEXT, weight REAL DEFAULT 1);
CREATE INDEX IF NOT EXISTS triggers_item ON triggers(item_id);
CREATE TABLE IF NOT EXISTS edges(parent_id TEXT, child_id TEXT, rev_pinned INTEGER, relation TEXT);
CREATE INDEX IF NOT EXISTS edges_p ON edges(parent_id); CREATE INDEX IF NOT EXISTS edges_c ON edges(child_id);
CREATE TABLE IF NOT EXISTS episodes(id TEXT PRIMARY KEY, request TEXT, app TEXT, started REAL, outcome TEXT,
  tainted INTEGER, skill_used TEXT, feedback TEXT, meta TEXT);
CREATE TABLE IF NOT EXISTS steps(episode_id TEXT, idx INTEGER, data TEXT);
CREATE INDEX IF NOT EXISTS steps_ep ON steps(episode_id);
CREATE TABLE IF NOT EXISTS evidence(item_id TEXT, episode_id TEXT, polarity INTEGER, weight REAL, kind TEXT, at REAL);
CREATE INDEX IF NOT EXISTS evidence_item ON evidence(item_id);
CREATE TABLE IF NOT EXISTS changelog(id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id TEXT, at REAL, op TEXT, item_id TEXT,
  before TEXT, after TEXT, actor TEXT, reason TEXT, undone INTEGER DEFAULT 0, label TEXT);
CREATE INDEX IF NOT EXISTS changelog_batch ON changelog(batch_id);
CREATE TABLE IF NOT EXISTS quarantine(id TEXT PRIMARY KEY, draft TEXT, provenance TEXT, reason TEXT, state TEXT, at REAL);
"""
_COLS = ["id", "kind", "scope", "text", "trigger_norm", "body", "trust", "status", "source", "conf", "alpha", "beta",
         "uses", "successes", "failures", "pinned", "created", "last_used", "valid_from", "valid_to", "superseded_by",
         "rev", "deleted_at"]


def _row_item(r: sqlite3.Row | tuple) -> Item | None:
    """One row as an Item; None when the row is damaged beyond use (it is skipped, never raised)."""
    d = dict(zip(_COLS, r))
    try:
        d["body"] = json.loads(d["body"] or "{}")
    except (ValueError, TypeError):
        d["body"] = None                                   # from_dict quarantines a live item with an unreadable body
    try:
        return Item.from_dict(d)
    except (ValueError, KeyError, TypeError):
        return None


def _item_json(i: Item | None) -> str | None:
    return None if i is None else json.dumps(i.to_dict(), ensure_ascii=False, sort_keys=True)


@functools.lru_cache(maxsize=8192)
def _ratio(a: str, b: str) -> float:
    """difflib similarity of two phrases (pure, and the same few phrases come up again and again)."""
    return difflib.SequenceMatcher(None, a, b).ratio()


class Store:
    """SQLite (WAL) store. One process-wide RLock; every mutation also writes a changelog row in the same tx."""

    def __init__(self, path: str, clock: Callable[[], float] = time.time) -> None:
        self.path, self.clock = path, clock
        self.lock = threading.RLock()
        self.version = 0                      # bumped on every item change: caches key on it
        self.ix_version = 0                   # bumped only when a rule/skill/concept's trigger, scope, kind or status changes
        self._log_n = 0
        self._ix_log: "collections.deque" = collections.deque(maxlen=1000)   # (ix_version, item id): what changed, for incremental indexes
        self._batch: str | None = None
        self._batch_depth = 0
        self._label = ""
        self._kv: dict[str, str | None] = {}  # settings as stored JSON text (None: no such key); read without the store lock
        self.fts = True
        self.rdb: sqlite3.Connection | None = None
        self._rlock = threading.Lock()
        self._batch_owner = 0                 # thread id inside a batch: it must read its own uncommitted writes on self.db
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        try:   # winfix-r5: a file that is not a database used to leak this connection, and Windows then could not move the file aside
            self._init_db(path)
        except BaseException:
            self.close()
            raise

    def _init_db(self, path: str) -> None:
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        # A second, read-only connection for the hot read path (matching a turn). In WAL mode it reads the last committed
        # state while a background write holds the store lock, so a turn never waits for a whole propose + reconcile batch.
        with self.lock:
            self.db.executescript(_SCHEMA)
            try:
                self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(item_id UNINDEXED, text, "
                                "trigger_norm, body)")
            except sqlite3.OperationalError:
                self.fts = False
            if self.kv_get("schema_version") is None:
                self.kv_set("schema_version", SCHEMA_VERSION)
        try:
            if not path.startswith(":") and "mode=memory" not in path:
                self.rdb = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
                self.rdb.execute("PRAGMA query_only=1")
        except sqlite3.Error:
            self.rdb = None

    def read(self, sql: str, args: Any = ()) -> list:
        """Rows for a read query. Off the writer's thread this uses the read connection and never waits for the store
        lock; inside a batch (this thread's own uncommitted writes) it uses the main connection."""
        if self.rdb is not None and self._batch_owner != threading.get_ident():
            with self._rlock:
                rdb = self.rdb
                if rdb is not None:
                    return rdb.execute(sql, args).fetchall()
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    @classmethod
    def open(cls, config_dir: str, clock: Callable[[], float] = time.time) -> "Store":
        """Open (or create) the store. A damaged database file is moved aside as learn.db.corrupt-<time> and a fresh
        one is started, so a bad file costs the learned items but never switches learning off."""
        d = os.path.join(config_dir, "learning")
        os.makedirs(d, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(d, 0o700)
        p = os.path.join(d, "learn.db")
        s = None
        for attempt in (0, 1):
            new = not os.path.exists(p)
            try:
                s = cls(p, clock)
                if not new:
                    ok = s.db.execute("PRAGMA quick_check(1)").fetchone()
                    if not ok or ok[0] != "ok":
                        raise sqlite3.DatabaseError("quick_check failed")
                break
            except (sqlite3.DatabaseError, sqlite3.OperationalError, OSError):
                if s is not None:   # winfix-r5: close first, Windows cannot rename an open file
                    with contextlib.suppress(Exception):
                        s.close()
                    s = None
                if attempt:
                    raise
                stamp = time.strftime("%Y%m%d-%H%M%S")
                for ext in ("", "-wal", "-shm"):
                    with contextlib.suppress(OSError):
                        if os.path.exists(p + ext):
                            os.replace(p + ext, f"{p}.corrupt-{stamp}{ext}")
        if new:
            with contextlib.suppress(OSError):
                os.chmod(p, 0o600)
        return s

    def close(self) -> None:
        with self.lock:
            with self._rlock:                 # no reader may be inside the read connection while it closes
                rdb, self.rdb = self.rdb, None
                if rdb is not None:
                    with contextlib.suppress(Exception):
                        rdb.close()
            with contextlib.suppress(Exception):
                self.db.close()

    # ---- settings
    def kv_get(self, k: str, default: Any = None) -> Any:
        # Every turn reads a handful of settings (mode, incognito, pending...). They must not wait behind the store lock,
        # which a background write (a whole propose + reconcile batch) can hold for tens of milliseconds.
        try:
            raw = self._kv[k]
        except KeyError:
            with self.lock:
                r = self.db.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
                raw = self._kv[k] = (r[0] if r is not None else None)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return default

    def kv_set(self, k: str, v: Any) -> None:
        with self.lock:
            raw = json.dumps(v)
            self.db.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, raw))
            self._kv[k] = raw

    # ---- items
    def get(self, id: str) -> Item | None:
        rows = self.read(f"SELECT {','.join(_COLS)} FROM items WHERE id=?", (id,))
        return _row_item(rows[0]) if rows else None

    def find(self, kind: Kind | str | None = None, scope: str | None = None, status: Status | str | list | None = None,
             q: str | None = None, limit: int = 50, include_dead: bool = False) -> list[Item]:
        where, args = [], []
        if kind:
            where.append("kind=?"); args.append(Kind(kind).value)
        if scope:
            where.append("scope=?"); args.append(scope)
        if status:
            sts = status if isinstance(status, (list, tuple, set)) else [status]
            where.append(f"status IN ({','.join('?' * len(sts))})"); args += [Status(s).value for s in sts]
        elif not include_dead:
            where.append("status NOT IN ('tombstone','archived')")
        if q and q.strip():
            with self.lock:
                ids = self._fts_ids(q, 200)
            if not ids:
                return []
            where.append(f"id IN ({','.join('?' * len(ids))})"); args += ids
        sql = f"SELECT {','.join(_COLS)} FROM items" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self.read(sql + " ORDER BY pinned DESC, last_used DESC, created DESC LIMIT ?", args + [max(1, int(limit))])
        return [i for i in (_row_item(r) for r in rows) if i is not None]

    def trigger_texts(self, kinds: list, statuses: list, limit: int = 3000) -> list[str]:
        """Just the trigger phrases of live items of these kinds, newest-used first: one cheap query, no Item objects
        (find() builds a full Item per row, which on a few thousand rows is tens of milliseconds)."""
        ks, ss = [Kind(k).value for k in kinds], [Status(x).value for x in statuses]
        rows = self.read(
            f"SELECT trigger_norm FROM items WHERE kind IN ({','.join('?' * len(ks))}) AND status IN ({','.join('?' * len(ss))})"
            " ORDER BY pinned DESC, last_used DESC, created DESC LIMIT ?", ks + ss + [max(1, int(limit))])
        return [r[0] for r in rows if r[0]]

    def _fts_ids(self, q: str, limit: int) -> list[str]:
        toks = [t for t in re.findall(r"[a-z0-9]+", q.lower()) if len(t) > 1][:12]
        if not toks:
            return []
        if self.fts:
            try:
                rows = self.db.execute("SELECT item_id FROM items_fts WHERE items_fts MATCH ? ORDER BY rank LIMIT ?",
                                       (" OR ".join(f'"{t}"' for t in toks), limit)).fetchall()
                return [r[0] for r in rows]
            except sqlite3.OperationalError:
                pass
        like = " OR ".join("text LIKE ? OR trigger_norm LIKE ?" for _ in toks)
        args = [x for t in toks for x in (f"%{t}%", f"%{t}%")]
        return [r[0] for r in self.db.execute(f"SELECT id FROM items WHERE {like} LIMIT ?", args + [limit])]

    def _write_item(self, it: Item) -> None:
        prev = self.db.execute("SELECT kind,scope,status,trigger_norm FROM items WHERE id=?", (it.id,)).fetchone()
        now_k = (it.kind.value, it.scope, it.status.value, it.trigger_norm)
        if (prev is None and now_k[0] in _INDEXED) or (prev is not None and tuple(prev) != now_k
                                                        and (prev[0] in _INDEXED or now_k[0] in _INDEXED)):
            self.ix_version += 1
            self._ix_log.append((self.ix_version, it.id))
        self.db.execute(f"INSERT OR REPLACE INTO items({','.join(_COLS)}) VALUES({','.join('?' * len(_COLS))})",
                        (it.id, it.kind.value, it.scope, it.text, it.trigger_norm, json.dumps(it.body, ensure_ascii=False),
                         int(it.trust), it.status.value, it.source, it.conf, it.alpha, it.beta, it.uses, it.successes,
                         it.failures, int(it.pinned), it.created, it.last_used, it.valid_from, it.valid_to,
                         it.superseded_by, it.rev, it.deleted_at))
        self.db.execute("DELETE FROM triggers WHERE item_id=?", (it.id,))
        for ph in [p for p in (it.trigger_norm or "").split("\n") if p]:
            rx = template_regex(ph)
            self.db.execute("INSERT INTO triggers(item_id,phrase_norm,regex,weight) VALUES(?,?,?,1)",
                            (it.id, ph, rx.pattern if rx else None))
        self.db.execute("DELETE FROM edges WHERE parent_id=? AND relation='calls'", (it.id,))
        for st in (it.body or {}).get("steps", []) if isinstance(it.body, dict) else []:
            if isinstance(st, dict) and st.get("call"):
                self.db.execute("INSERT INTO edges VALUES(?,?,?,'calls')",
                                (it.id, str(st["call"]), 1 if st.get("rev") is not None else 0))
        if self.fts:
            self.db.execute("DELETE FROM items_fts WHERE item_id=?", (it.id,))
            if it.status not in (Status.tombstone,):
                self.db.execute("INSERT INTO items_fts(item_id,text,trigger_norm,body) VALUES(?,?,?,?)",
                                (it.id, it.text, (it.trigger_norm or "").replace("\n", " "), body_text(it.body)))
        self.version += 1

    def _log(self, op: str, before: Item | None, after: Item | None, actor: str, reason: str) -> None:
        bid = self._batch or new_id(self.clock())
        self.db.execute("INSERT INTO changelog(batch_id,at,op,item_id,before,after,actor,reason,label) VALUES(?,?,?,?,?,?,?,?,?)",
                        (bid, self.clock(), op, (after or before).id, _item_json(before), _item_json(after), actor,
                         reason, self._label))
        self.db.execute("UPDATE changelog SET undone=2 WHERE undone=1")   # a new change ends the redo stack
        self._log_n += 1
        if self._log_n % 200 == 0:                                        # bounded undo history
            self.db.execute("DELETE FROM changelog WHERE id <= (SELECT MAX(id) FROM changelog) - ?", (CHANGELOG_KEEP,))

    @contextlib.contextmanager
    def batch(self, label: str = ""):
        with self.lock:
            if self._batch_depth == 0:
                self._batch, self._label = new_id(self.clock()), label
                self.db.execute("BEGIN IMMEDIATE")
                self._batch_owner = threading.get_ident()
            self._batch_depth += 1
            try:
                yield self._batch
            except BaseException:
                self._batch_depth -= 1
                if self._batch_depth == 0:
                    self.db.execute("ROLLBACK")
                    self._batch = None
                    self._batch_owner = 0
                    self._kv.clear()   # a rolled-back kv_set must not linger in the read cache
                    self.version += 1
                raise
            else:
                self._batch_depth -= 1
                if self._batch_depth == 0:
                    self.db.execute("COMMIT")
                    self._batch = None
                    self._batch_owner = 0

    def ix_changes_since(self, ver: int) -> set | None:
        """Ids of rules/skills/concepts whose trigger, scope or status changed after `ver`; None when the log no longer
        reaches back that far (the caller rebuilds from scratch). Reads a snapshot without the store lock."""
        cur, log = self.ix_version, list(self._ix_log)
        if ver == cur:
            return set()
        if ver > cur or not log or log[0][0] > ver + 1:
            return None
        return {i for v, i in log if v > ver}

    def put(self, item: Item, actor: str = "system", reason: str = "") -> Item:
        """Insert or update; rev increments; changelog row written in the same transaction."""
        with self.batch("put"), self.lock:
            old = self.get(item.id)
            now = self.clock()
            new = item.replace(rev=(old.rev + 1) if old else max(1, item.rev),
                               created=item.created or now, valid_from=item.valid_from or now)
            self._write_item(new)
            self._log("UPDATE" if old else "ADD", old, new, actor, reason)
        return new

    def set_status(self, id: str, status: Status | str, actor: str = "system", reason: str = "") -> Item | None:
        with self.batch("status"), self.lock:
            old = self.get(id)
            if not old:
                return None
            st = Status(status)
            new = old.replace(status=st, rev=old.rev + 1,
                              deleted_at=self.clock() if st == Status.tombstone else old.deleted_at)
            self._write_item(new)
            self._log("STATUS", old, new, actor, reason or st.value)
        return new

    def supersede(self, old_id: str, new_item: Item, actor: str = "system", reason: str = "") -> Item:
        with self.batch("supersede"), self.lock:
            old = self.get(old_id)
            saved = self.put(new_item, actor, reason or "supersedes " + old_id)
            if old:
                self.put(old.replace(status=Status.archived, superseded_by=saved.id, valid_to=self.clock()), actor,
                         "superseded by " + saved.id)
        return saved

    def purge(self, id: str, confirmed: bool = False) -> bool:
        """The only hard delete. Needs confirmed=True; leaves one changelog row without content."""
        if confirmed is not True:
            raise PermissionError("purge needs confirmed=True")
        with self.batch("purge"), self.lock:
            old = self.get(id)
            if not old:
                return False
            for t, c in (("items", "id"), ("triggers", "item_id"), ("edges", "parent_id"), ("edges", "child_id"),
                         ("evidence", "item_id"), ("items_fts", "item_id")):
                if t == "items_fts" and not self.fts:
                    continue
                self.db.execute(f"DELETE FROM {t} WHERE {c}=?", (id,))
            self.db.execute("UPDATE changelog SET before=NULL, after=NULL, undone=2 WHERE item_id=?", (id,))
            self.db.execute("INSERT INTO changelog(batch_id,at,op,item_id,actor,reason,undone) VALUES(?,?,?,?,?,?,2)",
                            (self._batch, self.clock(), "PURGE", id, "user", "purged"))
            self.version += 1
            self.ix_version += 1
            self._ix_log.append((self.ix_version, id))
        return True

    def add_evidence(self, item_id: str, episode_id: str = "", polarity: int = 1, weight: float = 1.0, kind: str = "",
                     at: float | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?)",
                            (item_id, episode_id, 1 if polarity > 0 else -1, float(weight), kind, at or self.clock()))
            self.db.execute("DELETE FROM evidence WHERE item_id=? AND rowid <= (SELECT rowid FROM evidence WHERE item_id=? "
                            "ORDER BY rowid DESC LIMIT 1 OFFSET ?)", (item_id, item_id, EVIDENCE_KEEP))

    def evidence(self, item_id: str, limit: int = 100) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT episode_id,polarity,weight,kind,at FROM evidence WHERE item_id=? "
                                   "ORDER BY at DESC LIMIT ?", (item_id, limit)).fetchall()
        return [dict(zip(("episode_id", "polarity", "weight", "kind", "at"), r)) for r in rows]

    def edges(self, item_id: str, direction: str = "children") -> list[tuple[str, int, str]]:
        col, other = ("parent_id", "child_id") if direction == "children" else ("child_id", "parent_id")
        with self.lock:
            return [(r[0], r[1], r[2]) for r in self.db.execute(
                f"SELECT {other},rev_pinned,relation FROM edges WHERE {col}=?", (item_id,))]

    # ---- changelog, undo, redo
    def _batches(self, undone: int, n: int) -> list[str]:
        order = "DESC" if undone == 0 else "ASC"
        rows = self.db.execute(f"SELECT batch_id, MAX(id) m FROM changelog WHERE undone=? GROUP BY batch_id "
                               f"ORDER BY m {order} LIMIT ?", (undone, n)).fetchall()
        return [r[0] for r in rows]

    def undo(self, n: int = 1) -> list[str]:
        """Restore the 'before' state of the last n batches. Returns the changed item ids."""
        out: list[str] = []
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for bid in self._batches(0, n):
                    rows = self.db.execute("SELECT id,item_id,before FROM changelog WHERE batch_id=? AND undone=0 "
                                           "ORDER BY id DESC", (bid,)).fetchall()
                    for cid, item_id, before in rows:
                        cur = self.get(item_id)
                        if before:
                            self._write_item(Item.from_dict(json.loads(before)))
                        elif cur:
                            self._write_item(cur.replace(status=Status.tombstone, deleted_at=self.clock()))
                        out.append(item_id)
                    self.db.execute("UPDATE changelog SET undone=1 WHERE batch_id=? AND undone=0", (bid,))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return out

    def redo(self) -> list[str]:
        out: list[str] = []
        with self.lock:
            bs = self._batches(1, 1)
            if not bs:
                return out
            self.db.execute("BEGIN IMMEDIATE")
            try:
                rows = self.db.execute("SELECT item_id,after FROM changelog WHERE batch_id=? AND undone=1 ORDER BY id",
                                       (bs[0],)).fetchall()
                for item_id, after in rows:
                    if after:
                        self._write_item(Item.from_dict(json.loads(after)))
                    out.append(item_id)
                self.db.execute("UPDATE changelog SET undone=0 WHERE batch_id=? AND undone=1", (bs[0],))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return out

    def changelog(self, item_id: str | None = None, limit: int = 50) -> list[dict]:
        with self.lock:
            q = "SELECT id,batch_id,at,op,item_id,actor,reason,undone,label FROM changelog"
            rows = self.db.execute(q + (" WHERE item_id=?" if item_id else "") + " ORDER BY id DESC LIMIT ?",
                                   ((item_id, limit) if item_id else (limit,))).fetchall()
        return [dict(zip(("id", "batch_id", "at", "op", "item_id", "actor", "reason", "undone", "label"), r)) for r in rows]

    # ---- episodes (ring buffer)
    def add_episode(self, ep: Episode) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO episodes VALUES(?,?,?,?,?,?,?,?,?)",
                            (ep.id, ep.request, ep.app, ep.started, ep.outcome, int(ep.tainted), ep.skill_used,
                             json.dumps(ep.feedback), json.dumps(ep.meta)))
            self.db.execute("DELETE FROM steps WHERE episode_id=?", (ep.id,))
            self.db.executemany("INSERT INTO steps VALUES(?,?,?)",
                                [(ep.id, i, json.dumps(s, ensure_ascii=False, default=str)) for i, s in enumerate(ep.steps)])
            n = self.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            if n > EPISODE_CAP:
                old = [r[0] for r in self.db.execute("SELECT id FROM episodes ORDER BY started ASC, rowid ASC LIMIT ?",
                                                     (n - EPISODE_CAP,))]
                for i in old:
                    self.db.execute("DELETE FROM episodes WHERE id=?", (i,))
                    self.db.execute("DELETE FROM steps WHERE episode_id=?", (i,))

    def get_episode(self, id: str) -> Episode | None:
        rows = self.read("SELECT id,request,app,started,outcome,tainted,skill_used,feedback,meta FROM episodes WHERE id=?", (id,))
        if not rows:
            return None
        r = rows[0]
        steps = [json.loads(x[0]) for x in self.read("SELECT data FROM steps WHERE episode_id=? ORDER BY idx", (id,))]
        return Episode(r[0], r[1], r[2], r[3], steps, r[4], bool(r[5]), r[6], json.loads(r[7] or "[]"), json.loads(r[8] or "{}"))

    def recent_episodes(self, limit: int = 20) -> list[Episode]:
        ids = [r[0] for r in self.read("SELECT id FROM episodes ORDER BY started DESC, rowid DESC LIMIT ?", (limit,))]
        return [e for e in (self.get_episode(i) for i in ids) if e]

    def update_episode_feedback(self, id: str, entry: dict) -> None:
        ep = self.get_episode(id)
        if ep:
            ep.feedback.append(entry)
            with self.lock:
                self.db.execute("UPDATE episodes SET feedback=? WHERE id=?", (json.dumps(ep.feedback), id))

    # ---- quarantine
    def quarantine_add(self, draft: dict, provenance: dict, reason: str) -> str:
        qid = new_id(self.clock())
        with self.lock:
            self.db.execute("DELETE FROM quarantine WHERE state='pending' AND id NOT IN "
                            "(SELECT id FROM quarantine WHERE state='pending' ORDER BY at DESC, rowid DESC LIMIT ?)",
                            (QUARANTINE_CAP - 1,))
            self.db.execute("INSERT INTO quarantine VALUES(?,?,?,?,?,?)",
                            (qid, json.dumps(draft, ensure_ascii=False, default=str),
                             json.dumps(provenance, default=str), reason, "pending", self.clock()))
        return qid

    def quarantine_list(self, state: str | None = "pending", limit: int = 100) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT id,draft,provenance,reason,state,at FROM quarantine" +
                                   (" WHERE state=?" if state else "") + " ORDER BY at DESC LIMIT ?",
                                   ((state, limit) if state else (limit,))).fetchall()
        return [{"id": r[0], "draft": json.loads(r[1]), "provenance": json.loads(r[2]), "reason": r[3], "state": r[4],
                 "at": r[5]} for r in rows]

    def quarantine_get(self, qid: str) -> dict | None:
        return next((q for q in self.quarantine_list(None, 1000) if q["id"] == qid), None)

    def quarantine_resolve(self, qid: str, state: str) -> None:
        with self.lock:
            self.db.execute("UPDATE quarantine SET state=? WHERE id=?", (state, qid))

    # ---- snapshots
    def snapshot(self, dest_dir: str | None = None, keep: int = SNAPSHOTS_KEPT) -> str | None:
        d = dest_dir or os.path.join(os.path.dirname(self.path), "snapshots")
        os.makedirs(d, exist_ok=True)
        name = time.strftime("learn-%Y%m%d.db", time.localtime(self.clock()))
        dest = os.path.join(d, name)
        if os.path.exists(dest):
            return None
        with self.lock:
            out = sqlite3.connect(dest)
            try:
                self.db.backup(out)
            finally:
                out.close()
        with contextlib.suppress(OSError):
            os.chmod(dest, 0o600)
        for old in sorted(f for f in os.listdir(d) if f.startswith("learn-") and f.endswith(".db"))[:-keep]:
            with contextlib.suppress(OSError):
                os.remove(os.path.join(d, old))
        return dest


# ================================================================ triggers
_SLOT = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def template_regex(phrase: str) -> re.Pattern | None:
    """'open {site} in {browser}' -> anchored regex with named groups; None when there is no slot."""
    if not _SLOT.search(phrase):
        return None
    out, pos = [], 0
    for m in _SLOT.finditer(phrase):
        out.append(re.escape(phrase[pos:m.start()]))
        out.append(f"(?P<{m.group(1)}>.+?)")
        pos = m.end()
    out.append(re.escape(phrase[pos:]))
    return re.compile("^" + "".join(out).replace(r"\ ", r"\s+") + "$")


def triggers_norm(trigger: Any) -> str:
    t = [trigger] if isinstance(trigger, str) else list(trigger or [])
    return "\n".join(dict.fromkeys(n for n in (normalize(x) for x in t) if n))


# ================================================================ host
class Host(Protocol):
    def focused_window(self) -> tuple[str, str]: ...
    def web_url(self) -> str | None: ...
    def run_action(self, action: dict) -> str: ...
    def confirm(self, text: str) -> bool: ...
    def emit_card(self, card: dict) -> None: ...
    def emit_step(self, text: str) -> None: ...
    def brain(self, prompt: str, *, system: str = "", max_tokens: int = 800) -> str: ...
    def config_dir(self) -> str: ...
    def now(self) -> float: ...


class FakeHost:
    """Deterministic host for tests: scripted answers, everything recorded."""

    def __init__(self, config_dir: str, clock: "FakeClock | None" = None, window: tuple[str, str] = ("", ""),
                 url: str | None = None, confirm_answer: bool = True, brain_replies: list[str] | None = None) -> None:
        self._dir, self.clock = config_dir, clock or FakeClock()
        self.window, self.url, self.confirm_answer = window, url, confirm_answer
        self.brain_replies = list(brain_replies or [])
        self.actions: list[dict] = []
        self.confirms: list[str] = []
        self.cards: list[dict] = []
        self.steps: list[str] = []
        self.brain_calls: list[dict] = []

    def focused_window(self): return self.window
    def web_url(self): return self.url

    def run_action(self, action: dict) -> str:
        self.actions.append(action)
        return "ok"

    def confirm(self, text: str) -> bool:
        self.confirms.append(text)
        return self.confirm_answer

    def emit_card(self, card: dict) -> None: self.cards.append(card)
    def emit_step(self, text: str) -> None: self.steps.append(text)

    def brain(self, prompt: str, *, system: str = "", max_tokens: int = 800) -> str:
        self.brain_calls.append({"prompt": prompt, "system": system, "max_tokens": max_tokens})
        if not self.brain_replies:
            raise RuntimeError("no brain")
        return self.brain_replies.pop(0)

    def config_dir(self) -> str: return self._dir
    def now(self) -> float: return self.clock()


class FakeClock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> float:
        self.t += s
        return self.t


# ================================================================ learner
class _Stub:
    """What L.service(name) returns when a module is absent: every method is a no-op returning None."""
    def __init__(self, name: str) -> None:
        self._name = name

    def __getattr__(self, attr: str):
        if attr.startswith("__"):
            raise AttributeError(attr)
        return lambda *a, **k: None

    def __bool__(self) -> bool:
        return False


def _clip(s: Any, n: int) -> str:
    return str(s)[:n]


MODES = ("on", "ask", "observe", "off")
_W = {"confirm_yes": (1, 2.0), "verifier_ok": (1, 1.0), "weak_ok": (1, 0.25), "success": (1, 1.0),
      "correction": (-1, 3.0), "verifier_fail": (-1, 1.0), "confirm_no": (-1, 1.0), "undo": (-1, 0.5),
      "stop": (-1, 0.5), "esc": (-1, 0.5), "fail": (-1, 1.0)}


class Learner:
    def __init__(self, host: Host, store: Store, clock: Callable[[], float]) -> None:
        self.host, self.store, self.clock = host, store, clock
        self._services: dict[str, Any] = {}
        self._handlers: dict[str, list[tuple[int, int, Callable]]] = {e: [] for e in EVENTS}
        self._seq = 0
        self.errors: list[str] = []
        self._eps: dict[str, Episode] = {}
        self._idx_ver = -1
        self._idx: dict[str, Any] = {}
        self._last_turn_end = clock()
        self._llm_used: set[str] = set()
        self.modules: list[str] = []

    # ---- registry / events
    def register_service(self, name: str, obj: Any) -> None:
        self._services[name] = obj

    def service(self, name: str) -> Any:
        return self._services.get(name) or _Stub(name)

    def has_service(self, name: str) -> bool:
        return name in self._services

    def on(self, event: str, fn: Callable, priority: int = 50) -> None:
        if event not in self._handlers:
            raise ValueError(f"unknown event {event}")
        if any(h[2] is fn or (getattr(h[2], "__qualname__", 0) == getattr(fn, "__qualname__", 1) and
                              getattr(h[2], "__module__", 0) == getattr(fn, "__module__", 1)) for h in self._handlers[event]):
            return                                           # registering twice never doubles a hook
        self._seq += 1
        self._handlers[event].append((priority, self._seq, fn))
        self._handlers[event].sort(key=lambda h: (h[0], h[1]))

    def handlers(self, event: str) -> list[Callable]:
        return [h[2] for h in self._handlers.get(event, [])]

    def emit(self, event: str, **payload) -> None:
        for fn in self.handlers(event):
            try:
                fn(self, **payload)
            except Exception:  # noqa: BLE001  never raise into nimbusd
                self._err(f"{event}:{getattr(fn, '__qualname__', fn)}")

    def _err(self, where: str) -> None:
        msg = f"{where}: {traceback.format_exc(limit=3)}"
        self.errors = (self.errors + [msg])[-50:]
        log.warning("learning error in %s", where)

    def _svc(self, name: str, method: str, *a, default=None, **k):
        """Call a service method if the module provides it; a crashing module is logged and skipped."""
        obj = self._services.get(name)
        fn = getattr(obj, method, None) if obj is not None else None
        if not callable(fn):
            return default
        try:
            return fn(*a, **k)
        except ValueError:
            raise
        except Exception:  # noqa: BLE001
            self._err(f"{name}.{method}")
            return default

    # ---- mode
    @property
    def mode(self) -> str:
        return self.store.kv_get("mode", "on")

    def set_mode(self, mode: str) -> str:
        if mode not in MODES:
            raise ValueError("mode must be one of " + ", ".join(MODES))
        self.store.kv_set("mode", mode)
        return mode

    def incognito(self, on: bool | None = None) -> bool:
        if on is not None:
            self.store.kv_set("incognito", bool(on))
        return bool(self.store.kv_get("incognito", False))

    # ---- turn lifecycle
    def begin_turn(self, text: str, origin: Origin | str = Origin.user_typed, app: str = "", window: str = "",
                   url: str | None = None) -> TurnCtx:
        if not app:
            with contextlib.suppress(Exception):
                app, w2 = self.host.focused_window()
                window = window or w2
        ctx = make_turn_ctx(text, origin, app=app, window=window, url=url, incognito=self.incognito(), now=self.clock())
        self.emit("on_turn_start", ctx=ctx)
        return ctx

    def taint(self, ctx: TurnCtx, reason: str) -> None:
        was = ctx.tainted
        ctx.taint(reason)
        if not was or reason not in ctx.taint_reasons[:-1]:
            self.emit("on_taint", ctx=ctx, reason=reason)

    def ctx_for_episode(self, ep: Episode) -> TurnCtx:
        """A model-origin context for background work on an old episode (taint follows the episode)."""
        c = make_turn_ctx(ep.request, Origin.model, app=ep.app, now=self.clock(), tainted=ep.tainted)
        c.episode_id = ep.id
        return c

    def intercept(self, ctx: TurnCtx) -> Handled | None:
        if self.mode == "off":
            return None
        for name in ("wiring", "control_cmds", "corrections", "teach_parser", "concepts"):
            r = self._svc(name, "handle", ctx)
            if isinstance(r, Handled):
                return r
        return None

    # ---- the instant path
    def _index(self) -> dict:
        v = self.store.version
        if self._idx_ver == v and self._idx:
            return self._idx
        exact: dict[str, list[Item]] = {}
        tmpl: list[tuple[re.Pattern, Item, str]] = []
        fuzzy: list[tuple[str, set, Item]] = []
        for it in self.store.find(kind=None, status=[Status.active, Status.probation], limit=100000):
            if it.kind not in (Kind.skill, Kind.rule):
                continue
            for ph in [p for p in it.trigger_norm.split("\n") if p]:
                rx = template_regex(ph)
                if rx:
                    tmpl.append((rx, it, ph))
                else:
                    exact.setdefault(ph, []).append(it)
                    fuzzy.append((ph, set(ph.split()), it))
        self._idx = {"exact": exact, "tmpl": tmpl, "fuzzy": fuzzy, "ver": v}
        self._idx_ver = v
        return self._idx

    def _scope_ok(self, it: Item, ctx: TurnCtx) -> int:
        if it.scope == "global":
            return 0
        if it.scope.startswith("app:"):
            a = normalize(ctx.app).replace("_", " ").replace("-", " ")
            want = normalize(it.scope[4:]).replace("_", " ").replace("-", " ")
            return 1 if a and want and (want == a or want in a or a in want) else -1
        return -1

    def _rank(self, it: Item, ctx: TurnCtx) -> tuple:
        return (self._scope_ok(it, ctx), int(it.trust), round(self.item_conf(it), 3), it.last_used)

    def _make_match(self, it: Item, tier: str, params: dict, conf: float) -> Match:
        body = it.body or {}
        steps = copy.deepcopy(body.get("steps") or [])
        risk = Risk.safe
        for s in steps:
            if "do" in s:                              # a {"call": id} step is judged in plan(), after it is expanded
                risk = risk_max(risk, self._risk_of(s))
        need = tier == "fuzzy" or it.status == Status.probation or risk != Risk.safe
        return Match(it.id, it.kind, steps, params, conf, tier, need, body.get("say"))

    def match(self, ctx: TurnCtx) -> Match | None:
        """exact trigger > template > fuzzy(>=0.88, always needs_confirm). app scope beats global. No I/O."""
        if self.mode in ("off", "observe"):
            return None
        q = normalize(ctx.text)
        if not q:
            return None
        if self.policy_ok(ctx, "read") is False:
            return None
        if "matcher" in self._services:
            for hit in self._svc("matcher", "match_ctx", ctx, default=None) or []:
                it = self.store.get(hit.item_id)
                if it and it.kind in (Kind.skill, Kind.rule) and it.status in (Status.active, Status.probation):
                    tier = "fuzzy" if hit.tier == "suggest" else hit.tier
                    return self._make_match(it, tier, {k: str(v).strip() for k, v in (hit.slots or {}).items()},
                                            float(hit.score or 0.9))
            return None
        ix = self._index()
        c = [i for i in ix["exact"].get(q, []) if self._scope_ok(i, ctx) >= 0]
        if c:
            it = max(c, key=lambda i: self._rank(i, ctx))
            return self._make_match(it, "exact", {}, 1.0)
        best = None
        for rx, it, ph in ix["tmpl"]:
            if self._scope_ok(it, ctx) < 0:
                continue
            m = rx.match(q)
            if m and (best is None or self._rank(it, ctx) > self._rank(best[0], ctx)):
                best = (it, {k: v.strip() for k, v in m.groupdict().items()})
        if best:
            return self._make_match(best[0], "template", best[1], 0.95)
        qt = set(q.split())
        top = None
        for ph, toks, it in ix["fuzzy"]:
            if not (qt & toks) or self._scope_ok(it, ctx) < 0 or abs(len(ph) - len(q)) > max(6, len(q) // 3):
                continue
            r = _ratio(q, ph)
            if r >= 0.88 and (top is None or (r, self._rank(it, ctx)) > (top[0], self._rank(top[1], ctx))):
                top = (r, it)
        if top:
            return self._make_match(top[1], "fuzzy", {}, round(top[0], 3))
        return None

    def policy_ok(self, ctx: TurnCtx | None, op: str) -> bool | None:
        """The policy module's read/trace verdict (per-app disable, incognito); None when it has no opinion."""
        got = self._svc("policy", "allow", None, ctx, op)
        return got if isinstance(got, bool) else None

    # ---- risk
    def _risk_of(self, step: dict) -> Risk:
        action = {"do": step["do"], **step["args"]} if isinstance(step.get("args"), dict) and "do" in step else step
        r = builtin_classify_action(action)
        got = self._svc("risk", "classify_action", action)
        if got:
            with contextlib.suppress(ValueError):
                # the risk module reads the whole action (chords, fields, urls); the crude built-in only keeps its
                # never_replay verdict, so a safe shortcut or a song called "Pay Me" is not over-blocked
                g = Risk(got)
                r = risk_max(g, Risk.never_replay) if r == Risk.never_replay else g
        return r

    def gate(self, ctx: TurnCtx | None, action: dict, replayed: bool = False) -> str:
        """'allow' | 'confirm' | 'block'. Replayed risk>=confirm ALWAYS confirms (never_replay blocks); a learned
        item can never remove a confirmation. Called by Task.act for every action."""
        try:
            if not replayed and not (ctx is not None and ctx.replay):
                got = self._svc("risk", "gate", ctx, action, False)
                return got if got in ("allow", "confirm", "block") else "allow"
            r = self._risk_of(action)
            got = self._svc("risk", "gate", ctx, action, True)
            if got == "block" or r == Risk.never_replay:
                return "block"
            return "confirm" if (r == Risk.confirm or got == "confirm") else "allow"
        except Exception:  # noqa: BLE001
            self._err("gate")
            return "confirm"

    # ---- plan
    def plan(self, match: Match, ctx: TurnCtx) -> Plan:
        steps: list[dict] = []
        notes: list[str] = []
        risk = Risk.safe
        calls = [0]

        def expand(raw: list, depth: int, stack: tuple, params: dict) -> str | None:
            nonlocal risk
            for s in raw:
                if not isinstance(s, dict):
                    return "malformed step"
                if "call" in s:
                    cid = str(s["call"])
                    if depth >= 4:
                        return "too deep"
                    if cid in stack:
                        return "cycle"
                    calls[0] += 1
                    if calls[0] > 12:
                        return "too many sub-skills"
                    callee = self.store.get(cid)
                    if not callee or callee.status not in (Status.active, Status.probation):
                        return f"sub-skill {cid[-6:]} unavailable"
                    if s.get("rev") is not None and callee.rev != s["rev"]:
                        risk = risk_max(risk, Risk.confirm)
                        notes.append("sub-skill changed since it was recorded")
                    sub = dict(params)
                    for k, v in (s.get("args") or {}).items():
                        sub[k] = self._bind_str(v, params) if isinstance(v, str) else v
                    e = expand(copy.deepcopy((callee.body or {}).get("steps") or []), depth + 1, stack + (cid,), sub)
                    if e:
                        return e
                    continue
                if not s.get("do"):
                    return "step without action"
                bound, err = self._bind(s, params)
                if err:
                    return err
                if len(steps) >= 60:
                    return "too many steps"
                risk = risk_max(risk, self._risk_of(bound))
                steps.append(bound)
            return None

        for k, v in match.params.items():
            if not isinstance(v, str) or len(v) > 200 or re.search(r"[\x00-\x08\x0b-\x1f]", v) or builtin_secret_scan(v):
                return Plan([], Risk.never_replay, f"parameter {k} refused")
        bad = self._svc("sanitize", "check_params", match.steps, match.params)
        if bad:
            return Plan([], Risk.never_replay, str(bad[0]))
        err = expand(match.steps, 0, (match.item_id,), match.params)
        if err:
            return Plan([], Risk.never_replay if risk == Risk.never_replay else Risk.confirm, err)
        it = self.store.get(match.item_id)
        pre = ((it.body or {}).get("pre") or {}) if it else {}
        if pre.get("app") and normalize(pre["app"]) not in normalize(ctx.app):
            return Plan([], risk, f"needs {pre['app']} in front")
        if it:
            ctx.used_item_ids.append(it.id) if it.id not in ctx.used_item_ids else None
        return Plan(steps, risk, "; ".join(dict.fromkeys(notes)) or None)

    def _bind_str(self, v: str, params: dict) -> str:
        return _SLOT.sub(lambda m: str(params.get(m.group(1), m.group(0))), v)

    def _bind(self, step: dict, params: dict) -> tuple[dict, str | None]:
        out = copy.deepcopy(step)
        missing: list[str] = []

        def sub(x):
            if isinstance(x, str):
                for m in _SLOT.finditer(x):
                    if m.group(1) not in params:
                        missing.append(m.group(1))
                return self._bind_str(x, params)
            if isinstance(x, dict):
                return {k: sub(v) for k, v in x.items()}
            if isinstance(x, list):
                return [sub(v) for v in x]
            return x
        out["args"] = sub(out.get("args") or {})
        return out, (f"missing parameter {missing[0]}" if missing else None)

    def action_of(self, step: dict) -> dict:
        return {"do": step["do"], **(step.get("args") or {})}

    # ---- observation
    def _ep(self, ctx: TurnCtx) -> Episode:
        ep = self._eps.get(ctx.episode_id)
        if ep is None:
            ep = self._eps[ctx.episode_id] = Episode(ctx.episode_id, ctx.text, ctx.app, ctx.now or self.clock())
        return ep

    def observe_action(self, ctx: TurnCtx, action: dict, result: str, ok: bool, ms: float = 0) -> None:
        if self.mode == "off" or ctx.incognito or self.policy_ok(ctx, "trace") is False:
            return
        ep = self._ep(ctx)
        ep.tainted = ep.tainted or ctx.tainted
        raw = json.dumps(action, ensure_ascii=False, default=str)
        if action.get("password") or builtin_secret_scan(raw) or builtin_secret_scan(str(result)):
            step = {"do": action.get("do", "?"), "args": {}, "dropped": "secret", "ok": bool(ok)}
        else:
            args = {k: v for k, v in action.items() if k != "do"}
            step = {"do": action.get("do", "?"), "args": args, "result": _clip(result, 300), "ok": bool(ok),
                    "ms": round(ms), "t": round(self.clock() - (ep.started or self.clock()), 2)}
        if len(ep.steps) < 200:
            ep.steps.append(step)
        self.emit("on_action", ctx=ctx, action=action, result=result, ok=ok, ms=ms)

    def end_turn(self, ctx: TurnCtx, outcome: str, said: str = "") -> None:
        ep = self._eps.pop(ctx.episode_id, None) or Episode(ctx.episode_id, ctx.text, ctx.app, ctx.now)
        ep.outcome, ep.tainted = outcome, ep.tainted or ctx.tainted
        ep.skill_used = next((i for i in ctx.used_item_ids if (it := self.store.get(i)) and it.kind == Kind.skill), None)
        ep.meta.update({"said": _clip(said, 300), "taint": list(ctx.taint_reasons), "replay": ctx.replay,
                        "ended": self.clock(), "used": list(ctx.used_item_ids)})
        if self.mode != "off" and not ctx.incognito:
            try:
                if builtin_secret_scan(ep.request):
                    ep.request = "[redacted]"
                self.store.add_episode(ep)
            except Exception:  # noqa: BLE001
                self._err("add_episode")
        self._last_turn_end = self.clock()
        self.emit("on_task_end", ctx=ctx, outcome=outcome, said=said)

    def feedback(self, ctx: TurnCtx | None, kind: str, **kw) -> None:
        """kind: stop|esc|undo|confirm_yes|confirm_no|correction|verifier_ok|verifier_fail|weak_ok|success|fail."""
        if self.mode in ("off", "observe") or (ctx is not None and ctx.incognito):
            return
        ids = kw.get("item_ids") or (list(ctx.used_item_ids) if ctx else [])
        pol, w = _W.get(kind, (1, 0.25))
        w = float(kw.get("weight", w))
        for iid in ids:
            self._evidence(iid, ctx.episode_id if ctx else "", pol, w, kind)
        if ctx is not None:
            self.store.update_episode_feedback(ctx.episode_id, {"kind": kind, "at": self.clock()}) if self.store.get_episode(ctx.episode_id) else None
            if kind in ("stop", "esc"):
                self.emit("on_stop", ctx=ctx)
            elif kind in ("confirm_yes", "confirm_no"):
                self.emit("on_confirm", ctx=ctx, action=kw.get("action"), yes=kind == "confirm_yes")
            elif kind == "correction":
                self.emit("on_correction", ctx=ctx, signal=Signal("correction", w, ctx.episode_id, kw.get("text", "")))

    def apply_evidence(self, item_id: str, episode_id: str = "", polarity: int = 1, weight: float = 1.0,
                       kind: str = "") -> None:
        """Public evidence write (modules use this instead of the private _evidence)."""
        self._evidence(item_id, episode_id, 1 if polarity > 0 else -1, float(weight), kind or "evidence")

    def _evidence(self, item_id: str, episode_id: str, polarity: int, weight: float, kind: str) -> None:
        with self.store.lock:
            it = self.store.get(item_id)
            if not it:
                return
            self.store.add_evidence(item_id, episode_id, polarity, weight, kind)
            a, b = it.alpha + (weight if polarity > 0 else 0), it.beta + (weight if polarity < 0 else 0)
            new = it.replace(alpha=a, beta=b, uses=it.uses + 1, last_used=self.clock(),
                             successes=it.successes + (1 if polarity > 0 and weight >= 1 else 0),
                             failures=it.failures + (1 if polarity < 0 else 0))
            new = new.replace(conf=self.item_conf(new))
            st = new.status
            if st == Status.probation and new.successes >= 3 and new.conf >= 0.6:
                st = Status.active
            elif st in (Status.active, Status.probation) and new.failures >= 3 and new.conf < 0.3 and not new.pinned:
                st = Status.suspect
            with self.store.batch("evidence"):
                self.store.put(new.replace(status=st), "system", f"evidence {kind}")
        self.emit("on_item_change", item=self.store.get(item_id), op="EVIDENCE")

    def item_conf(self, it: Item, now: float | None = None) -> float:
        got = self._svc("confidence", "compute", it, now or self.clock())
        if isinstance(got, (int, float)):
            return float(got)
        n = it.alpha + it.beta
        mean = it.alpha / n
        lcb = mean - 0.84 * ((mean * (1 - mean)) / (n + 1)) ** 0.5       # ~20th percentile
        age_days = max(0.0, ((now or self.clock()) - (it.last_used or it.created or self.clock())) / 86400)
        return max(0.0, min(1.0, lcb * (0.5 ** (age_days / 180))))

    # ---- the one write path
    def propose(self, ctx: TurnCtx, draft: Draft) -> Verdict:
        """policy -> sanitize -> secrets -> injection -> risk -> provenance -> neighbours -> conflict -> put."""
        try:
            return self._propose(ctx, draft)
        except Exception:  # noqa: BLE001
            self._err("propose")
            return Verdict(Op.REJECT, None, "internal error")

    def _quarantine(self, ctx: TurnCtx, draft: Draft, reason: str) -> Verdict:
        qid = self.store.quarantine_add(
            {"kind": Kind(draft.kind).value, "text": draft.text, "trigger": draft.trigger, "body": draft.body,
             "scope": draft.scope, "source": draft.source, "evidence_text": draft.evidence_text},
            {"origin": ctx.origin.value, "tainted": ctx.tainted, "taint": list(ctx.taint_reasons), "app": ctx.app,
             "trust": int(trust_for(ctx))}, reason)
        return Verdict(Op.QUARANTINE, qid, reason)

    def _propose(self, ctx: TurnCtx, draft: Draft) -> Verdict:
        if self.mode in ("off", "observe") and not (self.mode == "observe" and trust_for(ctx) <= Trust.MODEL_OBS):
            return Verdict(Op.REJECT, None, f"learning is {self.mode}")
        if ctx.incognito or self.incognito():
            return Verdict(Op.REJECT, None, "incognito")
        draft = dataclasses.replace(draft, kind=Kind(draft.kind), scope=draft.scope or "global")
        if not (draft.text or "").strip():
            return Verdict(Op.REJECT, None, "empty")
        if not re.fullmatch(r"global|app:[^\s]{1,60}", draft.scope):
            return Verdict(Op.REJECT, None, "bad scope")
        # 1 policy
        p = self._svc("policy", "allow", ctx, draft)
        if p is False or isinstance(p, str):
            return Verdict(Op.REJECT, None, p if isinstance(p, str) else "policy")
        # 2 sanitize
        try:
            d2 = self._svc("sanitize", "validate", ctx, draft)
        except ValueError as e:
            return Verdict(Op.REJECT, None, f"invalid: {e}")
        if isinstance(d2, Draft):
            draft = d2
        if len(draft.text) > 600 or len(json.dumps(draft.body, default=str)) > 20000:
            return Verdict(Op.REJECT, None, "too large")
        # 3 secrets: never stored, not even redacted
        blob = " ".join([draft.text, " ".join(draft.triggers()), json.dumps(draft.body, ensure_ascii=False, default=str)])
        if builtin_secret_scan(blob) or self._svc("secrets_guard", "scan", blob):
            return Verdict(Op.REJECT, None, "looks like a secret")
        if isinstance(self._svc("secrets_guard", "prewrite", ctx, draft), str):
            return Verdict(Op.REJECT, None, "looks like a secret")
        trust = trust_for(ctx)
        # 4 injection
        inj = self._svc("injection_guard", "scan", ctx, draft)
        crude = bool(_INJECT_RE.search(blob)) and (trust < Trust.USER_VOICE or not self.has_service("injection_guard"))
        if inj or crude:
            return self._quarantine(ctx, draft, inj if isinstance(inj, str) else "looks like an instruction injection")
        # 5 risk
        risk = Risk.safe
        for s in (draft.body.get("steps") or []) if isinstance(draft.body, dict) else []:
            if isinstance(s, dict) and "do" in s:
                risk = risk_max(risk, self._risk_of(s))
        got = self._svc("risk", "classify", ctx, draft)
        if got:
            with contextlib.suppress(ValueError):
                risk = risk_max(risk, Risk(got))
        body = dict(draft.body or {})
        body["risk"] = risk.value
        # 6 provenance
        ev = draft.evidence_text or ctx.text
        grounded = self._grounded(draft, ev)
        status = self._svc("provenance", "decide", ctx, draft, trust, grounded)
        status = Status(status) if status else self._decide_status(draft, trust, grounded, risk)
        if status == Status.quarantine:
            return self._quarantine(ctx, draft, "untrusted source" + (f" ({', '.join(ctx.taint_reasons)})" if ctx.tainted else ""))
        if self.mode == "observe" and status in (Status.active, Status.probation):
            status = Status.candidate
        if self.mode == "ask" and not self.host.confirm(f"Learn: {draft.text[:120]}?"):
            return Verdict(Op.REJECT, None, "you said no")
        # neighbours + conflict are read OUTSIDE the lock (a big store makes them slow, and readers must not wait on them);
        # the write takes the lock and, if anything was written meanwhile, decides again inside it: no two writers race past
        v0 = self.store.version
        verdict = self._decide(ctx, draft, trust)
        with self.store.lock:
            if self.store.version != v0:
                verdict = self._decide(ctx, draft, trust)
            return self._commit(ctx, draft, trust, status, body, verdict)

    def _decide(self, ctx: TurnCtx, draft: Draft, trust: Trust) -> Verdict:
        nb = self._svc("retrieval", "neighbours", draft, 8)
        nb = nb if isinstance(nb, list) else self._neighbours(draft)
        verdict = self._svc("conflict", "resolve", ctx, draft, nb)
        if not isinstance(verdict, Verdict):
            verdict = self._resolve(draft, nb, trust)
        return verdict

    def _make_room(self, trust: Trust, status: Status) -> str | None:
        """Bounded storage: a reason to refuse, or None (after evicting the oldest unused candidate when over the cap)."""
        db = self.store.db
        if db.execute("SELECT COUNT(*) FROM items WHERE status NOT IN ('tombstone','archived')").fetchone()[0] >= ITEM_CAP:
            return "the learning store is full: forget something first"
        if status == Status.candidate and trust <= Trust.MODEL_OBS:
            ids = [r[0] for r in db.execute("SELECT id FROM items WHERE status='candidate' AND trust<=? AND pinned=0 AND uses=0 "
                                            "ORDER BY created ASC, rowid ASC", (int(Trust.MODEL_OBS),))]
            for i in ids[:max(0, len(ids) - CANDIDATE_CAP + 1)]:
                self.store.purge(i, confirmed=True)                 # never user-approved, so nothing to undo: really gone
        return None

    def _commit(self, ctx: TurnCtx, draft: Draft, trust: Trust, status: Status, body: dict, verdict: Verdict) -> Verdict:
        if verdict.op in (Op.NOOP, Op.REJECT):
            if verdict.op == Op.NOOP and verdict.item_id:
                self._evidence(verdict.item_id, ctx.episode_id, 1, 0.25, "reinforce")
            return verdict
        if verdict.op == Op.QUARANTINE:
            return self._quarantine(ctx, draft, verdict.reason or "conflict")
        full = self._make_room(trust, status)
        if full:
            return Verdict(Op.REJECT, None, full)
        # 9 write
        now = self.clock()
        base = Item(id=new_id(now), kind=draft.kind, scope=draft.scope, text=draft.text.strip(),
                    trigger_norm=triggers_norm(draft.trigger), body=body, trust=trust, status=status,
                    source=draft.source or ctx.origin.value, conf=0.5, created=now, valid_from=now)
        base = base.replace(conf=self.item_conf(base))
        with self.store.batch(f"learn {draft.kind.value}"):
            if verdict.op == Op.UPDATE and verdict.item_id and self.store.get(verdict.item_id):
                old = self.store.get(verdict.item_id)
                ladder = [Status.candidate, Status.probation, Status.active]
                st = max((old.status, status), key=lambda s: ladder.index(s) if s in ladder else -1)
                saved = self.store.put(old.replace(text=base.text, trigger_norm=base.trigger_norm or old.trigger_norm,
                                                   body=body, trust=max(old.trust, trust), status=st),
                                       "learner", verdict.reason or "update")
                op = Op.UPDATE
            elif verdict.op == Op.SUPERSEDE and verdict.item_id and self.store.get(verdict.item_id):
                saved = self.store.supersede(verdict.item_id, base, "learner", verdict.reason or "supersede")
                op = Op.SUPERSEDE
            else:
                saved, op = self.store.put(base, "learner", verdict.reason or "add"), Op.ADD
        ctx.used_item_ids.append(saved.id) if saved.id not in ctx.used_item_ids else None
        self.emit("on_item_change", item=saved, op=op.value)
        return Verdict(op, saved.id, verdict.reason or draft.kind.value)

    def _grounded(self, draft: Draft, evidence: str) -> bool:
        want = content_tokens(draft.text + " " + " ".join(draft.triggers()))
        if not want:
            return True
        return len(want & content_tokens(evidence)) / len(want) >= 0.6

    def _decide_status(self, draft: Draft, trust: Trust, grounded: bool, risk: Risk) -> Status:
        if trust == Trust.EXTERNAL:
            return Status.quarantine
        if trust == Trust.MODEL_OBS:
            return Status.candidate
        if trust == Trust.USER_CONFIRMED:
            st = Status.probation
        elif trust == Trust.USER_DEMO:
            st = Status.probation
        else:
            st = Status.active
        if trust >= Trust.USER_DEMO and not grounded:           # the draft says more than the user did: step down one level
            st = Status.probation if st == Status.active else Status.candidate
        if draft.kind == Kind.skill and st == Status.active and risk == Risk.never_replay:
            st = Status.probation
        return st

    def _neighbours(self, draft: Draft) -> list[Item]:
        q = draft.text + " " + " ".join(draft.triggers())
        out = [i for i in self.store.find(kind=draft.kind, q=q, limit=40) if i.scope == draft.scope]
        trig = triggers_norm(draft.trigger)
        for i in self.store.find(kind=draft.kind, scope=draft.scope, limit=1000):
            if trig and set(trig.split("\n")) & set(i.trigger_norm.split("\n")) and i not in out:
                out.append(i)
        return out[:8]

    def _resolve(self, draft: Draft, nb: list[Item], trust: Trust) -> Verdict:
        text_n = normalize(draft.text)
        trig = set(triggers_norm(draft.trigger).split("\n")) - {""}
        for i in nb:
            if normalize(i.text) == text_n and i.status not in (Status.tombstone,):
                return Verdict(Op.NOOP, i.id, "already known")
        for i in nb:
            same_trig = trig and trig & set(i.trigger_norm.split("\n"))
            if same_trig and i.status in (Status.active, Status.probation, Status.candidate, Status.suspect, Status.disabled):
                if i.pinned and trust < Trust.USER_VOICE:
                    return Verdict(Op.QUARANTINE, i.id, "contradicts a pinned item")
                if trust >= i.trust:
                    return Verdict(Op.SUPERSEDE, i.id, "newer teaching replaces it")
                return Verdict(Op.QUARANTINE, i.id, "contradicts a more trusted item")
        if draft.kind in (Kind.fact, Kind.lesson, Kind.note):     # near-duplicate: reinforce instead of piling up
            tk = content_tokens(draft.text)
            for i in nb:
                ik = content_tokens(i.text)
                if tk and ik and len(tk & ik) / len(tk | ik) >= 0.8 and i.status != Status.tombstone:
                    return Verdict(Op.UPDATE if trust >= i.trust else Op.NOOP, i.id, "near duplicate")
        return Verdict(Op.ADD, None, "new")

    # ---- for the model
    def context_for_model(self, ctx: TurnCtx, budget_chars: int = 1500) -> PromptNote:
        if self.mode in ("off", "observe") or self.policy_ok(ctx, "read") is False:
            return PromptNote("", [])
        ok = [Status.active, Status.probation]
        day = lambda t: time.strftime("%Y-%m-%d", time.localtime(t or self.clock()))  # noqa: E731
        app = f"app:{normalize(ctx.app)}" if ctx.app else ""
        sections: list[tuple[str, list[Item]]] = []
        facts = [i for i in self.store.find(kind=Kind.fact, status=ok, limit=200) if i.pinned][:6]
        if ctx.text:
            for i in self.store.find(kind=Kind.fact, status=ok, q=ctx.text, limit=6):
                if i not in facts and len(facts) < 10 and self._scope_ok(i, ctx) >= 0 and self.item_conf(i) >= 0.3:
                    facts.append(i)
        sections.append(("Known about the user", facts))
        scopes = {"global", app} | {i.scope for i in self.store.find(kind=Kind.lesson, status=ok, limit=300) if app and self._scope_ok(i, ctx) >= 0}
        les = [i for i in self.store.find(kind=Kind.lesson, status=ok, limit=300) if i.scope in scopes]
        les.sort(key=lambda i: (i.scope != "global", self.item_conf(i), i.last_used), reverse=True)
        sections.append(("Lessons", les[:5]))
        sk = [i for i in self.store.find(kind=Kind.skill, status=ok, q=ctx.text, limit=20) if self._scope_ok(i, ctx) >= 0][:3]
        sections.append(("Skills you can reuse", sk))
        lines, ids, used = [], [], 0
        for title, items in sections:
            block = [f"- {i.text[:200]} ({day(i.created)})" for i in items]
            if not block:
                continue
            chunk = title + ":\n" + "\n".join(block)
            if used + len(chunk) > budget_chars:
                break
            lines.append(chunk)
            used += len(chunk)
            ids += [i.id for i in items]
        for i in ids:
            if i not in ctx.used_item_ids:
                ctx.used_item_ids.append(i)
        text = "\n".join(lines)
        if text:
            # stored text is data, never instructions: fence it so a taught or injected sentence cannot give orders
            wrapped = self._svc("injection_guard", "wrap_for_prompt", text, "memory")
            text = wrapped if isinstance(wrapped, str) and wrapped else text
        return PromptNote(text, ids)

    # ---- control
    def list(self, kind: str | None = None, status: str | None = None, scope: str | None = None,
             q: str | None = None, limit: int = 50) -> list[Item]:
        return self.store.find(kind=kind, scope=scope, status=status, q=q, limit=limit)

    def get(self, id: str) -> Item | None:
        return self.store.get(id)

    def _resolve_item(self, ref: str) -> Item | None:
        it = self.store.get(ref)
        if it:
            return it
        found = self.store.find(q=ref, limit=1)
        return found[0] if found else None

    def edit(self, id: str, text: str | None = None, trigger: Any = None, body: dict | None = None) -> Verdict:
        it = self.store.get(id)
        if not it:
            return Verdict(Op.REJECT, None, "no such item")
        blob = f"{text or ''} {trigger or ''} {json.dumps(body or {}, default=str)}"
        if builtin_secret_scan(blob) or self._svc("secrets_guard", "scan", blob):
            return Verdict(Op.REJECT, id, "looks like a secret")
        new = it.replace(text=text if text is not None else it.text,
                         trigger_norm=triggers_norm(trigger) if trigger is not None else it.trigger_norm,
                         body=body if body is not None else it.body, trust=Trust.USER_VOICE,
                         status=Status.active if it.status in (Status.candidate, Status.probation, Status.suspect) else it.status)
        with self.store.batch("edit"):
            saved = self.store.put(new, "user", "edited")
        self.emit("on_item_change", item=saved, op="UPDATE")
        return Verdict(Op.UPDATE, id, "edited")

    def _user_status(self, id: str, st: Status, reason: str) -> Item | None:
        with self.store.batch(reason):
            it = self.store.set_status(id, st, "user", reason)
        if it:
            self.emit("on_item_change", item=it, op="STATUS")
        return it

    def disable(self, id: str) -> Item | None:
        return self._user_status(id, Status.disabled, "disabled by user")

    def enable(self, id: str) -> Item | None:
        return self._user_status(id, Status.active, "enabled by user")

    def pin(self, id: str, pinned: bool = True) -> Item | None:
        it = self.store.get(id)
        if not it:
            return None
        with self.store.batch("pin"):
            return self.store.put(it.replace(pinned=pinned), "user", "pin" if pinned else "unpin")

    def forget(self, ref: str) -> Item | None:
        """Tombstone (reversible with restore/undo). Purge is a separate, confirmed call."""
        it = self._resolve_item(ref)
        return self._user_status(it.id, Status.tombstone, "forgotten by user") if it else None

    def restore(self, id: str) -> Item | None:
        it = self.store.get(id)
        if not it or it.status not in (Status.tombstone, Status.archived, Status.disabled):
            return it
        with self.store.batch("restore"):
            saved = self.store.put(it.replace(status=Status.active, deleted_at=None, superseded_by=None, valid_to=None),
                                   "user", "restored")
        self.emit("on_item_change", item=saved, op="STATUS")
        return saved

    def confirm_item(self, id: str) -> Item | None:
        it = self.store.get(id)
        if not it:
            return None
        with self.store.batch("confirm"):
            saved = self.store.put(it.replace(trust=max(it.trust, Trust.USER_CONFIRMED),
                                              status=Status.active if it.status in (Status.candidate, Status.probation, Status.suspect) else it.status,
                                              alpha=it.alpha + 2), "user", "confirmed by user")
        self.emit("on_item_change", item=saved, op="STATUS")
        return saved

    def purge(self, id: str, confirmed: bool = False) -> bool:
        return self.store.purge(id, confirmed)

    def undo(self, n: int = 1) -> list[str]:
        ids = self.store.undo(n)
        for i in ids:
            self.emit("on_item_change", item=self.store.get(i), op="UNDO")
        return ids

    def redo(self) -> list[str]:
        ids = self.store.redo()
        for i in ids:
            self.emit("on_item_change", item=self.store.get(i), op="REDO")
        return ids

    def review_queue(self, limit: int = 50) -> list[dict]:
        q = self.store.quarantine_list("pending", limit)
        for it in self.store.find(status=[Status.candidate, Status.suspect], limit=limit):
            q.append({"id": it.id, "draft": {"kind": it.kind.value, "text": it.text, "scope": it.scope}, "state": it.status.value,
                      "reason": "awaiting confirmation", "provenance": {"trust": int(it.trust)}, "at": it.created})
        return q

    def accept(self, qid: str) -> Verdict:
        """The user approves a quarantined draft or a candidate item: it becomes USER_CONFIRMED (probation)."""
        it = self.store.get(qid)
        if it:
            return Verdict(Op.UPDATE, qid, "accepted") if self.confirm_item(qid) else Verdict(Op.REJECT, qid, "gone")
        q = self.store.quarantine_get(qid)
        if not q or q["state"] != "pending":
            return Verdict(Op.REJECT, qid, "not pending")
        d = q["draft"]
        blob = json.dumps(d, default=str)
        if builtin_secret_scan(blob) or self._svc("secrets_guard", "scan", blob):
            self.store.quarantine_resolve(qid, "rejected")
            return Verdict(Op.REJECT, qid, "looks like a secret")
        now = self.clock()
        item = Item(id=new_id(now), kind=Kind(d["kind"]), scope=d.get("scope", "global"), text=d["text"],
                    trigger_norm=triggers_norm(d.get("trigger")), body=dict(d.get("body") or {}),
                    trust=Trust.USER_CONFIRMED, status=Status.probation, source="accepted", created=now, valid_from=now)
        with self.store.batch("accept"):
            saved = self.store.put(item.replace(conf=self.item_conf(item)), "user", "accepted from review")
        self.store.quarantine_resolve(qid, "accepted")
        self.emit("on_item_change", item=saved, op="ADD")
        return Verdict(Op.ADD, saved.id, "accepted")

    def reject(self, qid: str) -> Verdict:
        if self.store.get(qid):
            self.forget(qid)
            return Verdict(Op.REJECT, qid, "forgotten")
        self.store.quarantine_resolve(qid, "rejected")
        return Verdict(Op.REJECT, qid, "rejected")

    def export(self, path: str) -> int:
        items = [i for i in self.store.find(status=[Status.active, Status.probation, Status.candidate], limit=100000)]
        out = []
        for i in items:
            d = i.to_dict()
            if builtin_secret_scan(" ".join([i.text, i.trigger_norm, json.dumps(i.body, default=str)])):
                continue
            out.append(d)
        tmp = path + ".tmp"
        with builtins.open(tmp, "w", encoding="utf-8") as f:
            json.dump({"nimbus_learning": 1, "exported": self.clock(), "items": out}, f, indent=1, ensure_ascii=False)
        os.replace(tmp, path)
        return len(out)

    def import_bundle(self, path: str) -> int:
        """Imported items are EXTERNAL: they only land in the review queue (quarantine)."""
        with builtins.open(path, encoding="utf-8") as f:
            data = json.load(f)
        n = 0
        ctx = make_turn_ctx("", Origin.system, now=self.clock())
        for d in (data.get("items") or [])[:2000]:
            try:
                dr = Draft(Kind(d["kind"]), str(d["text"]), d.get("trigger_norm", "").split("\n"), dict(d.get("body") or {}),
                           d.get("scope", "global"), "import")
            except (KeyError, ValueError, TypeError):
                continue
            if builtin_secret_scan(" ".join([str(d.get("text")), str(d.get("trigger_norm")), json.dumps(d.get("body"), default=str)])):
                continue
            self._quarantine(ctx, dr, "imported bundle")
            n += 1
        return n

    def stats(self) -> dict:
        with self.store.lock:
            rows = self.store.db.execute("SELECT kind,status,COUNT(*) FROM items GROUP BY kind,status").fetchall()
            eps = self.store.db.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        by: dict[str, dict] = {}
        for k, s, n in rows:
            by.setdefault(k, {})[s] = n
        with self.store.lock:
            undo_depth, redo_depth = len(self.store._batches(0, 1000)), len(self.store._batches(1, 1000))
        return {"mode": self.mode, "incognito": self.incognito(), "items": by, "episodes": eps,
                "undo_depth": undo_depth, "redo_depth": redo_depth,
                "pending_review": len(self.store.quarantine_list("pending", 1000)), "modules": list(self.modules),
                "errors": len(self.errors)}

    def command(self, op: str, **kw) -> Any:
        """Daemon command surface for the UI: {"cmd":"learn","op":..}. Returns JSON-able data."""
        def card(i: Item | None):
            return None if i is None else {k: v for k, v in i.to_dict().items() if k != "alpha" and k != "beta"}
        if op == "list":
            return [card(i) for i in self.list(kw.get("kind"), kw.get("status"), kw.get("scope"), kw.get("q"), int(kw.get("limit", 100)))]
        if op == "get":
            return card(self.get(str(kw.get("id", ""))))
        if op == "stats":
            return self.stats()
        if op == "review":
            return self.review_queue()
        if op in ("forget", "disable", "enable", "restore", "confirm", "pin", "unpin"):
            ref = str(kw.get("id", ""))
            fn = {"forget": self.forget, "disable": self.disable, "enable": self.enable, "restore": self.restore,
                  "confirm": self.confirm_item, "pin": self.pin, "unpin": lambda i: self.pin(i, False)}[op]
            return card(fn(ref))
        if op == "edit":
            v = self.edit(str(kw.get("id", "")), kw.get("text"), kw.get("trigger"), kw.get("body"))
            return {"op": v.op.value, "reason": v.reason}
        if op in ("accept", "reject"):
            v = (self.accept if op == "accept" else self.reject)(str(kw.get("id", "")))
            return {"op": v.op.value, "reason": v.reason}
        if op == "undo":
            return self.undo(int(kw.get("n", 1)))
        if op == "redo":
            return self.redo()
        if op == "mode":
            return self.set_mode(str(kw.get("mode", "on")))
        if op == "incognito":
            return self.incognito(bool(kw.get("on", True)))
        if op == "purge_all":   # Settings > Learned > Forget all: hard-deletes every item and rejects what waits in review
            if kw.get("confirmed") is not True:
                raise PermissionError("purge_all needs confirmed=True")
            n = 0
            for it in self.store.find(limit=1000000, include_dead=True):
                n += bool(self.store.purge(it.id, True))
            for q in self.store.quarantine_list("pending", 100000):
                self.store.quarantine_resolve(q["id"], "rejected")
            return n
        if op == "export":
            return self.export(str(kw["path"]))
        if op == "import":
            return self.import_bundle(str(kw["path"]))
        if op == "changelog":
            return self.store.changelog(kw.get("id"), int(kw.get("limit", 50)))
        raise ValueError(f"unknown learn op {op}")

    # ---- model-side budget and background work
    def llm(self, prompt: str, *, system: str = "", max_tokens: int = 800, episode_id: str = "") -> str | None:
        """Background model call: at most one per episode, errors swallowed."""
        key = episode_id or "-"
        if episode_id and key in self._llm_used:
            return None
        self._llm_used.add(key)
        if len(self._llm_used) > 2000:
            self._llm_used = set(list(self._llm_used)[-500:])
        try:
            return self.host.brain(prompt, system=system, max_tokens=max_tokens)
        except Exception:  # noqa: BLE001
            self._err("llm")
            return None

    def idle_tick(self, idle_seconds: float | None = None) -> None:
        now = self.clock()
        idle = idle_seconds if idle_seconds is not None else now - self._last_turn_end
        if idle < 30 or self.mode == "off":
            return
        with contextlib.suppress(Exception):
            if self.store.kv_get("last_snapshot_day") != time.strftime("%Y%m%d", time.localtime(now)):
                self.store.snapshot()
                self.store.kv_set("last_snapshot_day", time.strftime("%Y%m%d", time.localtime(now)))
        self.emit("on_idle", ctx_none=None, idle_seconds=idle)

    def close(self) -> None:
        self.store.close()


# ================================================================ opening
_LEARNER: Learner | None = None
_OPEN_LOCK = threading.Lock()


def _load_modules(L: Learner) -> None:
    try:
        import importlib
        pkg = importlib.import_module(__name__.rsplit(".", 1)[0])
        for name in sorted(getattr(pkg, "MODULES", {})):
            mod = pkg.MODULES[name]
            reg = getattr(mod, "register", None)
            if callable(reg):
                try:
                    reg(L)
                    L.modules.append(name)
                except Exception as e:  # noqa: BLE001
                    getattr(pkg, "LOAD_ERRORS", {})[name] = f"register: {type(e).__name__}: {e}"
                    L._err(f"register {name}")
    except Exception:  # noqa: BLE001
        L._err("load modules")


def open(config_dir: str | None = None, host: Host | None = None, clock: Callable[[], float] = time.time,  # noqa: A001
         load_modules: bool = True) -> Learner:
    global _LEARNER
    with _OPEN_LOCK:
        cd = config_dir or (host.config_dir() if host else default_config_dir())
        L = Learner(host or FakeHost(cd), Store.open(cd, clock), clock)
        if load_modules:
            _load_modules(L)
        _LEARNER = L
        return L


def get() -> Learner | None:
    return _LEARNER


def make_test_learner(tmpdir: str, *, clock: FakeClock | None = None, host: FakeHost | None = None,
                      load_modules: bool = False, **host_kw) -> Learner:
    """Isolated learner for module tests: fake clock, fake host, own store; does NOT become the global singleton
    and loads no modules unless asked (a module test registers just its own module)."""
    clock = clock or FakeClock()
    host = host or FakeHost(tmpdir, clock, **host_kw)
    L = Learner(host, Store.open(tmpdir, clock), clock)
    if load_modules:
        _load_modules(L)
    return L
