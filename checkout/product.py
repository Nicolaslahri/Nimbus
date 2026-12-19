"""Product search results -> structured query, candidates, ranking.

Pure functions over FormGraph nodes. The only page text that leaves this module
is bounded: titles are cut at MAX_TITLE chars, prices are Money, everything else
is a flag or a number. Ambiguity returns an AskUser result; this module never
guesses between materially different candidates.

Intent item shape (duck-typed; dict or object, all optional except a name):
  name|query|product|title|text   free text, may contain "2 x", "500 ml", "650 mg"
  brand, strength, diet           ("veg"|"nonveg")
  quantity + unit                 unit mass/volume -> size ("500 g"), else count
  count|qty|packs|units           explicit number of units to buy
  size / pack / options           size: "500 g" or an apparel size; options: {"colour": "red"}
  max_unit_price                  Money or number
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable, Mapping, Optional, Sequence

from .units import (
    Money, PackSize, Quantity, Strength, canonical_tokens, find_money, find_quantities, is_under, make_quantity,
    name_tokens, nget, node_text, normalize_text, pack_equal, parent_path, parse_number, parse_pack, parse_quantity,
    parse_strengths, path_parts, quantity_equal, seg_tag, strengths_equal, strip_quantity_text, to_ascii_digits,
)

MAX_TITLE = 120
MAX_OPTION_LABEL = 80

ADD_RE = re.compile(
    r"^\s*(?:\+\s*)?(?:add(?:\s+to\s+(?:cart|bag|basket|trolley))?|buy(?:\s+now)?|जोड़ें|जोड़ो|ऐड|कार्ट\s*में\s*(?:डालें|जोड़ें)|"
    r"add\s+item|get|order|dalo|daalo)\b|\badd\b.+\bto\s+(?:cart|bag|basket)\b",
    re.IGNORECASE,
)
UNAVAILABLE_RE = re.compile(
    r"out\s+of\s+stock|sold\s+out|currently\s+unavailable|unavailable|notify\s+me|not\s+available|no\s+stock|स्टॉक\s*(?:में\s*)?(?:नहीं|खत्म)|उपलब्ध\s+नहीं|khatam",
    re.IGNORECASE,
)
SPONSORED_RE = re.compile(r"^\s*(?:ad|ads|sponsored|promoted|advertisement|विज्ञापन|प्रायोजित|sponsored\s+by.*)\s*$|\bsponsored\b|\bpromoted\b", re.IGNORECASE)
SUBSTITUTE_RE = re.compile(r"\bsubstitut\w*|\balternativ\w*|\bsimilar\s+(?:product|item)s?\b|\binstead\b|\breplacement\b|\bgeneric\s+equivalent\b|\bसमान\b|\bविकल्प\b", re.IGNORECASE)
RATING_RE = re.compile(r"(?:^|[\s(])(?:★|⭐|rating[:\s]*)\s*(\d(?:\.\d)?)|(\d(?:\.\d)?)\s*(?:★|⭐|/\s*5\b|\bstars?\b)", re.IGNORECASE)
STRUCK_TAGS = {"del", "s", "strike"}
NOT_PRICE_RE = re.compile(r"\b(?:mrp|was|list\s+price|m\.r\.p|मूल्य\s*था|original)\b|%\s*off|\boff\b|save\b|saving", re.IGNORECASE)
DIET_NONVEG = {"nonveg"}
DIET_VEG = {"veg"}


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class AskOption:
    label: str       # bounded
    detail: str = ""  # bounded, e.g. "Rs 68, 1 L"
    nid: str = ""


@dataclass(frozen=True)
class AskUser:
    """Engine must put this to the user; no click happens until answered."""
    reason: str      # ambiguous | not_found | unavailable | unrequested_option | option_missing | unverifiable | unsafe
    question: str
    options: tuple[AskOption, ...] = ()
    scope: str = "product"


@dataclass(frozen=True)
class ProductQuery:
    name: str
    tokens: frozenset[str]
    brand: str = ""
    brand_tokens: frozenset[str] = frozenset()
    size: Optional[Quantity] = None
    pack: Optional[PackSize] = None
    strengths: tuple[Strength, ...] = ()
    count: int = 1
    options: tuple[tuple[str, str], ...] = ()   # (dimension, value) for apparel-like choices
    diet: str = ""                              # veg | nonveg | ""
    max_unit_price: Optional[Money] = None


@dataclass(frozen=True)
class Candidate:
    nid: str                      # card root path
    add_nid: str                  # the add / buy control, "" if none
    title: str
    price: Optional[Money] = None
    unit: Optional[Quantity] = None
    pack: Optional[PackSize] = None
    strengths: tuple[Strength, ...] = ()
    rating: Optional[Decimal] = None
    sponsored: bool = False
    available: bool = True
    substitute: bool = False


@dataclass(frozen=True)
class Scored:
    candidate: Candidate
    score: float
    rejected: bool = False
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProductChoice:
    status: str                   # chosen | ask_user | not_found
    chosen: Optional[Candidate] = None
    ranked: tuple[Scored, ...] = ()
    ask: Optional[AskUser] = None


# --------------------------------------------------------------------------
# intent -> query
# --------------------------------------------------------------------------

def _first(item, *names, default=None):
    for n in names:
        v = nget(item, n, None)
        if v not in (None, ""):
            return v
    return default


def _to_money(v) -> Optional[Money]:
    if v is None:
        return None
    if isinstance(v, Money):
        return v
    if isinstance(v, (int, float, Decimal)):
        return Money(Decimal(str(v)), "")
    ms = find_money(str(v))
    if ms:
        return ms[0]
    n = parse_number(str(v))
    return Money(n, "") if n is not None else None


def build_query(item) -> ProductQuery:
    """Structured query from one OrderIntent item (dict, object or plain string)."""
    if isinstance(item, str):
        item = {"name": item}
    raw = str(_first(item, "name", "query", "product", "title", "text", default=""))
    count = None
    m = re.match(r"^\s*(\d{1,3})\s*(?:[x×*]|pcs|nos|packs?|units?)\s+(?=\S)", to_ascii_digits(raw), re.IGNORECASE)
    if m:
        count = int(m.group(1))
        raw = raw[m.end():] if len(raw) >= m.end() else raw
    explicit_count = _first(item, "count", "packs", "units")
    qty = _first(item, "quantity", "qty")
    unit = _first(item, "unit")
    size: Optional[Quantity] = None
    if isinstance(qty, Quantity):
        size = qty
    elif unit and qty is not None:
        qd = parse_number(str(qty)) if not isinstance(qty, (int, float, Decimal)) else Decimal(str(qty))
        q = make_quantity(qd, str(unit)) if qd is not None else None
        if q and q.dim in ("mass", "volume"):
            size = q
        elif q and count is None and explicit_count is None:
            count = int(q.value)
    elif qty is not None and explicit_count is None and count is None:
        if isinstance(qty, str) and parse_quantity(qty):
            q = parse_quantity(qty)
            if q and q.dim in ("mass", "volume"):
                size = q
            elif q:
                count = int(q.value)
        else:
            qd = parse_number(str(qty))
            if qd is not None:
                count = int(qd)
    if explicit_count is not None:
        nd = parse_number(str(explicit_count))
        if nd is not None:
            count = int(nd)
    size_raw = _first(item, "size")
    options = dict(_first(item, "options", "variant", "variants", default={}) or {})
    ps = _first(item, "pack_size")
    if ps and not _first(item, "pack"):
        pq = parse_quantity(str(ps))
        if parse_pack(str(ps)) is None and pq and pq.dim in ("mass", "volume") and size_raw in (None, "") and size is None:
            size = pq
    if size is None and size_raw:
        q = parse_quantity(str(size_raw))
        if q and q.dim in ("mass", "volume"):
            size = q
        else:
            options.setdefault("size", str(size_raw))
    for k in ("colour", "color", "flavour", "flavor", "cut", "variant_name"):
        v = nget(item, k, None)
        if v:
            options.setdefault("colour" if k == "color" else "flavour" if k == "flavor" else k, str(v))
    # size/pack/strength embedded in the free-text name
    if size is None:
        for q in find_quantities(raw):
            if q.dim in ("mass", "volume") and q.unit != "mg":
                size = q
                break
    pack_raw = _first(item, "pack") or (ps if ps and parse_pack(str(ps)) else None)
    pack = pack_raw if isinstance(pack_raw, PackSize) else parse_pack(str(pack_raw)) if pack_raw else parse_pack(raw)
    strengths = list(_dedupe_strengths(parse_strengths(raw)))
    sraw = _first(item, "strength")
    if sraw:
        strengths = list(_dedupe_strengths(parse_strengths(str(sraw)))) or strengths
    brand = str(_first(item, "brand", default="")).strip()
    veg_flag = nget(item, "veg", None)
    diet = "veg" if veg_flag is True else "nonveg" if veg_flag is False else str(_first(item, "diet", default="")).lower().replace("-", "")
    toks = name_tokens(raw)
    if "nonveg" in toks or diet in ("nonveg", "non veg", "nonvegetarian"):
        diet = "nonveg"
    elif "veg" in toks or diet in ("veg", "vegetarian"):
        diet = "veg"
    else:
        diet = ""
    toks = frozenset(toks - {"veg", "nonveg"})
    btoks = name_tokens(brand) if brand else frozenset()
    return ProductQuery(
        name=" ".join(raw.split())[:MAX_TITLE],
        tokens=frozenset(toks | btoks),
        brand=brand,
        brand_tokens=btoks,
        size=size,
        pack=pack,
        strengths=tuple(strengths),
        count=count or 1,
        options=tuple((str(k).lower(), str(v)) for k, v in options.items()),
        diet=diet,
        max_unit_price=_to_money(_first(item, "max_unit_price", "max_price")),
    )


# --------------------------------------------------------------------------
# candidate extraction
# --------------------------------------------------------------------------

def _is_control(n) -> bool:
    return nget(n, "kind", "") == "button" or nget(n, "role", "") == "button" or nget(n, "tag", "") == "button"


def _visible(n) -> bool:
    return nget(n, "visible", True) is not False


def _ancestors(nid: str) -> list[str]:
    s = str(nid).rsplit("#", 1)[0]
    parts = path_parts(s)
    return ["/".join(parts[:i]) for i in range(len(parts) - 1, 0, -1)]


def _card_roots(nodes: Sequence) -> list[tuple[str, str]]:
    """(root path, add control nid or '') per result card."""
    adds = []
    for n in nodes:
        if not _visible(n) or not _is_control(n):
            continue
        t = node_text(n)
        aria = str(nget(n, "aria", "") or "")
        if ADD_RE.search(t) or ADD_RE.search(aria) or UNAVAILABLE_RE.search(t):
            adds.append(n)
    roots: dict[str, str] = {}
    if adds:
        for a in adds:
            nid = nget(a, "nid", "")
            best = parent_path(nid)
            for anc in _ancestors(nid):
                cnt = sum(1 for o in adds if is_under(nget(o, "nid", ""), anc))
                if cnt != 1:
                    break
                best = anc
                if seg_tag(path_parts(anc)[-1]) in ("article", "li", "tr"):
                    break
            roots.setdefault(best, nid)
    else:
        for n in nodes:
            if find_money(node_text(n)):
                for anc in _ancestors(nget(n, "nid", "")):
                    segs = path_parts(anc)
                    if segs and seg_tag(segs[-1]) in ("article", "li", "tr"):
                        roots.setdefault(anc, "")
                        break
    return list(roots.items())


def _struck(n) -> bool:
    return nget(n, "tag", "") in STRUCK_TAGS or any(seg_tag(s) in STRUCK_TAGS for s in path_parts(str(nget(n, "nid", "")).rsplit("#", 1)[0]))


def _title_from_add(label: str) -> str:
    m = re.match(r"^\s*add\s+(.+?)\s+to\s+(?:cart|bag|basket)\s*$", label, re.IGNORECASE)
    return m.group(1) if m else ""


def _dedupe_strengths(ss: Iterable[Strength]) -> tuple[Strength, ...]:
    seen, out = set(), []
    for s in ss:
        if s.key not in seen:
            seen.add(s.key)
            out.append(s)
    return tuple(out)


def extract_candidates(nodes: Sequence) -> list[Candidate]:
    """Result-card nodes -> Candidates. Bounded fields only."""
    nodes = [n for n in nodes if _visible(n)]
    out: list[Candidate] = []
    for root, add_nid in _card_roots(nodes):
        card = [n for n in nodes if is_under(nget(n, "nid", ""), root) or nget(n, "nid", "") == root]
        texts = [(n, node_text(n, 300)) for n in card if not _is_control(n) and node_text(n, 300)]
        add_node = next((n for n in card if nget(n, "nid", "") == add_nid), None)
        add_label = node_text(add_node, 300) if add_node is not None else ""
        add_aria = str(nget(add_node, "aria", "") or "") if add_node is not None else ""
        # title
        title = ""
        for n, t in texts:
            if nget(n, "role", "") == "heading" or seg_tag(nget(n, "tag", "") or "") in ("h1", "h2", "h3", "h4", "h5", "h6") or nget(n, "tag", "") in ("h1", "h2", "h3", "h4", "h5", "h6"):
                title = t
                break
        if not title:
            title = _title_from_add(add_aria) or _title_from_add(add_label)
        if not title:
            cands = [t for n, t in texts if not find_money(t) and len(t) > 3 and not UNAVAILABLE_RE.search(t) and not SPONSORED_RE.search(t)]
            title = max(cands, key=len) if cands else ""
        # price: first non-struck, non-MRP money
        price = None
        for n, t in texts:
            if _struck(n) or NOT_PRICE_RE.search(t):
                continue
            ms = find_money(t)
            if ms and ms[0].amount >= 0:
                price = ms[0]
                break
        if price is None:
            for n, t in texts:
                ms = find_money(t)
                if ms and not _struck(n):
                    price = ms[0]
                    break
        # unit
        unit = None
        for n, t in texts:
            if len(t) <= 30 and not find_money(t):
                q = parse_quantity(t)
                if q and q.unit != "mg" and len(canonical_tokens(strip_quantity_text(t))) <= 2:
                    unit = q
                    break
        pack = None
        for n, t in texts:
            if len(t) <= 40 and not find_money(t):
                pack = parse_pack(t)
                if pack:
                    break
        if unit is None:
            qs = [q for q in find_quantities(title) if q.unit != "mg"]
            unit = next((q for q in qs if q.dim in ("mass", "volume")), qs[0] if qs else None)
        if pack is None:
            pack = parse_pack(title)
        strengths = _dedupe_strengths(parse_strengths(title + " " + " ".join(t for _, t in texts if len(t) <= 40)))
        rating = None
        for n, t in texts:
            m = RATING_RE.search(t)
            if m:
                rating = Decimal(m.group(1) or m.group(2))
                if rating <= 5:
                    break
                rating = None
        card_text = " ".join(t for _, t in texts)
        sponsored = any(SPONSORED_RE.search(t) for _, t in texts if len(t) <= 40) or bool(SPONSORED_RE.search(add_aria))
        unavailable = bool(UNAVAILABLE_RE.search(add_label) or UNAVAILABLE_RE.search(add_aria) or any(UNAVAILABLE_RE.search(t) for _, t in texts if len(t) <= 60))
        substitute = any(SUBSTITUTE_RE.search(t) for _, t in texts if len(t) <= 80)
        if not title:
            continue
        out.append(Candidate(
            nid=root, add_nid=add_nid, title=" ".join(title.split())[:MAX_TITLE], price=price, unit=unit, pack=pack,
            strengths=strengths, rating=rating, sponsored=sponsored, available=not unavailable, substitute=substitute,
        ))
    return out


# --------------------------------------------------------------------------
# scoring
# --------------------------------------------------------------------------

def title_match(query: ProductQuery, title: str) -> tuple[float, float]:
    """(coverage of query tokens in title, precision of title tokens) in [0,1]."""
    ct = name_tokens(title)
    if not query.tokens:
        return 0.0, 0.0
    hit = query.tokens & ct
    cov = len(hit) / len(query.tokens)
    prec = len(hit) / len(ct) if ct else 0.0
    return cov, prec


def _cand_size(query: ProductQuery, c: Candidate) -> Optional[Quantity]:
    if query.size is None:
        return c.unit
    if c.unit is not None and c.unit.dim == query.size.dim:
        return c.unit
    for q in find_quantities(c.title):
        if q.dim == query.size.dim:
            return q
    return c.unit


def _price_of_unit(c: Candidate) -> Optional[Decimal]:
    return c.price.amount if c.price else None


def score_candidate(query: ProductQuery, c: Candidate) -> Scored:
    reasons: list[str] = []
    cov, prec = title_match(query, c.title)
    score = 0.7 * cov + 0.1 * prec
    if cov < 1.0:
        reasons.append(f"name coverage {cov:.2f}")
    rejected = False
    # brand is a constraint, not a preference
    if query.brand_tokens and not (query.brand_tokens & name_tokens(c.title)):
        score *= 0.4
        reasons.append("brand missing")
    # size
    if query.size is not None:
        cs = _cand_size(query, c)
        if cs is None:
            score -= 0.05
            reasons.append("size unknown")
        elif quantity_equal(cs, query.size):
            score += 0.2
        elif c.pack is not None and c.pack.each is not None and quantity_equal(c.pack.each, query.size) and query.pack is None:
            score += 0.05
            reasons.append("candidate is a multi-pack")
        else:
            score -= 0.45
            reasons.append(f"size {cs} != {query.size}")
    # pack
    if query.pack is not None:
        if c.pack is None:
            score -= 0.2
            reasons.append("pack unknown")
        elif pack_equal(c.pack, query.pack):
            score += 0.1
        else:
            score -= 0.4
            reasons.append(f"pack {c.pack} != {query.pack}")
    # drug strength: exact or reject
    if query.strengths:
        if not c.strengths:
            score -= 0.25
            reasons.append("strength unknown")
        elif not strengths_equal(c.strengths, query.strengths):
            rejected = True
            reasons.append("strength mismatch")
    # diet
    ct = name_tokens(c.title)
    if query.diet == "veg" and "nonveg" in ct:
        rejected = True
        reasons.append("non-veg for veg request")
    if query.diet == "nonveg" and "veg" in ct and "nonveg" not in ct:
        rejected = True
        reasons.append("veg for non-veg request")
    # options (colour etc.) as soft tokens
    for _, v in query.options:
        vt = name_tokens(v)
        if vt and not (vt & ct):
            score -= 0.05
        elif vt:
            score += 0.05
    # penalties
    if c.sponsored:
        score -= 0.15
        reasons.append("sponsored")
    if c.substitute:
        score -= 0.4
        reasons.append("substitute")
    if not c.available:
        score -= 0.6
        reasons.append("unavailable")
    if query.max_unit_price and c.price and (not query.max_unit_price.currency or not c.price.currency or query.max_unit_price.currency == c.price.currency):
        if c.price.amount > query.max_unit_price.amount:
            score -= 0.3
            reasons.append("over unit price cap")
    score = max(0.0, min(1.0, score))
    if rejected:
        score = min(score, 0.1)
    return Scored(c, round(score, 4), rejected, tuple(reasons))


def _material_diff(q: ProductQuery, a: Candidate, b: Candidate) -> bool:
    """True when two candidates are not interchangeable duplicates."""
    if name_tokens(a.title) != name_tokens(b.title):
        return True
    if (a.unit is None) != (b.unit is None) or (a.unit and b.unit and not quantity_equal(a.unit, b.unit)):
        return True
    if (a.pack is None) != (b.pack is None) or (a.pack and b.pack and not pack_equal(a.pack, b.pack)):
        return True
    if not strengths_equal(a.strengths, b.strengths):
        return True
    if a.price and b.price and a.price != b.price:
        return True
    return False


def _opt(c: Candidate) -> AskOption:
    bits = []
    if c.price:
        bits.append(str(c.price))
    if c.unit:
        bits.append(str(c.unit))
    if c.sponsored:
        bits.append("sponsored")
    if not c.available:
        bits.append("unavailable")
    return AskOption(label=c.title[:MAX_OPTION_LABEL], detail=", ".join(bits)[:MAX_OPTION_LABEL], nid=c.nid)


def rank_candidates(
    query: ProductQuery,
    candidates: Iterable[Candidate],
    *,
    min_score: float = 0.5,
    margin: float = 0.12,
    accept_score: float = 0.8,
) -> ProductChoice:
    """Pick one candidate or ask the user.

    chosen     best >= min_score and no materially different runner-up within `margin`
    ask_user   two plausible but different candidates, or best below accept_score with a close runner-up
    not_found  nothing >= min_score (options = closest few)
    """
    scored = sorted((score_candidate(query, c) for c in candidates), key=lambda s: -s.score)
    ranked = tuple(scored)
    live = [s for s in scored if not s.rejected and s.candidate.available]
    if not live or live[0].score < min_score:
        near = [s for s in scored if not s.rejected][:3]
        adj = lambda s: s.score + (0.6 if not s.candidate.available else 0.0)
        near.sort(key=lambda s: -adj(s))
        reason = "unavailable" if near and not near[0].candidate.available and adj(near[0]) >= min_score else "not_found"
        q = f"No confident match for '{query.name[:60]}'. Pick one or refine?" if reason == "not_found" else f"'{query.name[:60]}' looks out of stock. Pick another?"
        return ProductChoice("not_found" if reason == "not_found" else "ask_user", None, ranked, AskUser(reason, q, tuple(_opt(s.candidate) for s in near)))
    best = live[0]
    close = [s for s in live[1:] if best.score - s.score <= margin and s.score >= min_score and _material_diff(query, best.candidate, s.candidate)]
    # a branded / specific query is settled by the brand constraint, not by margin
    if close:
        opts = tuple(_opt(s.candidate) for s in [best, *close][:4])
        return ProductChoice("ask_user", None, ranked, AskUser("ambiguous", f"Several matches for '{query.name[:60]}'. Which one?", opts))
    if best.score < accept_score and len(live) > 1 and live[1].score >= min_score and _material_diff(query, best.candidate, live[1].candidate) and best.score - live[1].score <= 2 * margin:
        opts = tuple(_opt(s.candidate) for s in live[:3])
        return ProductChoice("ask_user", None, ranked, AskUser("ambiguous", f"Not sure which matches '{query.name[:60]}'. Which one?", opts))
    return ProductChoice("chosen", best.candidate, ranked, None)


def find_product(item, nodes: Sequence, **kw) -> ProductChoice:
    """Convenience: intent item + result-page nodes -> choice."""
    return rank_candidates(build_query(item), extract_candidates(nodes), **kw)
