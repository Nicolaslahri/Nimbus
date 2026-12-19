"""Evidence maths for learned items: Beta posterior, lower confidence bound, freshness decay, status sweep.

Model
  Every learned item carries a Beta(alpha, beta) belief that "using this item works".
  alpha = prior_alpha(trust) + sum of positive evidence weights
  beta  = prior_beta(trust)  + sum of negative evidence weights
  The evidence table is the source of truth: `recompute(item)` rebuilds alpha/beta from it, so the numbers on
  an Item are always a cache that can be re-derived.

  conf = LCB_q(Beta(alpha, beta)) * freshness      (q = 0.2: "we are 80% sure the true rate is at least this")
  The LCB punishes small samples: Beta(1,1) -> 0.2, Beta(8,1) -> ~0.78, Beta(1,5) -> ~0.04.

Beta quantile: stdlib only. The regularised incomplete beta I_x(a,b) is evaluated with the Lentz continued
fraction (Numerical Recipes betacf, symmetry switch at x > (a+1)/(a+b+2)); the quantile is found by bisection
on [0,1] (I_x is monotone in x). 70 halvings give ~1e-21 resolution, far below float noise.

Scope: this module only SCORES learning items. It never promotes (promote.py decides that) and never touches
legacy memory.py fact expiry. `sweep` only applies conservative demotions (stale or failing -> suspect ->
archived) and the matching recovery (suspect with healthy confidence -> its previous working state).
Service convention used by core: confidence.compute(item, now) -> float.
"""
from __future__ import annotations

import functools
import math
from typing import Any

from .core import Item, Kind, Status, Trust

DAY = 86400.0
Q_DEFAULT = 0.2

# (alpha, beta) priors by trust level. Trust 4 (voice) is treated like 3; 0 and 1 share the weakest prior.
PRIORS: dict[int, tuple[float, float]] = {
    int(Trust.EXTERNAL): (1.0, 1.0),
    int(Trust.MODEL_OBS): (1.0, 1.0),
    int(Trust.USER_CONFIRMED): (4.0, 1.0),
    int(Trust.USER_DEMO): (8.0, 1.0),
    int(Trust.USER_VOICE): (8.0, 1.0),
}

# evidence kind -> signed weight (positive adds to alpha, negative to beta)
WEIGHTS: dict[str, float] = {
    "confirm": 2.0, "confirm_yes": 2.0,
    "verifier": 1.0, "verifier_ok": 1.0, "success": 1.0,
    "weak": 0.25, "weak_ok": 0.25, "reinforce": 0.25,
    "correction": -3.0,
    "verifier_fail": -1.0, "fail": -1.0, "confirm_no": -1.0,
    "undo": -0.5, "stop": -0.5, "esc": -0.5,
}
DEFAULT_WEAK = 0.25          # unknown evidence kinds count as weak positive, like core's default

# half-life in days by kind; None = never decays
HALF_LIFE: dict[str, float | None] = {
    "lesson": 45.0, "skill": 90.0, "fact": 365.0, "concept": 365.0, "note": 365.0, "rule": 180.0,
}

SUSPECT_BELOW = 0.30         # active/probation items under this conf become suspect
RECOVER_ABOVE = 0.60         # suspect items at/above this conf recover to active
ARCHIVE_BELOW = 0.05         # suspect items under this conf are archived
PERSIST_DELTA = 0.05         # sweep re-saves conf only if it moved by this much (avoids changelog spam)
_SWEEP_STATUSES = (Status.candidate, Status.probation, Status.active, Status.suspect)


# ================================================================ beta maths
def _lbeta(a: float, b: float) -> float:
    return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)


def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta (modified Lentz)."""
    tiny, eps = 1e-300, 3e-16
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = tiny if abs(d) < tiny else d
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = tiny if abs(d) < tiny else d
        c = 1.0 + aa / c
        c = tiny if abs(c) < tiny else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def betainc(a: float, b: float, x: float) -> float:
    """Regularised incomplete beta I_x(a, b) = P(Beta(a,b) <= x)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    front = math.exp(a * math.log(x) + b * math.log1p(-x) - _lbeta(a, b))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def beta_quantile(alpha: float, beta: float, q: float) -> float:
    """x such that P(Beta(alpha, beta) <= x) = q, by bisection."""
    alpha, beta = max(float(alpha), 1e-6), max(float(beta), 1e-6)
    q = min(1.0, max(0.0, float(q)))
    if q <= 0.0:
        return 0.0
    if q >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(70):
        mid = (lo + hi) / 2.0
        if betainc(alpha, beta, mid) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


