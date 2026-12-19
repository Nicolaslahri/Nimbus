"""trigger_match: phrase normalisation and the three-tier matcher behind the instant path.

Tiers, in order of trust:  exact (normalised phrase equality)  >  template ('play {thing} on spotify')
>  fuzzy (max of token-set Jaccard and trigram similarity, accepted at >= FUZZY_MIN = 0.88).
A fourth, advisory tier 'suggest' (0.75 <= score < 0.88) feeds "did you mean ...?" and is never auto-run.

This module only FINDS candidates. It never decides risk, never executes, never writes. The caller (Learner.match)
turns a Hit into a Match, applies needs_confirm for fuzzy hits and runs the action through the risk gate.

Ranking among hits: tier, then (fuzzy: score), then scope (app-specific beats global), then template specificity,
trust, confidence, recency.

Safety rules for fuzzy only: a fuzzy match is refused when the two phrases differ by an antonym pair
(on/off, open/close, up/down ...), a negation, or a number, so "turn off wifi" can never fuzzy-match "turn on wifi".

Hot path: an in-memory index built from the Store (triggers table + items) and rebuilt only when
index_version() = (store.version, max changelog id) changes. Fuzzy candidates are found with prefix filtering over
rare trigrams/tokens, so a 2000-rule store answers in well under 5 ms.

Core request (see report): Learner.match should call `L.service('matcher').best(ctx)` first; core does not call it yet.
"""
from __future__ import annotations

import bisect
import dataclasses
import functools
import math
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .core import Item, Kind, Status

FUZZY_MIN = 0.88
SUGGEST_MIN = 0.75
TEMPLATE_SCORE = 0.95
MAX_SLOTS = 4
MAX_QUERY_TOKENS = 40          # longer utterances are never an instant command: exact tier only
MATCH_KINDS = (Kind.skill, Kind.rule, Kind.concept)
LIVE_STATUSES = (Status.active, Status.probation)
_TIER_RANK = {"exact": 3, "template": 2, "fuzzy": 1, "suggest": 0}


# ================================================================ normalisation
_NUM_UNITS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_NUM_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
             "eighty": 80, "ninety": 90}
_NUM_WORDS = set(_NUM_UNITS) | set(_NUM_TENS) | {"hundred"}

# multi-word fillers, longest first. Matched on token tuples at the start / end of the phrase.
_PREFIX_FILLERS = sorted([
    ("can", "you", "please"), ("could", "you", "please"), ("would", "you", "please"), ("will", "you", "please"),
    ("can", "you"), ("could", "you"), ("would", "you"), ("will", "you"), ("can", "u"), ("could", "u"),
    ("i", "want", "you", "to"), ("i", "would", "like", "you", "to"), ("id", "like", "you", "to"),
    ("i", "need", "you", "to"), ("go", "ahead", "and"), ("please",), ("pls",), ("plz",), ("kindly",),
    ("hey",), ("hi",), ("ok",), ("okay",), ("yo",), ("just",), ("um",), ("uh",), ("nimbus",),
    ("zara",), ("bhai",), ("yaar",)], key=len, reverse=True)
_SUFFIX_FILLERS = sorted([
    ("please",), ("pls",), ("plz",), ("thanks",), ("thank", "you"), ("thx",), ("for", "me"), ("right", "now"),
    ("now",), ("nimbus",), ("yaar",), ("bhai",), ("zara",)], key=len, reverse=True)

# Small Hindi/Hinglish -> English map. Value = (replacement tokens, verb_final). A verb_final replacement sitting
# at the END of the phrase is moved to the front ("spotify kholo" -> "open spotify"). An empty replacement drops
# a light verb ("mute karo" -> "mute").
_ALIASES: dict[tuple, tuple[tuple, bool]] = {}


def _alias(src: str, dst: str, verb_final: bool = False) -> None:
    _ALIASES[tuple(src.split())] = (tuple(dst.split()), verb_final)


