"""Model fallback for low-confidence fields.

The model only ever sees a ``FieldDescription``: kind, input type, label-ish text, option labels and the
*names* of neighbouring semantics. It never sees values, cookies, URLs, page body text or other nodes.
A schema guard enforces that before every call; the model's answer is restricted to the semantic enum.
Results are cached per (origin, structural hash) so the same form never costs a second call.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, replace
from typing import Any, Iterable, Mapping, Optional

from . import lexicon as lx
from . import safety as S
from .classify import ALL_SEMANTICS, FALLBACK_THRESHOLD, SECRET_SEMANTICS, UNKNOWN, make_semantic, node_label
from .types import (NODE_KINDS, Classified, FieldDescription, FormGraph, ModelFallback, Node, PageKind)

MAX_TEXT = 80
MAX_OPTION = 40
MAX_OPTIONS = 12
MAX_NEIGHBOURS = 6
MODEL_CONF_CAP = 0.74  # a model answer never reaches the confidence of strong heuristics

_ALLOWED_KEYS = frozenset(FieldDescription.__dataclass_fields__)
_TEXT_KEYS = ("label", "placeholder", "aria", "title", "nearby")
_URL = re.compile(r"(https?://|www\.|ftp://|\bdata:|[a-z0-9\-]+\.(com|in|org|net|io|co|app|dev)(/|\b))", re.I)
_URLTOKEN = re.compile(r"\S*(?:https?://|www\.|ftp://|\bdata:)\S*|\S+\.(?:com|in|org|net|io|co|app|dev)(?:/\S*)?\b\S*", re.I)
_QUERY = re.compile(r"[?&][\w\-]+=")
_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+\.[\w.\-]+")
_LONG_DIGITS = re.compile(r"\d[\d \-]{5,}\d")
_COOKIEISH = re.compile(r"(set-cookie|cookie\s*[:=]|session(id)?\s*[:=]|bearer\s+\S+|authorization\s*:)", re.I)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_TOKENISH = re.compile(r"\b[A-Za-z0-9_\-]{24,}\b")


class GuardViolation(ValueError):
    """The payload for the model would carry something it must never carry."""


def sanitize_text(text: str, limit: int = MAX_TEXT) -> tuple[str, bool]:
    """Strip URLs/emails/long digit runs/token-like strings; drop instruction-like text. Returns (text, dropped)."""
    if not text:
        return "", False
    t = _CTRL.sub(" ", str(text))
    if lx.looks_like_injection(t) or S.strong_injection(t):
        return "", True
    before = t
    t = _URLTOKEN.sub(" ", t)
    t = _EMAIL.sub(" ", t)
    t = _LONG_DIGITS.sub("#", t)
    t = _TOKENISH.sub(" ", t)
    t = _QUERY.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit], t != re.sub(r"\s+", " ", before).strip()


def describe(c: Classified, neighbours: Iterable[str] = (), page_hint: str = "") -> FieldDescription:
    n = c.node
    texts = {}
    for k in _TEXT_KEYS:
        texts[k], _ = sanitize_text(getattr(n, k), MAX_TEXT)
    if n.kind == "choice" and not texts["label"]:
        texts["label"], _ = sanitize_text(node_label(n), MAX_TEXT)
    opts = []
    for o in n.options[:MAX_OPTIONS]:
        s, _ = sanitize_text(o, MAX_OPTION)
        if s:
            opts.append(s)
    nb = tuple(s for s in neighbours if s in ALL_SEMANTICS)[:MAX_NEIGHBOURS]
    return FieldDescription(
        kind=n.kind if n.kind in NODE_KINDS else "field", input_type=(n.input_type or "")[:20], tag=(n.tag or "")[:20],
        role=(n.role or "")[:20], options=tuple(opts), neighbours=nb, page_hint=page_hint if _valid_hint(page_hint) else "",
        lang=(n.lang or "")[:8], maxlength=min(max(n.maxlength, 0), 99), inputmode=(n.inputmode or "")[:12], **texts)


def _valid_hint(h: str) -> bool:
    return h == "" or h in {k.value for k in PageKind}


def description_dict(d: FieldDescription) -> dict[str, Any]:
    out = asdict(d)
    out["options"] = list(d.options)
    out["neighbours"] = list(d.neighbours)
    return out


def schema_guard(payload: Mapping[str, Any]) -> None:
    """Raise GuardViolation unless ``payload`` is exactly a FieldDescription-shaped dict of short plain strings."""
    if not isinstance(payload, Mapping):
        raise GuardViolation("payload must be a mapping")
    extra = set(payload) - _ALLOWED_KEYS
    if extra:
        raise GuardViolation(f"unexpected keys: {sorted(extra)}")
    for k, v in payload.items():
        if k in ("options", "neighbours"):
            if not isinstance(v, (list, tuple)) or len(v) > (MAX_OPTIONS if k == "options" else MAX_NEIGHBOURS):
                raise GuardViolation(f"{k}: too many entries")
            for item in v:
                _guard_str(k, item, MAX_OPTION)
            if k == "neighbours" and any(i not in ALL_SEMANTICS for i in v):
                raise GuardViolation("neighbours must be semantic names")
        elif k == "maxlength":
            if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 99:
                raise GuardViolation("maxlength out of range")
        elif k == "kind":
            if v not in NODE_KINDS:
                raise GuardViolation("bad kind")
        elif k == "page_hint":
            if not _valid_hint(v):
                raise GuardViolation("bad page_hint")
        else:
            _guard_str(k, v, MAX_TEXT)


def _guard_str(key: str, v: Any, limit: int) -> None:
    if not isinstance(v, str):
        raise GuardViolation(f"{key}: must be a string")
    if len(v) > limit:
        raise GuardViolation(f"{key}: too long")
    if _URL.search(v) or _QUERY.search(v):
        raise GuardViolation(f"{key}: url-like content")
    if _EMAIL.search(v):
        raise GuardViolation(f"{key}: email-like content")
    if _LONG_DIGITS.search(v):
        raise GuardViolation(f"{key}: long digit run")
    if _COOKIEISH.search(v) or _TOKENISH.search(v):
        raise GuardViolation(f"{key}: credential-like content")
    if lx.looks_like_injection(v) or S.strong_injection(v):
        raise GuardViolation(f"{key}: instruction-like content")
    if _CTRL.search(v):
        raise GuardViolation(f"{key}: control characters")


def structural_hash(d: FieldDescription) -> str:
    blob = json.dumps(description_dict(d), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def parse_model_output(raw: Any) -> Optional[tuple[str, float]]:
    """Accept a semantic name, (name, conf) or {"semantic":..,"confidence":..}; reject anything else."""
    name: Any = None
    conf: Any = 0.6
    if isinstance(raw, str):
        name = raw.strip()
    elif isinstance(raw, (tuple, list)) and len(raw) == 2:
        name, conf = raw
    elif isinstance(raw, Mapping):
        name = raw.get("semantic")
        conf = raw.get("confidence", 0.6)
        if set(raw) - {"semantic", "confidence", "reason"}:
            return None
    if not isinstance(name, str) or name not in ALL_SEMANTICS:
        return None
    try:
        conf = float(conf)
    except (TypeError, ValueError):
        conf = 0.6
    if not 0.0 <= conf <= 1.0:
        conf = 0.6
    return name, min(conf, MODEL_CONF_CAP)


class FallbackCache:
    """In-memory (origin, structural hash) -> (semantic, confidence). Holds no text, only the answer."""

    def __init__(self) -> None:
        self._d: dict[tuple[str, str], tuple[str, float]] = {}

    def get(self, origin: str, h: str) -> Optional[tuple[str, float]]:
        return self._d.get((origin, h))

    def put(self, origin: str, h: str, value: tuple[str, float]) -> None:
        self._d[(origin, h)] = value

    def __len__(self) -> int:
        return len(self._d)


def _apply(c: Classified, name: str, conf: float, source: str) -> Classified:
    n = c.node
    pw = n.input_type == "password"
    if pw and name not in SECRET_SEMANTICS:
        return c  # a password-typed field can never be demoted to a non-secret semantic by a model
    fill = None
    sem = make_semantic(name, conf, ["model-fallback"] + list(c.semantic.evidence)[:2], force_secret=pw)
    if sem.sensitivity == "secret" and sem.fill == "wallet":
        fill = "user"  # model guesses never get to trigger a wallet secret fill
    if c.node.kind == "choice" or c.group_id and c.semantic.fill == "choice":
        fill = "choice"
    if fill:
        sem = replace(sem, fill=fill)
    if not n.visible or n.readonly or n.disabled:
        sem = replace(sem, fill="skip")
    return replace(c, semantic=sem, needs_fallback=False, source=source)


def resolve_with_fallback(graph: FormGraph, classified: Iterable[Classified], fallback: Optional[ModelFallback],
                          *, cache: Optional[FallbackCache] = None, threshold: float = FALLBACK_THRESHOLD,
                          max_calls: int = 24, page_hint: str = "", metrics=None) -> tuple[Classified, ...]:
    """Re-classify nodes flagged ``needs_fallback``. Without a fallback this is the identity function."""
    items = list(classified)
    if fallback is None:
        return tuple(items)
    cache = cache if cache is not None else FallbackCache()
    names = [c.semantic.name for c in items if c.semantic.confidence >= threshold]
    calls = hits = rejected = 0
    done_groups: dict[str, tuple[str, float]] = {}
    out: list[Classified] = []
    for idx, c in enumerate(items):
        if not (c.needs_fallback and c.group_lead is not False and c.source != "hint"):
            if c.group_id and c.group_id in done_groups:
                nm, cf = done_groups[c.group_id]
                c = _apply(c, nm, cf, "model")
            out.append(c)
            continue
        if c.group_id and c.group_id in done_groups:
            nm, cf = done_groups[c.group_id]
            out.append(_apply(c, nm, cf, "model"))
            continue
        # neighbour semantics = names only, from classified nodes within 3 positions
        nb = [x.semantic.name for x in items[max(0, idx - 3):idx + 4] if x is not c and x.semantic.name != UNKNOWN]
        desc = describe(c, nb, page_hint)
        payload = description_dict(desc)
        schema_guard(payload)  # raises before anything leaves
        key = structural_hash(desc)
        res = cache.get(graph.url_origin, key)
        if res is not None:
            hits += 1
        elif calls < max_calls:
            calls += 1
            try:
                res = parse_model_output(fallback.classify(payload))
            except Exception:  # noqa: BLE001 - a flaky model must not break the run
                res = None
            if res is None:
                rejected += 1
            else:
                cache.put(graph.url_origin, key, res)
        if res is None or res[0] == UNKNOWN or res[1] < 0.3:
            out.append(c)
            continue
        if c.group_id:
            done_groups[c.group_id] = res
        out.append(_apply(c, res[0], res[1], "model"))
    if metrics is not None:
        try:
            metrics.record("model_fallback", calls=calls, cache_hits=hits, rejected=rejected, nodes=len(items))
        except Exception:  # noqa: BLE001
            pass
    return tuple(out)
