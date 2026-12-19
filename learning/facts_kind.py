"""facts_kind: the fact lifecycle as learning items (replaces memory.py fact semantics for NEW writes).

What it fixes versus memory.py:
  * Supersede is decided by ATTRIBUTE KEY (what the fact is about, plus its qualifier), not by word overlap.
    "Prefers Celsius" and "Prefers Fahrenheit for cooking" are different keys (temperature_unit vs
    temperature_unit/cooking), so the second no longer wipes the first. "Prefers Fahrenheit" does replace
    "Prefers Celsius" (same key, different value) and the old one is archived with valid_to set, not deleted.
  * forget('all') no longer wipes everything on a stray word: only the exact word "everything", plus an explicit
    confirm, clears facts, and even then it only tombstones (undo / restore bring them back; never purges).
  * Facts carry time: valid_from / valid_to on the Item and, for "until 2027-01-05" / "for 3 days", in the body.

How a fact becomes a supersede in core: draft_fact() puts a stable key phrase ("fact temperature_unit") in the
Draft trigger. Core's built-in conflict step supersedes an older item with the same trigger when the new trust is
>= the old trust (and quarantines a lower-trust contradiction or one against a pinned fact). So the attribute logic
works with no other module loaded; supersede_on_attribute() / resolve() are the same logic for a conflict module.

Legacy memory.py is wrapped by a guarded adapter. Its word-overlap dedupe and expiry are built elsewhere; this
module only CALLS memory's public functions when they exist (legacy_maintenance) and never reimplements them.
import_legacy() reads memory.json read-only (originals untouched).

Service name: "facts_kind". Imports only core + stdlib.
"""
from __future__ import annotations

import importlib
import json
import os
import functools
import re
import time
from typing import Any

from .core import (Draft, Item, Kind, Op, Origin, Status, Trust, Verdict, builtin_secret_scan, content_tokens,
                   make_turn_ctx, normalize, trust_for)
from . import core as _core

_L = None  # the learner register() was last called with (module-level helpers fall back to core.get())

# ================================================================ attribute extraction
_NEG_RE = re.compile(r"\b(?:no longer|not|never|doesn'?t|does not|don'?t|do not|stopped|hates?|dislikes?|avoids?)\b")
_PRE_QUAL_RE = re.compile(r"^(?:for|when|whenever|while|during)\s+(.+?)\s*,\s*(.+)$")
_SUF_QUAL_RE = re.compile(r"\s+(?:(?:for|when|whenever|while|during)\s+(.+)|(in the (?:morning|evening|afternoon|summer|winter)"
                          r"|on weekends|on weekdays|at work|at home|at night))\s*$")
_QUAL_STOP = {"the", "a", "an", "my", "our", "of"}

_UNITS = {"km": "km", "kilometer": "km", "kilometers": "km", "kilometre": "km", "kilometres": "km",
          "mile": "miles", "miles": "miles", "mi": "miles"}
_VOCAB: list[tuple[str, re.Pattern]] = [
    ("temperature_unit", re.compile(r"\b(celsius|fahrenheit|kelvin)\b")),
    ("distance_unit", re.compile(r"\b(kilometers?|kilometres?|km|miles?)\b")),
    ("time_format", re.compile(r"\b(24[- ]?h(?:ou)?rs?|12[- ]?h(?:ou)?rs?|24h|12h)\b")),
    ("theme", re.compile(r"\b(dark|light) (?:mode|theme)\b")),
]
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("name", re.compile(r"\b(?:name is|goes by|(?:call|calls|called) (?:me|them|him|her)) (.+)$")),
    ("home_location", re.compile(r"\b(?:lives?|living|based|located|resides?) in (.+)$")),
    ("employer", re.compile(r"\bworks? (?:at|for) (.+)$")),
    ("job_title", re.compile(r"\bworks? as (?:an? )?(.+)$")),
    ("email", re.compile(r"\bemail(?: address)? is (.+)$")),
    ("birthday", re.compile(r"\bbirthday is (?:on )?(.+)$|\bborn on (.+)$")),
    ("timezone", re.compile(r"\btime ?zone is (.+)$")),
]
_FAV_RE = re.compile(r"\bfavou?rite ([a-z][a-z ]{1,28}?) is (.+)$")
_POSS_RE = re.compile(r"^(?:their|his|her|my|user'?s)\s+([a-z][a-z ]{1,30}?)\s+(?:is|are)\s+(.+)$")