for _s, _d in [("kholo", "open"), ("khol do", "open"), ("khol de", "open"), ("kholiye", "open"), ("khol", "open"),
               ("band karo", "close"), ("band kar do", "close"), ("band kar", "close"), ("chalao", "play"),
               ("chala do", "play"), ("bajao", "play"), ("baja do", "play"), ("dikhao", "show"),
               ("dikha do", "show"), ("bhejo", "send"), ("bhej do", "send"), ("dhundo", "search"),
               ("dhoondo", "search"), ("dhundho", "search"), ("roko", "stop"), ("rok do", "stop"),
               ("likho", "write"), ("likh do", "write"),
               ("खोलो", "open"), ("खोल दो", "open"), ("बंद करो", "close"), ("बंद कर दो", "close"),
               ("चलाओ", "play"), ("चला दो", "play"), ("बजाओ", "play"), ("दिखाओ", "show"), ("भेजो", "send"),
               ("ढूंढो", "search"), ("रोको", "stop"), ("लिखो", "write")]:
    _alias(_s, _d, True)
for _s, _d in [("awaaz badhao", "volume up"), ("awaz badhao", "volume up"), ("aawaz badhao", "volume up"),
               ("volume badhao", "volume up"), ("awaaz kam karo", "volume down"), ("awaz kam karo", "volume down"),
               ("awaaz ghatao", "volume down"), ("volume kam karo", "volume down"), ("volume ghatao", "volume down"),
               ("आवाज़ बढ़ाओ", "volume up"), ("आवाज बढ़ाओ", "volume up"), ("आवाज़ कम करो", "volume down"),
               ("gaana", "song"), ("gana", "song"), ("gaane", "songs"), ("गाना", "song"),
               ("pe", "on"), ("mein", "in"), ("पर", "on"), ("में", "in"), ("launch", "open"),
               ("karo", ""), ("kijiye", ""), ("kariye", ""), ("kar do", ""), ("kar de", "")]:
    _alias(_s, _d, False)
_ALIAS_MAX = max(len(k) for k in _ALIASES)

_SLOT_TOK = re.compile(r"^\{([a-z_][a-z0-9_]*)\}$")
_SLOT_FIND = re.compile(r"\{[a-z_][a-z0-9_]*\}", re.I)
_INNER = "'’-_"


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or unicodedata.category(ch) in ("Mn", "Mc", "Me") or ch in _INNER


def _scan(text: str) -> list[tuple[str, int, int]]:
    """Split into raw tokens (token, start, end) on whitespace/punctuation; {slot} markers stay whole."""
    out: list[tuple[str, int, int]] = []
    i, n = 0, len(text)
    while i < n:
        m = _SLOT_FIND.match(text, i)
        if m:
            out.append((m.group(0).lower(), i, m.end()))
            i = m.end()
            continue
        if not _is_word_char(text[i]):
            i += 1
            continue
        j = i
        while j < n and _is_word_char(text[j]):
            j += 1
        raw = text[i:j].lower()
        if raw.strip(_INNER):
            parts = raw.split("-") if "-" in raw else [raw]
            if len(parts) > 1 and all(p in _NUM_WORDS for p in parts):
                out.extend((p, i, j) for p in parts)                      # twenty-five -> twenty five
            else:
                tok = raw.replace("'", "").replace("’", "").replace("-", "").strip("_")
                if tok:
                    out.append((tok, i, j))
        i = j
    return out


def _strip_fillers(toks: list) -> list:
    changed = True
    while changed and toks:
        changed = False
        for f in _PREFIX_FILLERS:
            k = len(f)
            if len(toks) > k and tuple(t[0] for t in toks[:k]) == f:
                toks = toks[k:]
                changed = True
                break
        for f in _SUFFIX_FILLERS:
            k = len(f)
            if len(toks) > k and tuple(t[0] for t in toks[-k:]) == f:
                toks = toks[:-k]
                changed = True
                break
    return toks