MAX_WEIGHT = 10.0            # one piece of evidence can never count for more than this


@functools.lru_cache(maxsize=4096)
def _lcb_cached(alpha: float, beta: float, q: float) -> float:
    return beta_quantile(alpha, beta, q)


def lcb(alpha: float, beta: float, q: float = Q_DEFAULT) -> float:
    """Lower confidence bound: the q-quantile of Beta(alpha, beta). Non-finite or absurd parameters (a corrupt row)
    score 0.0 rather than garbage; results are cached because match() scores several items per turn."""
    try:
        alpha, beta, q = float(alpha), float(beta), float(q)
    except (TypeError, ValueError):
        return 0.0
    if not (math.isfinite(alpha) and math.isfinite(beta) and math.isfinite(q)) or alpha > 1e9 or beta > 1e9:
        return 0.0
    return _lcb_cached(round(alpha, 6), round(beta, 6), q)


# ================================================================ priors, freshness, conf
def prior(trust: Trust | int) -> tuple[float, float]:
    t = int(trust)
    if t in PRIORS:
        return PRIORS[t]
    return PRIORS[int(Trust.USER_VOICE)] if t > int(Trust.USER_VOICE) else PRIORS[int(Trust.EXTERNAL)]


def evidence_weight(kind: str, weight: float | None = None, polarity: int | None = None) -> float:
    """Signed weight for an evidence kind. An explicit weight keeps its magnitude but the kind's sign wins
    (a 'correction' can never add to alpha); an unknown kind uses `polarity` (default positive, weak)."""
    if weight is not None:
        try:
            weight = float(weight)
        except (TypeError, ValueError):
            weight = None
        if weight is not None and not math.isfinite(weight):
            weight = None
        elif weight is not None:
            weight = min(abs(weight), MAX_WEIGHT)
    base = WEIGHTS.get(kind)
    if base is None:
        sign = -1.0 if (polarity is not None and polarity < 0) else 1.0
        mag = abs(float(weight)) if weight is not None else DEFAULT_WEAK
        return sign * mag
    if weight is None:
        return base
    return math.copysign(abs(float(weight)), base)


def never_decays(item: Item) -> bool:
    """Pinned items, user-taught rules (trust >= confirmed) and user-taught/demonstrated skills never go stale."""
    if item.pinned:
        return True
    kind = Kind(item.kind)
    if kind == Kind.rule and item.trust >= Trust.USER_CONFIRMED:
        return True
    if kind == Kind.skill and item.trust >= Trust.USER_DEMO:
        return True
    return False


def half_life_days(item: Item) -> float | None:
    if never_decays(item):
        return None
    return HALF_LIFE.get(Kind(item.kind).value, 180.0)


def freshness(item: Item, now: float) -> float:
    """0.5 ** (age / half_life) measured from last_used (created if never used); 1.0 for items that never decay."""
    hl = half_life_days(item)
    if hl is None:
        return 1.0
    ref = item.last_used or item.created or now
    age_days = max(0.0, (now - ref) / DAY)
    return 0.5 ** (age_days / hl)


def conf(item: Item, now: float | None = None, q: float = Q_DEFAULT) -> float:
    """lcb(alpha, beta) * freshness, in [0, 1]. Uses the item's cached alpha/beta."""
    if now is None:
        now = _now()
    return max(0.0, min(1.0, lcb(item.alpha, item.beta, q) * freshness(item, now)))


def compute(item: Item, now: float | None = None) -> float:
    """The core service entry point: confidence.compute(item, now)."""
    return conf(item, now)


# ================================================================ evidence table <-> item
_L: Any = None


def _now(L: Any = None) -> float:
    L = L or _L
    if L is not None:
        return float(L.clock())
    import time
    return time.time()


def _store(store: Any = None) -> Any:
    if store is not None:
        return store
    if _L is None:
        raise RuntimeError("confidence: no store (module not registered)")
    return _L.store


def _evidence_rows(store: Any, item_id: str) -> list[tuple[int, float]]:
    with store.lock:
        return [(int(p), float(w)) for p, w in store.db.execute(
            "SELECT polarity, weight FROM evidence WHERE item_id=?", (item_id,))]


def posterior(trust: Trust | int, rows: list[tuple[int, float]]) -> tuple[float, float]:
    a, b = prior(trust)
    for pol, w in rows:
        if pol > 0:
            a += abs(w)
        else:
            b += abs(w)
    return a, b


def recompute(item: Item, store: Any = None, now: float | None = None) -> Item:
    """Rebuild alpha/beta/conf of `item` purely from its evidence rows (does not write)."""
    store = _store(store)
    a, b = posterior(item.trust, _evidence_rows(store, item.id))
    new = item.replace(alpha=a, beta=b)
    return new.replace(conf=conf(new, now if now is not None else store.clock()))


