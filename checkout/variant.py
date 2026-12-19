"""Variant selection among non-<select> widgets (tiles, chips, swatches, radio divs,
unlabelled li/div lists, steppers) and select elements.

Pure functions over FormGraph nodes. An option is chosen by its label text and the
choice is verified from the selected state afterwards (aria-checked / pressed /
selected / class delta mapped to Node.checked / Node.selected), never by position
alone. If the page gives no selected-state signal the result is 'unverifiable',
which the engine must surface to the user instead of assuming success.

Unrequested required options (cut type, add-ons, substitution preference, cooking
preference, any required choice with no default) return AskUser.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

from .product import AskOption, AskUser, MAX_OPTION_LABEL, UNAVAILABLE_RE
from .units import (
    canonical_tokens, find_money, find_quantities, name_tokens, nget, node_text, normalize_text, parent_path,
    path_parts, quantity_equal, seg_tag, strip_quantity_text, to_ascii_digits,
)

OPTION_ROLES = {"radio", "option", "tab", "menuitemradio", "checkbox", "switch", "menuitemcheckbox"}
MULTI_ROLES = {"checkbox", "switch", "menuitemcheckbox"}
ASK_ALWAYS = {"cut", "addon", "substitution", "preference"}

_DIM_PATTERNS: tuple[tuple[str, re.Pattern], ...] = tuple(
    (d, re.compile(p, re.IGNORECASE))
    for d, p in (
        ("substitution", r"substitut|replacement|if\s+(?:out\s+of\s+stock|unavailable|not\s+available)|उपलब्ध\s+नहीं|विकल्प\s*चुन"),
        ("addon", r"add[\s-]*ons?|extras?|toppings?|extra\s|insurance|protection|warranty|gift\s*wrap|एड[\s-]*ऑन|अतिरिक्त"),
        ("cut", r"\bcut\b|cut\s*type|preparation|\bprep\b|कट"),
        ("colour", r"colou?rs?|shade|रंग|\brang\b"),
        ("flavour", r"flavou?rs?|taste|स्वाद|\bswad\b"),
        ("size", r"\bsize\b|साइज़?|आकार|\bfit\b|\bwaist\b|\bshoe\b|\bchest\b"),
        ("storage", r"storage|capacity|memory|\bram\b|\brom\b|\bssd\b|\bgb\b"),
        ("weight", r"weight|net\s*(?:wt|qty|quantity)|pack\s*size|\bvolume\b|\bpack\b|वज़?न|मात्रा|\bqty\b|quantity"),
        ("preference", r"cooking|preference|instruction|spic(?:e|iness)|\bsugar\b|\bice\b|doneness|level|पसंद"),
        ("plan", r"\bplan\b|tenure|duration|billing|validity|term\b|period"),
        ("style", r"material|fabric|\btype\b|variant|style|pattern|model|edition|finish|\bpower\b|\blens\b"),
    )
)
_SIZE_WORDS = {"xxs", "xs", "s", "m", "l", "xl", "xxl", "xxxl", "2xl", "3xl", "4xl", "free", "freesize"}
_SIZE_SYN = {"small": "s", "medium": "m", "large": "l", "extra small": "xs", "extra large": "xl", "xx large": "xxl", "double xl": "xxl",
             "छोटा": "s", "मध्यम": "m", "बड़ा": "l", "extra-large": "xl", "x-large": "xl", "xxlarge": "xxl", "xlarge": "xl"}
_COLOURS = {"black", "white", "red", "blue", "green", "yellow", "pink", "brown", "gray", "orange", "purple", "violet", "beige", "navy",
            "maroon", "silver", "gold", "cream", "olive", "teal", "multi", "grey", "turquoise", "khaki", "mustard"}
_OPTIONAL_RE = re.compile(r"\boptional\b|वैकल्पिक", re.IGNORECASE)
_STEPPER_RE = re.compile(r"increase|decrease|increment|decrement|plus|minus|quantity|qty|बढ़ाएं|घटाएं|\badd\b|\bremove\b", re.IGNORECASE)


@dataclass(frozen=True)
class Option:
    nid: str
    label: str            # bounded visible label
    selected: Optional[bool]  # None = page gives no state signal
    disabled: bool = False
    unavailable: bool = False
    value: str = ""       # for <select> options the option text to pick


@dataclass(frozen=True)
class OptionGroup:
    key: str              # stable id: parent path or radio name
    label: str            # bounded group label ("" if unlabelled)
    dimension: str        # size | colour | flavour | weight | cut | addon | ... | unknown
    options: tuple[Option, ...]
    kind: str             # tiles | radio | select | list
    multi: bool = False   # checkboxes: any number selected
    required: bool = True

    def has_state(self) -> bool:
        return any(o.selected is not None for o in self.options)


@dataclass(frozen=True)
class VariantStep:
    dimension: str
    group_label: str
    option_nid: str
    option_label: str
    already_selected: bool = False
    value: str = ""


@dataclass(frozen=True)
class VariantPlan:
    status: str                         # ready | ask_user
    steps: tuple[VariantStep, ...] = ()
    ask: Optional[AskUser] = None
    defaults: tuple[str, ...] = ()      # dimensions left on their preselected default
    preselected_unrequested: tuple[str, ...] = ()  # multi-choice options already ticked, not requested (nids)


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    mismatches: tuple[str, ...] = ()
    unverifiable: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# normalisation / matching
# --------------------------------------------------------------------------

def clean_label(text: str) -> str:
    t = " ".join(text.split())
    t = re.sub(r"\(?\b(?:out\s+of\s+stock|sold\s+out|unavailable|notify\s+me)\b\)?", "", t, flags=re.IGNORECASE)
    t = re.sub(r"^\s*(?:size|colou?r|flavou?r|weight|select|choose)\s*[:\-]\s*", "", t, flags=re.IGNORECASE)
    return " ".join(t.split())[:MAX_OPTION_LABEL]


def dimension_alias(name: str) -> str:
    n = name.strip().lower()
    for d, rx in _DIM_PATTERNS:
        if rx.search(n):
            return d
    return {"color": "colour", "flavor": "flavour", "quantity": "weight", "pack": "weight"}.get(n, n)


def infer_dimension(label: str, option_labels: Sequence[str]) -> str:
    for d, rx in _DIM_PATTERNS:
        if label and rx.search(label):
            return d
    toks = [normalize_text(clean_label(o)) for o in option_labels]
    if toks and sum(1 for t in toks if t in _SIZE_WORDS or t in _SIZE_SYN or re.fullmatch(r"(?:uk|us|eu)?\s*\d{1,2}(?:\.5)?", t)) >= 0.7 * len(toks):
        return "size"
    if toks and sum(1 for t in toks if set(canonical_tokens(t)) & _COLOURS) >= 0.7 * len(toks):
        return "colour"
    if toks and sum(1 for o in option_labels if find_quantities(o)) >= 0.7 * len(toks):
        return "weight"
    return "unknown"


def _norm_option(text: str) -> str:
    t = normalize_text(clean_label(text))
    t = re.sub(r"[–—-]\s*(?:₹|rs\.?|\$).*$", "", t).strip()      # "250 g – ₹199"
    t = re.sub(r"\(.*?\)", " ", t) if re.search(r"[a-z0-9]\s*\(", t) else t
    t = " ".join(t.split())
    t = t.strip(".:")
    t = _SIZE_SYN.get(t, t)
    return t


def _opt_tokens(text: str) -> frozenset[str]:
    return frozenset(canonical_tokens(strip_quantity_text(_norm_option(text)), keep_stopwords=False))


def _equivalent(wanted: str, label: str) -> bool:
    nw, nl = _norm_option(wanted), _norm_option(label)
    if not nw or not nl:
        return False
    if nw == nl:
        return True
    if nw in _SIZE_WORDS or nl in _SIZE_WORDS:
        return _SIZE_SYN.get(nw, nw) == _SIZE_SYN.get(nl, nl) and (nw in _SIZE_WORDS or nw in _SIZE_SYN)
    qw, ql = find_quantities(wanted), find_quantities(label)
    if qw and ql:
        return quantity_equal(qw[0], ql[0]) and (
            not _opt_tokens(wanted) or _opt_tokens(wanted) <= _opt_tokens(label)
        )
    tw, tl = canonical_tokens(nw), canonical_tokens(nl)
    return bool(tw) and tw == tl


def match_options(group: OptionGroup, wanted: str) -> list[Option]:
    """Options whose label means `wanted`. Strong (equivalent) matches win over token-subset matches."""
    strong = [o for o in group.options if _equivalent(wanted, o.label) or (o.value and _equivalent(wanted, o.value))]
    if strong:
        return strong
    wt = _opt_tokens(wanted)
    if not wt:
        return []
    return [o for o in group.options if wt <= _opt_tokens(o.label) and not (find_quantities(wanted) and not find_quantities(o.label))]


# --------------------------------------------------------------------------
# group extraction
# --------------------------------------------------------------------------

def _visible(n) -> bool:
    return nget(n, "visible", True) is not False


def _is_select(n) -> bool:
    return nget(n, "tag", "") == "select" or nget(n, "input_type", "") in ("select", "select-one") or nget(n, "role", "") in ("combobox", "listbox") and bool(nget(n, "options", ()))


def _has_state(n) -> bool:
    return nget(n, "checked", None) is not None or nget(n, "selected", None) is not None


def _sel(n) -> Optional[bool]:
    c, s = nget(n, "checked", None), nget(n, "selected", None)
    if c is None and s is None:
        return None
    return bool(c) or bool(s)


def _is_option_node(n) -> bool:
    if not _visible(n):
        return False
    role, kind, tag, it = nget(n, "role", ""), nget(n, "kind", ""), nget(n, "tag", ""), nget(n, "input_type", "")
    if _is_select(n):
        return False
    if role in OPTION_ROLES or it in ("radio", "checkbox") or kind == "choice":
        return True
    if (kind == "button" or role == "button" or tag == "button") and _has_state(n) and node_text(n):
        t = node_text(n)
        return len(t) <= 40 and not _STEPPER_RE.search(t if len(t) < 3 else "") and not re.fullmatch(r"[+\-−–]", t)
    return False


def _opt_label(n) -> str:
    t = node_text(n, 120)
    return clean_label(t)


def _group_key(n) -> str:
    it = nget(n, "input_type", "")
    nm = nget(n, "name", "")
    if it in ("radio", "checkbox") and nm and it == "radio":
        return f"name:{nm}"
    p = parent_path(nget(n, "nid", ""))
    segs = path_parts(p)
    if segs and seg_tag(segs[-1]) == "label":
        return parent_path(p)
    return p


def _group_label(nodes: Sequence, first_idx: int, key: str, member_nids: set[str]) -> str:
    # container node with its own label / aria
    for n in nodes:
        if nget(n, "nid", "") == key and (nget(n, "label", "") or nget(n, "aria", "")):
            v = str(nget(n, "label", "") or nget(n, "aria", ""))
            if v.strip():
                return " ".join(v.split())[:60]
    for j in range(first_idx - 1, max(-1, first_idx - 9), -1):
        n = nodes[j]
        nid = nget(n, "nid", "")
        if nid in member_nids or not _visible(n):
            continue
        if nget(n, "kind", "") in ("field", "button", "choice") and not nget(n, "text", ""):
            break
        t = " ".join(str(nget(n, "text", "") or nget(n, "label", "") or "").split())
        if not t or len(t) > 40 or re.fullmatch(r"[\W\d]*", t) or (find_money(t) and not re.search(r"[A-Za-zऀ-ॿ]{3,}", re.sub(r"[₹$]|\d|[.,]", "", t))):
            continue
        if _is_option_node(n):
            break
        return t[:60]
    # fall back on the option's own nearby text if it names a dimension
    near = str(nget(nodes[first_idx], "nearby", "") or "")
    if near and any(rx.search(near) for _, rx in _DIM_PATTERNS):
        return " ".join(near.split())[:60]
    return ""


def _short_list_text(n) -> str:
    if not _visible(n) or nget(n, "kind", "text") in ("field", "frame", "captcha", "file"):
        return ""
    t = " ".join(str(nget(n, "text", "") or nget(n, "label", "") or "").split())
    return t if 0 < len(t) <= 24 and len(t.split()) <= 3 else ""


def find_option_groups(nodes: Sequence) -> list[OptionGroup]:
    nodes = list(nodes)
    groups: list[OptionGroup] = []
    used: set[str] = set()

    # 1. select elements
    for i, n in enumerate(nodes):
        if _visible(n) and _is_select(n) and nget(n, "options", ()):
            opts = tuple(
                Option(nget(n, "nid", ""), clean_label(o), None, unavailable=bool(UNAVAILABLE_RE.search(o)), value=clean_label(o))
                for o in nget(n, "options", ()) if clean_label(o) and not re.match(r"^\s*(?:choose|select|--|please)", o, re.IGNORECASE)
            )
            label = _group_label(nodes, i, nget(n, "nid", ""), set()) or str(nget(n, "label", "") or nget(n, "aria", "") or "")
            if opts:
                chosen_val = str(nget(n, "text", "") or "")
                opts = tuple(Option(o.nid, o.label, (o.label == clean_label(chosen_val)) if chosen_val else None, o.disabled, o.unavailable, o.value) for o in opts)
                groups.append(OptionGroup(nget(n, "nid", ""), label[:60], infer_dimension(label, [o.label for o in opts]), opts, "select", False, not _OPTIONAL_RE.search(label)))
                used.add(nget(n, "nid", ""))

    # 2. stateful / role-based options
    by_key: dict[str, list[int]] = {}
    for i, n in enumerate(nodes):
        if _is_option_node(n):
            by_key.setdefault(_group_key(n), []).append(i)
    for key, idxs in by_key.items():
        members = [nodes[i] for i in idxs]
        multi = all((nget(m, "role", "") in MULTI_ROLES or nget(m, "input_type", "") == "checkbox") for m in members)
        if len(members) < 2 and not multi and not key.startswith("name:"):
            continue
        member_nids = {nget(m, "nid", "") for m in members}
        label = _group_label(nodes, idxs[0], key if not key.startswith("name:") else parent_path(nget(members[0], "nid", "")), member_nids)
        opts = tuple(
            Option(
                nget(m, "nid", ""), _opt_label(m), _sel(m),
                disabled=bool(nget(m, "disabled", False)),
                unavailable=bool(UNAVAILABLE_RE.search(node_text(m, 120))),
            )
            for m in members if _opt_label(m)
        )
        if not opts:
            continue
        kind = "radio" if all(nget(m, "input_type", "") == "radio" or nget(m, "role", "") == "radio" for m in members) else "tiles"
        groups.append(OptionGroup(key, label, infer_dimension(label, [o.label for o in opts]), opts, kind, multi, not _OPTIONAL_RE.search(label) and not multi))
        used |= member_nids

    # 3. unlabelled li/div/span lists with no state attrs
    by_parent: dict[str, list[int]] = {}
    for i, n in enumerate(nodes):
        nid = nget(n, "nid", "")
        if nid in used or not _short_list_text(n):
            continue
        tag = nget(n, "tag", "") or seg_tag((path_parts(nid.rsplit("#", 1)[0]) or [""])[-1])
        if tag in ("li", "div", "span", "a", "label", "button", "p") and nget(n, "kind", "text") in ("text", "choice", "button", ""):
            by_parent.setdefault(f"{parent_path(nid)}|{tag}", []).append(i)
    for pk, idxs in by_parent.items():
        if len(idxs) < 2:
            continue
        members = [nodes[i] for i in idxs]
        labels = [_short_list_text(m) for m in members]
        if len(set(l.lower() for l in labels)) < len(labels):
            continue
        key = pk.split("|", 1)[0]
        lab = _group_label(nodes, idxs[0], key, {nget(m, "nid", "") for m in members})
        dim = infer_dimension(lab, labels)
        if dim == "unknown":
            continue
        opts = tuple(Option(nget(m, "nid", ""), clean_label(l), _sel(m), bool(nget(m, "disabled", False)), bool(UNAVAILABLE_RE.search(l))) for m, l in zip(members, labels))
        groups.append(OptionGroup(key, lab, dim, opts, "list", False, not _OPTIONAL_RE.search(lab)))
    groups.sort(key=lambda g: min((i for i, n in enumerate(nodes) if nget(n, "nid", "") in {o.nid for o in g.options}), default=0))
    return groups


@dataclass(frozen=True)
class Stepper:
    plus_nid: str
    minus_nid: str
    value: Optional[int]
    value_nid: str = ""


def find_steppers(nodes: Sequence) -> list[Stepper]:
    """Quantity steppers: sibling +/- buttons (by text or aria) with an adjacent numeric value."""
    by_parent: dict[str, list] = {}
    for n in nodes:
        if _visible(n):
            by_parent.setdefault(parent_path(nget(n, "nid", "")), []).append(n)
    out = []
    for p, ns in by_parent.items():
        plus = next((n for n in ns if re.search(r"increase|increment|plus|add one|बढ़ाएं|^\s*\+\s*$", node_text(n) + " " + str(nget(n, "aria", "")), re.IGNORECASE) and (nget(n, "kind", "") == "button" or nget(n, "tag", "") == "button")), None)
        minus = next((n for n in ns if re.search(r"decrease|decrement|minus|remove one|घटाएं|^\s*[-−–]\s*$", node_text(n) + " " + str(nget(n, "aria", "")), re.IGNORECASE) and (nget(n, "kind", "") == "button" or nget(n, "tag", "") == "button")), None)
        if plus is None or minus is None:
            continue
        val_n = next((n for n in ns if re.fullmatch(r"\d{1,3}", to_ascii_digits(node_text(n)).strip() or "x")), None)
        out.append(Stepper(nget(plus, "nid", ""), nget(minus, "nid", ""), int(to_ascii_digits(node_text(val_n))) if val_n is not None else None, nget(val_n, "nid", "") if val_n is not None else ""))
    return out


# --------------------------------------------------------------------------
# choose + verify
# --------------------------------------------------------------------------

def _ask_opts(group: OptionGroup) -> tuple[AskOption, ...]:
    return tuple(AskOption(o.label, "unavailable" if o.unavailable or o.disabled else "", o.nid) for o in group.options[:8])


def _gname(g: OptionGroup) -> str:
    return (g.label or g.dimension)[:40]


def choose_variants(groups: Sequence[OptionGroup], wanted: Optional[Mapping[str, str]] = None) -> VariantPlan:
    """Plan option clicks for the requested variant values.

    wanted maps dimension (size, colour, flavour, weight, cut...) to the requested value.
    Anything required, unrequested, and without a safe default becomes AskUser.
    """
    req: dict[str, str] = {dimension_alias(k): str(v) for k, v in (wanted or {}).items() if str(v).strip()}
    steps: list[VariantStep] = []
    defaults: list[str] = []
    pre: list[str] = []
    claimed: set[str] = set()

    def step_for(g: OptionGroup, o: Option) -> VariantStep:
        return VariantStep(g.dimension, g.label, o.nid, o.label, bool(o.selected), o.value)

    def apply(g: OptionGroup, dim: str, value: str):
        ms = match_options(g, value)
        if not ms:
            return AskUser("option_missing", f"'{value[:40]}' is not offered for {_gname(g)}. Pick one?", _ask_opts(g), "variant")
        ok = [o for o in ms if not (o.unavailable or o.disabled)]
        if not ok:
            return AskUser("unavailable", f"'{value[:40]}' is unavailable for {_gname(g)}. Pick another?", _ask_opts(g), "variant")
        if len(ok) > 1 and len({_norm_option(o.label) for o in ok}) > 1:
            return AskUser("ambiguous", f"'{value[:40]}' matches several {_gname(g)} options. Which one?", tuple(AskOption(o.label, "", o.nid) for o in ok[:6]), "variant")
        steps.append(step_for(g, ok[0]))
        return None

    # pass 1: dimension-keyed
    unused = dict(req)
    for g in groups:
        if g.dimension in req and g.dimension not in claimed:
            ask = apply(g, g.dimension, req[g.dimension])
            if ask:
                return VariantPlan("ask_user", tuple(steps), ask, tuple(defaults), tuple(pre))
            claimed.add(g.key)
            unused.pop(g.dimension, None)
    # pass 2: unlabelled/unknown groups matched by value
    for dim, val in list(unused.items()):
        hits = [g for g in groups if g.key not in claimed and (g.dimension in ("unknown", "style") or not g.label) and match_options(g, val)]
        if len(hits) == 1:
            ask = apply(hits[0], dim, val)
            if ask:
                return VariantPlan("ask_user", tuple(steps), ask, tuple(defaults), tuple(pre))
            claimed.add(hits[0].key)
            unused.pop(dim)
    if unused:
        dim, val = next(iter(unused.items()))
        near = tuple(AskOption(o.label, _gname(g), o.nid) for g in groups if g.key not in claimed for o in g.options[:4])[:8]
        return VariantPlan("ask_user", tuple(steps), AskUser("option_missing", f"Could not find a {dim} option for '{val[:40]}'. Which one?", near, "variant"), tuple(defaults), tuple(pre))
    # pass 3: unrequested groups
    for g in groups:
        if g.key in claimed:
            continue
        if g.multi:
            pre += [o.nid for o in g.options if o.selected]
            continue
        if len(g.options) < 2 or not g.required:
            continue
        sel = [o for o in g.options if o.selected]
        if g.dimension in ASK_ALWAYS:
            return VariantPlan("ask_user", tuple(steps), AskUser("unrequested_option", f"{_gname(g) or 'An option'} needs a choice you did not specify. Which one?", _ask_opts(g), "variant"), tuple(defaults), tuple(pre))
        if sel and not (sel[0].unavailable or sel[0].disabled):
            defaults.append(g.dimension)
            continue
        if g.has_state() or g.dimension != "unknown":
            return VariantPlan("ask_user", tuple(steps), AskUser("unrequested_option", f"Which {_gname(g) or 'option'} do you want?", _ask_opts(g), "variant"), tuple(defaults), tuple(pre))
    return VariantPlan("ready", tuple(steps), None, tuple(defaults), tuple(pre))


def verify_selection(groups_after: Sequence[OptionGroup], plan: VariantPlan) -> VerifyResult:
    """Check the plan took effect using selected state only.

    A group with no state signal on any option is reported unverifiable; the caller
    must not treat a click as success then.
    """
    mism: list[str] = []
    unver: list[str] = []
    for st in plan.steps:
        g = next((g for g in groups_after if any(o.nid == st.option_nid for o in g.options)), None)
        if g is None:
            g = next((g for g in groups_after if g.dimension == st.dimension and any(_equivalent(st.option_label, o.label) for o in g.options)), None)
        if g is None:
            mism.append(f"{st.dimension}: group gone")
            continue
        if g.kind == "select":
            sel = [o for o in g.options if o.selected]
            if not sel:
                unver.append(f"{st.dimension}: select value not readable")
            elif not _equivalent(st.option_label, sel[0].label):
                mism.append(f"{st.dimension}: {sel[0].label[:30]} != {st.option_label[:30]}")
            continue
        if not g.has_state():
            unver.append(f"{st.dimension}: no selected-state signal")
            continue
        target = next((o for o in g.options if o.nid == st.option_nid), None) or next((o for o in g.options if _equivalent(st.option_label, o.label)), None)
        if target is None or not target.selected:
            mism.append(f"{st.dimension}: '{st.option_label[:30]}' not selected")
        elif not g.multi and any(o.selected and o.nid != target.nid for o in g.options):
            mism.append(f"{st.dimension}: more than one option selected")
    return VerifyResult(not mism and not unver, tuple(mism), tuple(unver))