def _merge(group: list, text: str) -> tuple[str, int, int]:
    return text, min(t[1] for t in group), max(t[2] for t in group)


def _apply_aliases(toks: list) -> list:
    out: list = []
    i, verb_last = 0, None
    while i < len(toks):
        hit = None
        for k in range(min(_ALIAS_MAX, len(toks) - i), 0, -1):
            key = tuple(t[0] for t in toks[i:i + k])
            if key in _ALIASES:
                hit = (k, *_ALIASES[key])
                break
        if hit is None:
            out.append(toks[i])
            i += 1
            continue
        k, dst, vfinal = hit
        grp = toks[i:i + k]
        i += k
        if not dst:
            continue
        new = [(w, min(t[1] for t in grp), max(t[2] for t in grp)) for w in dst]
        out.extend(new)
        if vfinal and i >= len(toks):
            verb_last = new[0]
    if verb_last is not None and len(out) > 1 and out[-1] is verb_last:
        out = [verb_last] + out[:-1]
    return out


def _fold_numbers(toks: list) -> list:
    out: list = []
    i = 0
    while i < len(toks):
        if toks[i][0] not in _NUM_WORDS:
            out.append(toks[i])
            i += 1
            continue
        hundreds, small, used, j = None, None, [], i
        while j < len(toks):
            w = toks[j][0]
            if w in _NUM_UNITS:
                u = _NUM_UNITS[w]
                if small is None or (small >= 20 and small % 10 == 0 and u < 10 and u > 0):
                    small = (small or 0) + u
                else:
                    break
            elif w in _NUM_TENS:
                if small is None:
                    small = _NUM_TENS[w]
                else:
                    break
            elif w == "hundred":
                if hundreds is None and (small is None or 0 < small < 10):
                    hundreds = (small or 1) * 100
                    small = None
                else:
                    break
            else:
                break
            used.append(toks[j])
            j += 1
            # "one hundred and five"
            if (hundreds is not None and small is None and j + 1 < len(toks) and toks[j][0] == "and"
                    and toks[j + 1][0] in _NUM_WORDS and toks[j + 1][0] != "hundred"):
                used.append(toks[j])
                j += 1
        if not used:                                                        # lone token we could not combine
            out.append(toks[i])
            i += 1
            continue
        total = (hundreds or 0) + (small or 0)
        out.append(_merge(used, str(total)))
        i = j
    return out


def normalise_tokens(text: str) -> list[tuple[str, int, int]]:
    """Normalised tokens with their span in the original text: [(token, start, end)]."""
    toks = _strip_fillers(_scan(unicodedata.normalize("NFKC", text or "")))
    toks = _apply_aliases(toks)
    toks = _fold_numbers(toks)
    return _strip_fillers(toks)


@functools.lru_cache(maxsize=8192)
def _normalise_cached(text: str) -> str:
    return " ".join(t[0] for t in normalise_tokens(text))


def normalise(text: str) -> str:
    """Lowercase, drop punctuation and fillers ('please', 'can you', wake word), fold number words
    ('twenty five' -> '25') and map a small Hindi/Hinglish verb set to English ('spotify kholo' -> 'open spotify').
    {slot} markers are preserved. Idempotent."""
    return _normalise_cached(text or "")


# ================================================================ templates
@functools.lru_cache(maxsize=4096)
def _compile_cached(phrase: str):
    return _compile_template(phrase)


def compile_template(phrase: str) -> tuple[re.Pattern, list[str]]:
    return _compile_cached(phrase)