_T_FOR = re.compile(r"\bfor (?:the next )?(\d+) (hour|day|week|month)s?\b")
_T_UNTIL = re.compile(r"\b(?:until|till|through)\s+(\d{4}-\d{2}-\d{2}|tomorrow|next week|next month)\b")
_T_FROM = re.compile(r"\bfrom\s+(\d{4}-\d{2}-\d{2})\b")
_UNIT_SECS = {"hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400}


def _slug(s: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (s or "").lower()).strip("_")[:n]


def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", text or "").strip().rstrip(".").strip()
    return (t[0].upper() + t[1:]) if t else ""


def _qual_slug(q: str) -> str:
    return _slug(" ".join(w for w in re.findall(r"[a-z0-9']+", q.lower()) if w not in _QUAL_STOP), 30)


def _iso(s: str, end: bool) -> float | None:
    try:
        t = time.mktime(time.strptime(s, "%Y-%m-%d"))
    except ValueError:
        return None
    return t + 86399 if end else t


def _temporal(low: str, now: float) -> tuple[str, float | None, float | None]:
    """Pull 'until/for N days/from DATE' out of the text; returns (rest, valid_from, valid_to)."""
    vf = vt = None
    m = _T_FOR.search(low)
    if m:
        vt = now + int(m.group(1)) * _UNIT_SECS[m.group(2)]
        low = low[:m.start()] + low[m.end():]
    m = _T_UNTIL.search(low)
    if m:
        w = m.group(1)
        got = _iso(w, True) if w[0].isdigit() else now + {"tomorrow": 86400, "next week": 7 * 86400,
                                                           "next month": 30 * 86400}[w]
        if got is not None:           # an impossible date (2027-02-30) is left in the text, not silently made permanent
            vt = got
            low = low[:m.start()] + low[m.end():]
    m = _T_FROM.search(low)
    if m:
        got = _iso(m.group(1), False)
        if got is not None:
            vf = got
            low = low[:m.start()] + low[m.end():]
    return re.sub(r"\s+", " ", low).strip(" ,;"), vf, vt


def parse_fact(text: str, now: float = 0.0, slot: str | None = None) -> dict:
    """{attr, qualifier, value, polarity, valid_from, valid_to}. attr is '' when no attribute is recognised
    (such a fact never supersedes by key; core's near-duplicate check still applies)."""
    low = re.sub(r"\s+", " ", (text or "").lower()).strip().rstrip(".").strip()
    low, vf, vt = _temporal(low, now or time.time())
    pol = -1 if _NEG_RE.search(low) else 1
    qual = ""
    m = _PRE_QUAL_RE.match(low)
    if m:
        qual, low = _qual_slug(m.group(1)), m.group(2)
    else:
        m = _SUF_QUAL_RE.search(low)
        if m:
            qual, low = _qual_slug(m.group(1) or m.group(2)), low[:m.start()]
    attr = value = ""
    for name, rx in _VOCAB:
        ms = rx.findall(low)
        if len({x.replace(" ", "").replace("-", "") for x in ms}) > 1:
            break          # "converts celsius to fahrenheit" is not a preference: never key it
        m = rx.search(low)
        if m:
            attr, value = name, m.group(1).replace(" ", "").replace("-", "") if name == "time_format" else m.group(1)
            if name == "distance_unit":
                value = _UNITS.get(value, value)
            if name == "time_format":
                value = re.sub(r"h(?:ou)?rs?$", "h", value)
            break
    if not attr:
        for name, rx in _PATTERNS:
            m = rx.search(low)
            if m:
                attr, value = name, next(g for g in m.groups() if g)
                break
    if not attr:
        m = _FAV_RE.search(low)
        if m:
            attr, value = "favorite_" + _slug(m.group(1)), m.group(2)
    weak = False
    if not attr:
        m = _POSS_RE.match(low)
        if m:
            attr, value, weak = _slug(m.group(1)), m.group(2), True
    if slot:
        weak = False
        attr = _slug(slot)
        value = value or low
    return {"attr": attr, "qualifier": qual, "value": re.sub(r"\s+", " ", value).strip(" .,;"), "polarity": pol,
            "valid_from": vf, "valid_to": vt, "weak": weak}


def attr_key(attr: str, qualifier: str = "") -> str:
    return f"{attr}/{qualifier}" if qualifier else attr


def _trigger_for(attr: str, qualifier: str, polarity: int = 1, value: str = "", weak: bool = False) -> str:
    """Words only, so core's trigger normalisation keeps it stable; the "fact" prefix keeps it clear of skill phrases.
    A negated fact carries its value ("fact home_location not paris"): "doesn't live in Paris" says nothing about
    where the user lives now, so core must not treat it as a replacement for "lives in Berlin". A weak key ("my dog
    is sick", a bare possessive) gets no trigger at all: it can never supersede anything by key."""
    if not attr or weak:
        return ""
    base = "fact " + attr + (" " + qualifier if qualifier else "")
    return base + (" not " + (_slug(value, 30) or "x") if polarity < 0 else "")


def draft_fact(text: str, ctx: Any = None, slot: str | None = None) -> Draft:
    """Build a fact Draft. `slot` forces the attribute key ("temperature_unit"); otherwise it is inferred.
    The key goes in the trigger and in body (attr, qualifier, value, polarity, subject, valid_from/valid_to)."""
    clean = _clean(text)
    now = float(getattr(ctx, "now", 0.0) or 0.0) or time.time()
    p = parse_fact(clean, now, slot)
    body: dict[str, Any] = {"subject": "user", "attr": p["attr"], "qualifier": p["qualifier"], "value": p["value"],
                            "polarity": p["polarity"]}
    if p["attr"]:
        body["attr_key"] = attr_key(p["attr"], p["qualifier"])
    if p["weak"]:
        body["weak"] = True
    if p["valid_from"] is not None:
        body["valid_from"] = p["valid_from"]
    if p["valid_to"] is not None:
        body["valid_to"] = p["valid_to"]
    origin = getattr(getattr(ctx, "origin", None), "value", "") if ctx is not None else ""
    return Draft(Kind.fact, clean,
                 _trigger_for(p["attr"], p["qualifier"], p["polarity"], p["value"], p["weak"]), body, "global", origin or "user",
                 getattr(ctx, "text", "") or clean)


# ================================================================ attribute comparison
def _facets(x: Any) -> tuple[str, str, str, int]:
    """(attr, qualifier, value, polarity) of a Draft / Item / str. Body wins; text is parsed as a fallback."""
    body = getattr(x, "body", None)
    if isinstance(body, dict) and body.get("weak"):
        return ("", "", "", 1)
    if isinstance(body, dict) and body.get("attr") is not None:
        return (body.get("attr") or "", body.get("qualifier") or "", str(body.get("value") or "").lower(),
                int(body.get("polarity") or 1))
    return _text_facets(x if isinstance(x, str) else getattr(x, "text", ""))


@functools.lru_cache(maxsize=8192)
def _text_facets(text: str) -> tuple[str, str, str, int]:
    """Parsing a fact's text is the slow part of reconcile (every write compares against every fact): cached."""
    p = parse_fact(text)
    if p["weak"]:
        return ("", "", "", 1)
    return p["attr"], p["qualifier"], p["value"].lower(), p["polarity"]


def _relation(new: Any, old: Any) -> str:
    """'same' (restates it), 'replace' (contradicts it) or 'none' (unrelated, or merely a different negation).
    Positive vs positive: a different value replaces. A negation only contradicts the SAME value: "doesn't live in
    Paris" does not replace "lives in Berlin", and two different negations coexist."""
    a1, q1, v1, p1 = _facets(new)
    a2, q2, v2, p2 = _facets(old)
    if not a1 or a1 != a2 or q1 != q2:
        return "none"
    if p1 == p2:
        if v1 == v2:
            return "same"
        return "replace" if p1 > 0 else "none"
    return "replace" if v1 == v2 else "none"


def supersede_on_attribute(new: Any, existing: Any) -> bool:
    """True when `new` restates the same attribute (same key AND qualifier) with a different value or polarity.
    Word overlap is never consulted: unrelated overlap cannot supersede, and a qualified fact is a different key."""
    return _relation(new, existing) == "replace"


def valid_at(item: Item, now: float) -> bool:
    """Temporal validity: Item.valid_from/valid_to plus the body's own bounds (set by 'until ...' phrasing)."""
    b = item.body if isinstance(item.body, dict) else {}
    lo = max(item.valid_from or 0.0, float(b.get("valid_from") or 0.0))
    hi = [x for x in (item.valid_to, b.get("valid_to")) if x is not None]
    return lo <= now and (not hi or now < min(float(h) for h in hi))


# ================================================================ guarded adapter for legacy memory.py
class MemoryAdapter:
    """Calls memory.py's PUBLIC functions only when they exist. The word-overlap dedupe and expiry live in memory.py
    (another branch); nothing here reimplements them."""
    MAINTENANCE = ("expire", "expire_facts", "dedupe", "dedupe_facts", "prune", "tidy")

    def __init__(self, module: Any = None) -> None:
        self._mod = module

    @property
    def mod(self) -> Any:
        if self._mod is None:
            try:
                self._mod = importlib.import_module("memory")
            except Exception:  # noqa: BLE001
                self._mod = False
        return self._mod or None

    def has(self, name: str) -> bool:
        return callable(getattr(self.mod, name, None))

    def call(self, name: str, *a: Any, default: Any = None, **k: Any) -> Any:
        fn = getattr(self.mod, name, None)
        if not callable(fn):
            return default
        try:
            return fn(*a, **k)
        except Exception:  # noqa: BLE001
            return default

    @property
    def path(self) -> str:
        return str(getattr(self.mod, "PATH", "") or "")

    def maintenance(self) -> list[str]:
        """Run whichever of memory's own expiry / dedupe functions exist. Returns the names called."""
        return [n for n in self.MAINTENANCE if self.has(n) and (self.call(n) or True)]


MEMORY = MemoryAdapter()


# ================================================================ the service
class FactsKind:
    def __init__(self, L: Any, memory: MemoryAdapter | None = None) -> None:
        self.L = L
        self.memory = memory or MEMORY
        self.last_import: dict = {}

    # ---- writes
    draft_fact = staticmethod(draft_fact)
    supersede_on_attribute = staticmethod(supersede_on_attribute)
    parse_fact = staticmethod(parse_fact)

    def remember(self, ctx: Any, text: str, slot: str | None = None) -> Verdict:
        """New fact writes: through the one write path (policy, secrets, injection, provenance, conflict)."""
        with self.L.store.batch("remember fact"):         # the write and its reconcile undo together
            return self.L.propose(ctx, draft_fact(text, ctx, slot))

    def reconcile(self, item: Item) -> int:
        """A new fact that contradicts a live one of a different shape (a positive after a negation of the same value,
        or the reverse) archives the older one. Same-key supersede is core's job via the trigger; this covers the
        negation pairs the key cannot express. Never touches pinned or more-trusted facts."""
        item = self.L.store.get(item.id) or item          # the event may carry a stale snapshot
        if item.kind != Kind.fact or item.status not in (Status.active, Status.probation) or item.superseded_by:
            return 0
        if not _facets(item)[0]:                          # no attribute: _relation() is "none" against everything
            return 0
        n = 0
        for i in self.L.store.find(kind=Kind.fact, status=[Status.active, Status.probation, Status.candidate], limit=2000):
            if i.id == item.id or i.pinned or i.trust > item.trust or i.superseded_by or i.created > item.created:
                continue
            # only negation pairs: same-polarity replacement is the trigger key's job in core
            if _facets(item)[3] != _facets(i)[3] and _relation(item, i) == "replace":
                with self.L.store.batch("reconcile fact"):
                    self.L.store.put(i.replace(status=Status.archived, superseded_by=item.id,
                                               valid_to=self.L.clock()), "facts_kind", "contradicted by " + item.id)
                n += 1
        return n

    def resolve(self, ctx: Any, draft: Draft, neighbours: list[Item]) -> Verdict | None:
        """Attribute-keyed conflict decision for a fact draft; None = not mine, let the generic resolver decide."""
        if Kind(draft.kind) != Kind.fact:
            return None
        trust = trust_for(ctx)
        for i in neighbours:
            if i.kind != Kind.fact or i.status in (Status.tombstone, Status.archived):
                continue
            rel = _relation(draft, i)
            if rel == "none":
                continue
            a1, q1 = _facets(draft)[:2]
            if rel == "same":
                return Verdict(Op.NOOP, i.id, "already known")
            if i.pinned and trust < Trust.USER_VOICE:
                return Verdict(Op.QUARANTINE, i.id, "contradicts a pinned fact")
            if trust >= i.trust:
                return Verdict(Op.SUPERSEDE, i.id, f"newer value for {attr_key(a1, q1)}")
            return Verdict(Op.QUARANTINE, i.id, "contradicts a more trusted fact")
        return None

    # ---- reads
    def facts(self, include_dead: bool = False) -> list[Item]:
        return self.L.store.find(kind=Kind.fact, limit=2000, include_dead=include_dead)

    def current(self, now: float | None = None) -> list[Item]:
        now = now if now is not None else self.L.clock()
        return [i for i in self.L.store.find(kind=Kind.fact, status=[Status.active, Status.probation], limit=2000)
                if valid_at(i, now)]

    def history(self, attr: str, qualifier: str = "") -> list[Item]:
        """Every value this attribute ever had, oldest first (superseded ones stay as archived rows)."""
        alls = [s for s in Status]
        out = [i for i in self.L.store.find(kind=Kind.fact, status=alls, limit=5000)
               if (i.body or {}).get("attr") == attr and ((i.body or {}).get("qualifier") or "") == qualifier]
        return sorted(out, key=lambda i: (i.valid_from or i.created, i.created))

    def pinned_core(self, n: int = 10) -> list[Item]:
        """The user's pinned facts that are active and currently valid: the always-in-prompt core."""
        now = self.L.clock()
        got = [i for i in self.L.store.find(kind=Kind.fact, status=[Status.active, Status.probation], limit=2000)
               if i.pinned and valid_at(i, now)]
        return got[:max(0, int(n))]

    def expire_due(self) -> int:
        """Archive facts whose own valid_to has passed (reversible with restore/undo). Not memory.py's expiry."""
        now, n = self.L.clock(), 0
        with self.L.store.batch("expire facts"):
            due = []
            for i in self.L.store.find(kind=Kind.fact, status=[Status.active, Status.probation, Status.candidate],
                                       limit=2000):
                try:
                    vt = (i.body or {}).get("valid_to")
                    if vt is not None and float(vt) <= now and not i.pinned:
                        due.append((i, float(vt)))
                except (TypeError, ValueError):
                    continue                      # a corrupt bound never stops the sweep
            if due:
                gone = {i.id for i, _ in due}
                arch = self.L.store.find(kind=Kind.fact, status=[Status.archived], limit=5000)
                for i, vt in due:
                    self.L.store.put(i.replace(status=Status.archived, valid_to=vt), "facts_kind", "expired")
                    n += 1
                    # "Fahrenheit for 3 days" replaced "Celsius": when the temporary value ends, the old one is back
                    for old in arch:
                        if old.superseded_by == i.id and old.id not in gone and not (old.body or {}).get("valid_to"):
                            self.L.store.put(old.replace(status=Status.active if old.trust >= Trust.USER_VOICE
                                                         else Status.probation, superseded_by=None, valid_to=None),
                                             "facts_kind", "restored when the temporary fact ended")
        return n

    # ---- forget (fixes forget('all'))
    def forget_fact(self, ctx: Any, ref: str, confirm: bool = False) -> dict:
        """Tombstone facts by reference. Never purges, never touches memory.json.
        status: forgotten | needs_confirm | ambiguous | refused | none. Wiping all facts needs the exact word
        'everything' AND confirm=True; 'all' / 'forget all of it' is refused, a stray word never matches many."""
        L = self.L
        if trust_for(ctx) < Trust.USER_VOICE:
            return {"status": "refused", "items": [], "say": "Only you can make me forget things."}
        r = re.sub(r"^(?:please\s+)?(?:forget|delete|remove)\s+(?:that\s+|about\s+)?", "", normalize(ref)).strip()
        if r == "everything":
            live = [i for i in L.store.find(kind=Kind.fact, limit=5000)]
            targets = [i for i in live if not i.pinned]
            kept = len(live) - len(targets)
            if not targets:
                return {"status": "none", "items": [], "say": "There are no facts to forget."}
            if confirm is not True:
                return {"status": "needs_confirm", "items": targets,
                        "say": f"That clears {len(targets)} facts. Say yes to confirm; you can undo it."}
            with L.store.batch("forget everything"):
                for i in targets:
                    L.forget(i.id)
            return {"status": "forgotten", "items": targets,
                    "say": f"Forgot {len(targets)} facts" + (f", kept {kept} pinned" if kept else "")
                           + ". Undo brings them back."}
        if r in ("all", "all of it", "all facts", "all my facts", "it all", "everything i said"):
            return {"status": "refused", "items": [],
                    "say": "To clear every fact, say 'forget everything' and confirm."}
        byid = L.store.get(ref.strip()) if re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", ref.strip()) else None
        cands = [byid] if byid and byid.kind == Kind.fact else self._match(r)
        if not cands:
            return {"status": "none", "items": [], "say": "I don't have a fact like that."}
        if len(cands) > 1 and confirm is not True:
            return {"status": "ambiguous", "items": cands,
                    "say": f"That matches {len(cands)} facts; be more specific or confirm."}
        with L.store.batch("forget fact"):
            for i in cands:
                L.forget(i.id)
        return {"status": "forgotten", "items": cands,
                "say": f"Forgot {len(cands)} fact" + ("s" if len(cands) > 1 else "") + "."}

    def _match(self, ref: str) -> list[Item]:
        q = content_tokens(ref)
        if not q:
            return []
        scored = []
        for i in self.L.store.find(kind=Kind.fact, limit=5000):
            b = i.body or {}
            toks = content_tokens(" ".join([i.text, str(b.get("value") or ""), str(b.get("attr") or "").replace("_", " ")]))
            s = len(q & toks) / len(q)
            if s >= 0.6:
                scored.append((s, i))
        if not scored:
            return []
        best = max(s for s, _ in scored)
        return [i for s, i in scored if s == best]

    # ---- legacy import
    def import_legacy(self, memory_json_path: str | None = None, force: bool = False) -> int:
        """One-time import of memory.json facts. source 'migrated'. Legacy source 'user' -> USER_VOICE (active);
        anything else -> EXTERNAL candidate. Secrets are dropped, injection-looking text is quarantined, the file
        is only read. Returns the number of items written; a second call for the same file returns 0."""
        L = self.L
        path = memory_json_path or self.memory.path
        if not path or not os.path.isfile(path):
            return 0
        real = os.path.realpath(path)
        done = L.store.kv_get("facts_kind.legacy_imports", {}) or {}
        if real in done and not force:
            return 0
        if L.mode == "off" or L.incognito():
            return 0
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return 0
        rows = data.get("facts", []) if isinstance(data, dict) else []
        seen = set(done.get(real, {}).get("texts", []))
        rep = {"imported": 0, "secret": 0, "quarantined": 0, "duplicate": 0, "bad": 0}
        written: list[Item] = []
        with L.store.batch("import memory.json facts"):
            live = {normalize(i.text) for i in L.store.find(kind=Kind.fact, limit=5000)}
            for row in rows:
                text = row if isinstance(row, str) else (row.get("text") if isinstance(row, dict) else None)
                if not isinstance(text, str) or not _clean(text):
                    rep["bad"] += 1
                    continue
                src = (row.get("source") if isinstance(row, dict) else "") or ""
                at = _date_ts(row.get("at") if isinstance(row, dict) else None) or L.clock()
                key = normalize(text)
                if key in seen or key in live:
                    rep["duplicate"] += 1
                    continue
                seen.add(key)
                it = self._migrate_one(_clean(text), str(src), at, rep)
                if it:
                    written.append(it)
            L.store.kv_set("facts_kind.legacy_imports",
                           {**done, real: {"at": L.clock(), "texts": sorted(seen), "report": rep}})
        rep["imported"] = len(written)
        self.last_import = rep
        for it in written:
            L.emit("on_item_change", item=it, op="ADD")
        return len(written)

    def _migrate_one(self, text: str, src: str, at: float, rep: dict) -> Item | None:
        L = self.L
        user = src == "user"
        trust = Trust.USER_VOICE if user else Trust.EXTERNAL
        ctx = make_turn_ctx(text, Origin.user_voice if user else Origin.system, now=at)
        d = draft_fact(text, ctx)
        blob = d.text + " " + json.dumps(d.body, ensure_ascii=False)
        if builtin_secret_scan(blob) or L.service("secrets_guard").scan(blob):
            rep["secret"] += 1
            return None
        inj = L.service("injection_guard").scan(ctx, d)
        if inj or _core._INJECT_RE.search(blob):
            L.store.quarantine_add({"kind": "fact", "text": d.text, "trigger": d.trigger, "body": d.body,
                                    "scope": "global", "source": "migrated", "evidence_text": ""},
                                   {"origin": ctx.origin.value, "tainted": False, "taint": [], "app": "",
                                    "trust": int(trust)}, inj if isinstance(inj, str) else "legacy text looks like an injection")
            rep["quarantined"] += 1
            return None
        body = dict(d.body, legacy_source=src or "unknown", legacy_at=time.strftime("%Y-%m-%d", time.localtime(at)),
                    risk="safe")
        item = Item(id=_core.new_id(at), kind=Kind.fact, scope="global", text=d.text, trigger_norm=_core.triggers_norm(d.trigger),
                    body=body, trust=trust, status=Status.active if user else Status.candidate, source="migrated",
                    created=at, valid_from=at)
        item = item.replace(conf=L.item_conf(item))
        old = None
        if item.trigger_norm:   # same attribute key already stored -> attribute supersede (user facts only)
            for i in L.store.find(kind=Kind.fact, limit=5000):
                if i.trigger_norm == item.trigger_norm and supersede_on_attribute(item, i):
                    old = i
                    break
        if old is not None:
            if trust >= old.trust and at >= (old.valid_from or 0) and not old.pinned:
                return L.store.supersede(old.id, item, "facts_kind", "legacy import: newer value for same attribute")
            # an older legacy value never overwrites a newer one: keep it as history
            return L.store.put(item.replace(status=Status.archived, valid_to=old.valid_from or at), "facts_kind",
                               "legacy import: older value kept as history")
        return L.store.put(item, "facts_kind", "legacy import")

    def legacy_maintenance(self) -> list[str]:
        """Ask memory.py to run ITS OWN expiry/dedupe if it has them (never reimplemented here)."""
        return self.memory.maintenance()


def _date_ts(s: Any) -> float | None:
    try:
        return time.mktime(time.strptime(str(s), "%Y-%m-%d")) + 43200
    except (ValueError, TypeError):
        return None


# ================================================================ module-level API (spec) + register
def _svc(L: Any = None) -> FactsKind:
    L = L or _L or _core.get()
    if L is None:
        raise RuntimeError("no learner: call register(L) or core.open() first")
    svc = L._services.get("facts_kind") if hasattr(L, "_services") else None
    return svc if isinstance(svc, FactsKind) else FactsKind(L)


def pinned_core(n: int = 10, L: Any = None) -> list:
    return _svc(L).pinned_core(n)


def import_legacy(memory_json_path: str | None = None, L: Any = None, force: bool = False) -> int:
    return _svc(L).import_legacy(memory_json_path, force)


def forget_fact(ctx: Any, ref: str, confirm: bool = False, L: Any = None) -> dict:
    return _svc(L).forget_fact(ctx, ref, confirm)


def _on_idle(L: Any, **_: Any) -> None:
    _svc(L).expire_due()


def _on_item_change(L: Any, item: Any = None, op: str = "", **_: Any) -> None:
    if item is not None and op in ("ADD", "SUPERSEDE", "UPDATE") and getattr(item, "kind", None) == Kind.fact:
        _svc(L).reconcile(item)


def register(L: Any) -> None:
    global _L
    _L = L
    L.register_service("facts_kind", FactsKind(L))
    L.on("on_idle", _on_idle, 60)
    L.on("on_item_change", _on_item_change, 60)