def update(item: Item, evidence: Any, store: Any = None, actor: str = "system") -> Item:
    """Record one piece of evidence and return the saved item.

    evidence: a kind string ("confirm", "correction", ...) or a dict {kind, weight?, polarity?, episode_id?, at?}.
    Adds an evidence row, rebuilds alpha/beta from the table, bumps uses/successes/failures/last_used, stores."""
    store = _store(store)
    ev = {"kind": evidence} if isinstance(evidence, str) else dict(evidence or {})
    kind = str(ev.get("kind") or "weak")
    signed = evidence_weight(kind, ev.get("weight"), ev.get("polarity"))
    now = float(ev.get("at") or store.clock())
    episode_id = str(ev.get("episode_id") or "")
    with store.batch("confidence"):
        if episode_id:
            # one episode counts once per kind: replaying the same confirmation can not farm confidence
            with store.lock:
                dup = store.db.execute("SELECT 1 FROM evidence WHERE item_id=? AND episode_id=? AND kind=? LIMIT 1",
                                       (item.id, episode_id, kind)).fetchone()
            if dup:
                return store.get(item.id) or item
        store.add_evidence(item.id, episode_id, 1 if signed > 0 else -1, abs(signed), kind, now)
        cur = store.get(item.id) or item
        a, b = posterior(cur.trust, _evidence_rows(store, item.id))
        new = cur.replace(alpha=a, beta=b, uses=cur.uses + 1, last_used=now,
                          successes=cur.successes + (1 if signed >= 1 else 0),
                          failures=cur.failures + (1 if signed < 0 else 0))
        new = new.replace(conf=conf(new, now))
        return store.put(new, actor, f"evidence {kind}")


# ================================================================ sweep
def _target_status(it: Item, c: float, fresh: float) -> tuple[Status, str] | None:
    if it.pinned:
        return None
    # a brand-new unproven item sits low by construction (LCB of Beta(1,1) = 0.2): only demote on real
    # negative evidence or after it has gone stale
    proven_bad = it.failures > 0 or fresh < 0.5
    if it.status in (Status.active, Status.probation) and c < SUSPECT_BELOW and proven_bad:
        return Status.suspect, f"conf {c:.2f} below {SUSPECT_BELOW}"
    if it.status == Status.suspect:
        if c < ARCHIVE_BELOW:
            return Status.archived, f"conf {c:.2f} below {ARCHIVE_BELOW}"
        if c >= RECOVER_ABOVE:
            return Status.active, f"conf {c:.2f} recovered"
    return None


def sweep(store: Any, now: float | None = None) -> list[dict]:
    """Re-score every live learning item from its evidence table. Persists conf when it moved by PERSIST_DELTA and
    applies the demotion/recovery rules above. Returns [{id, old, new, conf, reason}] for status changes only.
    Never promotes candidates and never touches pinned items' status."""
    now = now if now is not None else store.clock()
    changes: list[dict] = []
    with store.batch("confidence sweep"):
        # read inside the batch (it holds the store lock) so a concurrent evidence write can not be overwritten
        for it in store.find(status=list(_SWEEP_STATUSES), limit=100000):
            fresh = recompute(it, store, now)
            tgt = _target_status(it, fresh.conf, freshness(it, now))
            moved = abs(fresh.conf - it.conf) >= PERSIST_DELTA
            if tgt is None and not moved:
                continue
            if tgt is not None:
                st, why = tgt
                changes.append({"id": it.id, "old": it.status, "new": st, "conf": fresh.conf, "reason": why})
                fresh = fresh.replace(status=st)
            store.put(fresh, "system", tgt[1] if tgt else "confidence rescore")
    return changes


# ================================================================ module wiring
class Confidence:
    """Service object: L.service('confidence')."""
    compute = staticmethod(compute)
    conf = staticmethod(conf)
    lcb = staticmethod(lcb)
    freshness = staticmethod(freshness)
    prior = staticmethod(prior)

    def __init__(self, L: Any) -> None:
        self.L = L

    def update(self, item: Item, evidence: Any, actor: str = "system") -> Item:
        return update(item, evidence, self.L.store, actor)

    def recompute(self, item: Item) -> Item:
        return recompute(item, self.L.store, self.L.clock())

    def sweep(self, now: float | None = None) -> list[dict]:
        return sweep(self.L.store, now if now is not None else self.L.clock())


def register(L: Any) -> None:
    global _L
    _L = L
    L.register_service("confidence", Confidence(L))