def _compile_template(phrase: str) -> tuple[re.Pattern, list[str]]:
    """'play {thing} on spotify' -> (regex, ['thing']). The regex is anchored and meant for normalise(text).
    A repeated slot name must capture the same value. Raises ValueError for a template with no literal word
    (it would match everything)."""
    toks = [t[0] for t in normalise_tokens(phrase)]
    slots: list[str] = []
    parts: list[str] = []
    literal = 0
    for t in toks:
        m = _SLOT_TOK.match(t)
        if m:
            name = m.group(1)
            if name in slots:
                parts.append(f"(?P={name})")
            else:
                slots.append(name)
                parts.append(f"(?P<{name}>.+?)")
        else:
            literal += 1
            parts.append(re.escape(t))
    if not toks or literal == 0:
        raise ValueError("a template needs at least one literal word")
    if len(slots) > MAX_SLOTS:
        raise ValueError("too many slots")             # lazy groups + backrefs: keep matching polynomial and small
    return re.compile("^" + " ".join(parts) + "$"), slots


def _is_template(phrase: str) -> bool:
    return bool(_SLOT_FIND.search(phrase))


# ================================================================ similarity
@functools.lru_cache(maxsize=16384)
def _tris(s: str) -> frozenset:
    p = f"  {s} "
    return frozenset(p[i:i + 3] for i in range(len(p) - 2))


def trigram_similarity(a: str, b: str) -> float:
    ta, tb = _tris(a), _tris(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def token_jaccard(a: str, b: str) -> float:
    sa, sb = set(a.split()), set(b.split())
    return len(sa & sb) / len(sa | sb) if sa and sb else 0.0


def fuzzy_score(a: str, b: str) -> float:
    """max(token-set Jaccard, trigram similarity); 0 when the phrases differ in meaning-flipping words."""
    if _flips(set(a.split()), set(b.split())):
        return 0.0
    return max(token_jaccard(a, b), trigram_similarity(a, b))


_PAIRS = [("on", "off"), ("open", "close"), ("up", "down"), ("start", "stop"), ("mute", "unmute"),
          ("enable", "disable"), ("lock", "unlock"), ("increase", "decrease"), ("next", "previous"),
          ("yes", "no"), ("play", "pause"), ("show", "hide"), ("add", "remove"), ("in", "out"),
          ("connect", "disconnect"), ("accept", "decline"), ("allow", "block"), ("true", "false"),
          ("louder", "quieter"), ("more", "less"), ("save", "discard"), ("begin", "end")]
_ANTI: dict[str, str] = {}
for _a, _b in _PAIRS:
    _ANTI[_a], _ANTI[_b] = _b, _a
_NEG = {"not", "no", "dont", "never", "without", "cancel", "undo", "dont"}


def _flips(qt: set, pt: set) -> bool:
    """True when the token difference between two phrases could flip the meaning."""
    qd, pd = qt - pt, pt - qt
    for w in qd:
        if _ANTI.get(w) in pd:
            return True
    if (qd | pd) & _NEG:
        return True
    if {t for t in qt if any(c.isdigit() for c in t)} != {t for t in pt if any(c.isdigit() for c in t)}:
        return True
    return False


# ================================================================ hit + index
@dataclass(frozen=True)
class Hit:
    item_id: str
    tier: str                      # 'exact' | 'template' | 'fuzzy' | 'suggest'
    score: float
    slots: dict = field(default_factory=dict)
    phrase: str = ""               # the normalised stored trigger that matched
    scope_rank: int = 0            # 2 same app, 1 app overlaps, 0 global
    item: Item | None = field(default=None, compare=False, repr=False)


class _Entry:
    __slots__ = ("item", "phrase", "tokens", "tris", "rx", "slots", "lits", "spec", "conf", "i", "dead")

    def __init__(self, item: Item, phrase: str, conf: float, i: int) -> None:
        self.item, self.phrase, self.conf, self.i = item, phrase, conf, i
        self.dead = False
        self.rx, self.slots, self.lits, self.spec, self.tokens, self.tris = _parts(phrase)


@functools.lru_cache(maxsize=16384)
def _parts(phrase: str) -> tuple:
    """Everything about a phrase that does not depend on its item: cached, so a rebuild of a big index is cheap."""
    if _is_template(phrase):
        rx, slots = compile_template(phrase)
        lits = [t for t in phrase.split() if not _SLOT_TOK.match(t)]
        return rx, list(slots), frozenset(lits), sum(len(t) for t in lits), frozenset(), frozenset()
    return None, [], frozenset(), 0, frozenset(phrase.split()), _tris(phrase)


def _scope_rank(scope: str, app: str) -> int:
    """-1 = not applicable here, 0 global, 1/2 app scope matching the focused app."""
    if scope == "global" or not scope:
        return 0
    if scope.startswith("app:"):
        want, have = normalise(scope[4:]), normalise(app)
        if not want or not have:
            return -1
        if want == have:
            return 2
        return 1 if (want in have or have in want) else -1
    return -1


class _Index:
    def __init__(self, rows: Iterable[tuple[Item, str]], conf_fn: Callable[[Item], float]) -> None:
        self.exact: dict[str, list[_Entry]] = {}
        self.tmpl_by_first: dict[str | None, list[_Entry]] = {}
        self.fuzzy: list[_Entry] = []
        self.tri_post: dict[str, list[int]] = {}
        self.tok_post: dict[str, list[int]] = {}
        self.by_item: dict[str, list[_Entry]] = {}
        self.dead = 0                                   # removed fuzzy entries still occupying a slot (rebuild when many)
        self.conf_fn = conf_fn
        conf_cache: dict[str, float] = {}
        for it, raw in rows:
            self._add(it, raw, conf_cache)

    def _add(self, it: Item, raw: str, conf_cache: dict) -> None:
        ph = normalise(raw)
        if not ph:
            return
        if it.id not in conf_cache:
            try:
                conf_cache[it.id] = float(self.conf_fn(it))
            except Exception:  # noqa: BLE001
                conf_cache[it.id] = 0.5
        try:
            e = _Entry(it, ph, conf_cache[it.id], len(self.fuzzy))
        except ValueError:
            return                                                           # template with no literal word
        self.by_item.setdefault(it.id, []).append(e)
        if e.rx is not None:
            first = ph.split()[0]
            self.tmpl_by_first.setdefault(None if _SLOT_TOK.match(first) else first, []).append(e)
            return
        self.exact.setdefault(ph, []).append(e)
        self.fuzzy.append(e)
        for t in e.tris:
            self.tri_post.setdefault(t, []).append(e.i)
        for w in e.tokens:
            self.tok_post.setdefault(w, []).append(e.i)

    def update_item(self, item_id: str, it: Item | None, phrases: list[str]) -> None:
        """Drop everything indexed for `item_id` and index `phrases` for `it` (None = just drop). In place, O(its phrases)."""
        for e in self.by_item.pop(item_id, ()):
            e.dead = True
            if e.rx is not None:
                first = e.phrase.split()[0]
                b = self.tmpl_by_first.get(None if _SLOT_TOK.match(first) else first)
                if b and e in b:
                    b.remove(e)
            else:
                b = self.exact.get(e.phrase)
                if b and e in b:
                    b.remove(e)
                self.dead += 1
        if it is not None:
            conf_cache: dict = {}
            for ph in phrases:
                self._add(it, ph, conf_cache)

    def fuzzy_candidates(self, q: str, qtris: frozenset, qtoks: frozenset, low: float) -> set[int]:
        """Prefix filtering: a phrase scoring >= low must share >= ceil(low*n) of the query's n trigrams (or
        tokens), so probing only the n-ceil(low*n)+1 rarest ones cannot miss it."""
        cand: set[int] = set()
        for items, post in ((qtris, self.tri_post), (qtoks, self.tok_post)):
            n = len(items)
            if n == 0:
                continue
            k = n - math.ceil(low * n - 1e-9) + 1
            probes = sorted(items, key=lambda x: len(post.get(x, ())))[:k]
            for p in probes:
                cand.update(post.get(p, ()))
        return cand


# ================================================================ matcher
def _local_conf(it: Item) -> float:
    n = it.alpha + it.beta
    mean = it.alpha / n if n else 0.5
    return max(0.0, mean - 0.84 * ((mean * (1 - mean)) / (n + 1)) ** 0.5)


class Matcher:
    """The hot index plus the three-tier match. With a Store it stays in sync with it; without one, pass candidates."""

    def __init__(self, store: Any = None, conf_fn: Callable[[Item], float] | None = None,
                 kinds: tuple = MATCH_KINDS) -> None:
        self.store, self.conf_fn, self.kinds = store, conf_fn or _local_conf, kinds
        self._state: tuple | None = None          # (version, signature, index), swapped as one tuple (no torn reads)
        self._lock = threading.RLock()
        self.rebuilds = 0
        self.patches = 0                          # changes applied in place (no rebuild)

    # ---- index
    def index_version(self) -> Any:
        s = self.store
        if s is None:
            return None
        if hasattr(s, "ix_version"):               # bumped only when a rule/skill/concept's triggers, scope or status change
            return (s.ix_version,)
        mx = 0
        try:
            with s.lock:
                row = s.db.execute("SELECT MAX(id) FROM changelog").fetchone()
            mx = row[0] or 0
        except Exception:  # noqa: BLE001
            pass
        return (getattr(s, "version", 0), mx)

    def _rows_from_store(self) -> list[tuple[Item, str]]:
        s = self.store
        items = {i.id: i for i in s.find(kind=None, status=list(LIVE_STATUSES), limit=1_000_000)
                 if i.kind in self.kinds}
        rows: list[tuple[Item, str]] = []
        seen: set[str] = set()
        try:
            with s.lock:
                trig = s.db.execute("SELECT item_id, phrase_norm FROM triggers").fetchall()
            for iid, ph in trig:
                if iid in items:
                    rows.append((items[iid], ph))
                    seen.add(iid)
        except Exception:  # noqa: BLE001
            pass
        for iid, it in items.items():                                        # items whose trigger rows are missing
            if iid not in seen:
                rows.extend((it, p) for p in (it.trigger_norm or "").split("\n") if p)
        return rows

    def _phrases_of(self, item_id: str, it: Item) -> list[str]:
        reader = getattr(self.store, "read", None)
        if reader is not None:
            rows = reader("SELECT phrase_norm FROM triggers WHERE item_id=?", (item_id,))
        else:
            with self.store.lock:
                rows = self.store.db.execute("SELECT phrase_norm FROM triggers WHERE item_id=?", (item_id,)).fetchall()
        got = [r[0] for r in rows]
        return got or [p for p in (it.trigger_norm or "").split("\n") if p]

    def _signature(self) -> int:
        """Hash of everything the index depends on (live item ids, kind, scope, status, triggers). Evidence
        updates (alpha/beta/uses/last_used) bump store.version on EVERY use but leave this unchanged, so they
        never force a rebuild of a big index."""
        s = self.store
        ph = ",".join("?" * len(LIVE_STATUSES))
        kinds = ",".join("?" * len(self.kinds))
        with s.lock:
            rows = s.db.execute(
                f"SELECT id, kind, scope, status, trigger_norm FROM items WHERE status IN ({ph}) AND kind IN ({kinds}) "
                "ORDER BY id", [x.value for x in LIVE_STATUSES] + [k.value for k in self.kinds]).fetchall()
        return hash(tuple(rows))

    def warm(self) -> None:
        """Rebuild the index now (a background thread calls this after a change, so the next turn finds it ready)."""
        try:
            self.index()
        except Exception:  # noqa: BLE001
            pass

    def index(self) -> _Index:
        if self.store is None:
            return self._state[2] if self._state else _Index([], self.conf_fn)
        v = self.index_version()
        st = self._state
        if st is not None and st[0] == v:
            return st[2]
        with self._lock:
            st = self._state
            if st is not None and st[0] == v:
                return st[2]
            if st is not None and hasattr(self.store, "ix_changes_since") and st[2].dead < 2000:
                try:
                    changed = self.store.ix_changes_since(st[0][0])
                    if changed is not None and len(changed) <= 300:
                        for iid in changed:
                            it = self.store.get(iid)
                            live = it is not None and it.status in LIVE_STATUSES and it.kind in self.kinds
                            st[2].update_item(iid, it if live else None, self._phrases_of(iid, it) if live else [])
                        self._state = (v, None, st[2])             # patched in place: no rebuild
                        self.patches += 1
                        return st[2]
                except Exception:  # noqa: BLE001
                    pass                                            # anything odd: rebuild from scratch below
            try:
                sig = None if hasattr(self.store, "ix_version") else self._signature()
            except Exception:  # noqa: BLE001
                sig = None
            if st is not None and sig is not None and st[1] == sig:
                self._state = (v, sig, st[2])              # only evidence changed: keep the index
                return st[2]
            idx = _Index(self._rows_from_store(), self.conf_fn)
            self._state = (v, sig, idx)
            self.rebuilds += 1
            return idx

    def _fresh(self, hits: list[Hit]) -> list[Hit]:
        """The index may hold a stale copy of an item (edited body, new evidence): hand out the stored one, and
        drop a hit whose item is gone or no longer live."""
        out: list[Hit] = []
        for h in hits:
            try:
                it = self.store.get(h.item_id)
            except Exception:  # noqa: BLE001
                it = h.item
            if it is not None and it.status in LIVE_STATUSES:
                out.append(dataclasses.replace(h, item=it))
        return out

    # ---- matching
    def match(self, text: str, candidates: Iterable[Item] | None = None, *, app: str = "", limit: int = 5,
              suggestions: bool = False) -> list[Hit]:
        """Hits best-first. With `candidates` (Items) the hot index is bypassed. suggestions=True also returns
        tier 'suggest' hits (0.75-0.88) when nothing better was found."""
        if candidates is not None:
            rows = [(it, p) for it in candidates if it.status in LIVE_STATUSES
                    for p in (it.trigger_norm or "").split("\n") if p]
            idx = _Index(rows, self.conf_fn)
        else:
            idx = self.index()
            hits = _run(idx, text, app, limit, suggestions)
            return self._fresh(hits) if self.store is not None else hits
        return _run(idx, text, app, limit, suggestions)

    def did_you_mean(self, text: str, candidates: Iterable[Item] | None = None, *, app: str = "",
                     limit: int = 3) -> list[Hit]:
        hits = self.match(text, candidates, app=app, limit=limit, suggestions=True)
        return [h for h in hits if h.tier == "suggest"]

    def best(self, ctx: Any, *, limit: int = 5) -> Hit | None:
        """Top hit for a TurnCtx, or None."""
        hits = self.match(ctx.text, app=getattr(ctx, "app", ""), limit=limit)
        return hits[0] if hits else None

    def match_ctx(self, ctx: Any, *, limit: int = 5, suggestions: bool = False) -> list[Hit]:
        return self.match(ctx.text, app=getattr(ctx, "app", ""), limit=limit, suggestions=suggestions)

    def stats(self) -> dict:
        idx = self.index()
        return {"phrases": len(idx.fuzzy), "templates": sum(len(v) for v in idx.tmpl_by_first.values()),
                "rebuilds": self.rebuilds}


def _mk(e: _Entry, tier: str, score: float, slots: dict, rank: int) -> tuple[tuple, Hit]:
    h = Hit(e.item.id, tier, round(score, 4), slots, e.phrase, rank, e.item)
    key = (_TIER_RANK[tier], round(score, 4) if tier in ("fuzzy", "suggest") else 0.0, rank, e.spec,
           int(e.item.trust), round(e.conf, 4), e.item.last_used)
    return key, h


def _run(idx: _Index, text: str, app: str, limit: int, suggestions: bool) -> list[Hit]:
    toks = normalise_tokens(text)
    if not toks:
        return []
    q = " ".join(t[0] for t in toks)
    found: dict[str, tuple[tuple, Hit]] = {}

    def add(kh: tuple[tuple, Hit]) -> None:
        cur = found.get(kh[1].item_id)
        if cur is None or kh[0] > cur[0]:
            found[kh[1].item_id] = kh

    # tier 1: exact
    for e in idx.exact.get(q, ()):
        r = _scope_rank(e.item.scope, app)
        if r >= 0:
            add(_mk(e, "exact", 1.0, {}, r))
    long_q = len(toks) > MAX_QUERY_TOKENS
    # tier 2: template
    if not found and not long_q:
        qset = frozenset(t[0] for t in toks)
        starts: list[int] = []
        pos = 0
        for t in toks:
            starts.append(pos)
            pos += len(t[0]) + 1
        bucket = list(idx.tmpl_by_first.get(None, ()))
        for w in qset:
            bucket.extend(idx.tmpl_by_first.get(w, ()))
        for e in bucket:
            if not e.lits <= qset:
                continue
            r = _scope_rank(e.item.scope, app)
            if r < 0:
                continue
            m = e.rx.match(q)
            if not m:
                continue
            slots = {}
            for name in e.slots:
                a, b = m.span(name)
                i = bisect.bisect_right(starts, a) - 1
                j = bisect.bisect_right(starts, b - 1) - 1
                val = (text[toks[i][1]:toks[j][2]] if 0 <= i <= j < len(toks) else m.group(name)).strip()
                if not val:
                    break
                slots[name] = val
            else:
                add(_mk(e, "template", TEMPLATE_SCORE, slots, r))
    # tier 3: fuzzy (+ advisory suggestions)
    if not found and not long_q and len(q) >= 4 and idx.fuzzy:
        low = SUGGEST_MIN if suggestions else FUZZY_MIN
        qtris, qtoks = _tris(q), frozenset(q.split())
        qset = set(qtoks)
        sugg: list[tuple[tuple, Hit]] = []
        for i in idx.fuzzy_candidates(q, qtris, qtoks, low):
            e = idx.fuzzy[i]
            if e.dead or e.phrase == q:
                continue
            tj = len(qtoks & e.tokens) / len(qtoks | e.tokens)
            tr = len(qtris & e.tris) / len(qtris | e.tris)
            s = max(tj, tr)
            if s < low or _flips(qset, set(e.tokens)):
                continue
            r = _scope_rank(e.item.scope, app)
            if r < 0:
                continue
            if s >= FUZZY_MIN:
                add(_mk(e, "fuzzy", s, {}, r))
            else:
                sugg.append(_mk(e, "suggest", s, {}, r))
        if not found:
            for kh in sugg:
                add(kh)
    return [kh[1] for kh in sorted(found.values(), key=lambda kh: kh[0], reverse=True)[:max(1, limit)]]


# ================================================================ module-level API
def match(text: str, candidates: Iterable[Item], *, app: str = "", limit: int = 5,
          suggestions: bool = False) -> list[Hit]:
    """Stateless form: match `text` against Items (their trigger_norm lines). Only active/probation items count."""
    return Matcher().match(text, list(candidates), app=app, limit=limit, suggestions=suggestions)


def did_you_mean(text: str, candidates: Iterable[Item], *, app: str = "", limit: int = 3) -> list[Hit]:
    return Matcher().did_you_mean(text, list(candidates), app=app, limit=limit)


class MatcherService(Matcher):
    """What `L.service('matcher')` returns. Same API as Matcher plus normalise / compile_template."""
    normalise = staticmethod(normalise)
    compile_template = staticmethod(compile_template)


def register(L) -> None:
    """Register the 'matcher' service (idempotent: re-registering replaces it)."""
    L.register_service("matcher", MatcherService(store=L.store, conf_fn=L.item_conf))
