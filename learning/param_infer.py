"""param_infer: turn the literals of one demonstrated task into {slots}, and fill them again safely.

A skill learned from "play lofi beats on youtube" holds the step  web_go -> youtube.com/results?search_query=lofi+beats.
This module compares the utterance with the step arguments and rewrites the part that came from the user's words:

    infer(utterance, steps)  -> (steps_with_slots, params)      params = {name: {"type", "example", ...}}
    bind(steps, values)      -> steps with every {slot} filled; every value goes through sanitize.validate_param
    extract_from_template_match(slots, params) -> {name: value}  from a trigger template match ("play {query}")
    infer_full(...)          -> Inference(steps, params, trigger)  with the trigger template as well

How a slot is found (never guessed):
  * exact or casefolded match of an utterance span (1-6 words) with a whole argument, or with a piece of one on word
    boundaries; a number word ("fifty") matches the number 50; "lofi+beats" and "lofi%20beats" match "lofi beats"
  * a span that occurs twice in the utterance, or a number that fits arguments under different keys, is ambiguous:
    the literal stays (a wrong slot would silently do the wrong thing, a literal only does the old thing)
  * SUGILITE style: when a step records the family of elements the user chose from (annot.family =
    {"key": "label", "items": [...], "picked": "..."} or the `families` argument), the picked argument becomes {item}
    when the utterance names that item
  * the slot's type comes from where it sits (sanitize's rules): number, url, urlpart, path, name, text, target
  * secrets are never slotted: no example, default or slot is made from anything the secrets guard flags, and from
    any argument whose key looks like a password, token, code or card
  * no shell command ever gets a slot ("run" steps and cmd/script keys are left alone), and the tool never adds a
    default value: an unfilled slot makes bind() refuse instead of replaying the example
Imports only core (plus lazy, optional sanitize / secrets_guard / injection_guard); every module being absent
degrades to a stricter built-in check.
"""
from __future__ import annotations

import copy
import dataclasses
import importlib
import re
from typing import Any
from urllib.parse import quote

from . import core  # noqa: F401  (the module convention: everything hangs off core)

MAX_SPAN_WORDS = 6
MAX_UTTERANCE = 600
MAX_FAMILY = 30

_SLOT = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_EDGE = ".,!?;:\"'“”‘’()[]"
_NUM_RX = re.compile(r"^[+-]?\d[\d,]*(?:\.\d+)?%?$")

STOPWORDS = frozenset("""a an the and or but of to in on at for from by with into onto up down off out over under
this that these those it its my me i you your our please can could would will just then now also some any all
open play go goto launch start run show find search look put set make get take turn use do does did is are was be
type write say tell click press hit select choose pick new next last first one ones thing stuff nimbus hey ok okay
again back more less""".split())

# argument keys that are never worth slotting: coordinates, timings, enums, selectors, the observed-result keys
_NEVER_KEYS = {"x", "y", "x2", "y2", "w", "h", "r", "ms", "t", "ok", "result", "dropped", "button", "shape",
               "action", "mute", "selector", "align", "font", "hint"}
_NEVER_DO_KEYS = {("web_click", "n")}
_SHELL_KEYS = {"cmd", "command", "script", "shell", "exec", "sh", "bash", "args_str"}
_SECRET_KEY = re.compile(r"pass(word|wd)?|secret|token|otp|passcode|cvv|cvc|card|api[_-]?key|pin$|credential|auth",
                         re.I)
_SKIP_STEP_KEYS = {"do", "call", "expect", "annot", "say", "ok", "ms", "t", "result", "dropped", "label"}

_NUMBER_KEYS = {"n", "count", "notches", "dy", "dx", "change", "set", "tab", "seconds", "size", "width", "points"}
_PATH_KEYS = {"path", "file", "dir", "folder", "filename", "dest", "src", "source_path"}
_NAME_KEYS = {"to", "app", "name", "window", "what"}
_NAME_FOR_KEY = {"query": "query", "text": "text", "value": "value", "to": "name", "name": "name", "app": "app",
                 "window": "window", "target": "target", "url": "url", "what": "what", "label": "label",
                 "n": "count", "count": "count", "change": "amount", "set": "level", "seconds": "seconds",
                 "tab": "tab", "notches": "notches", "size": "size", "file": "path", "path": "path",
                 "folder": "folder", "dir": "folder", "filename": "filename", "dest": "dest", "src": "src"}
# strictest first: when one spoken span fills several arguments the group gets the strictest type
_TYPE_RANK = ("number", "path", "url", "target", "name", "urlpart", "text")
_COMPATIBLE = {"text", "name", "urlpart", "target"}

_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
         "eighty": 80, "ninety": 90}
_SPOKEN_DOT = re.compile(r"\s+dot\s+", re.I)


class BindError(ValueError):
    """bind() refused: a value is missing, has the wrong shape, or looks like an injection."""


@dataclasses.dataclass
class Inference:
    steps: list
    params: dict
    trigger: str = ""

    def __iter__(self):
        yield self.steps
        yield self.params


# ---------------------------------------------------------------- optional sibling modules
def _mod(name: str):
    try:
        return importlib.import_module(f"{__package__}.{name}")
    except Exception:  # noqa: BLE001
        return None


def _is_secret(text: Any) -> bool:
    if not isinstance(text, str) or not text:
        return False
    sg = _mod("secrets_guard")
    if sg is not None:
        try:
            return bool(sg.scan(text))
        except Exception:  # noqa: BLE001
            return True  # cannot tell -> treat as secret (fail closed)
    return bool(re.search(r"(?i)\b(password|passwd|secret|token|api[_ -]?key)\b|\b(?:\d[ -]?){13,19}\b|sk-[A-Za-z0-9]{16,}",
                          text))


def _fallback_valid(value: Any, typ: str) -> bool:
    """Used only when sanitize is missing: strict and small."""
    if typ == "number":
        return _number_of(value) is not None
    if not isinstance(value, str) or not value or len(value) > 400:
        return False
    if re.search(r"[\x00-\x1f\x7f-\x9f;&|`$<>\\{}\n\r]|\.\.|%2e|%2f|%0a", value, re.I) or value.startswith("-"):
        return False
    if re.match(r"(?i)^(javascript|data|file|vbscript):", value):
        return False
    if typ == "url":
        return bool(re.match(r"(?i)^(https?://)?[\w.\-]+(:\d+)?([/?#]\S*)?$", value))
    return True


def _valid(name: str, value: Any, typ: str) -> bool:
    san = _mod("sanitize")
    if san is not None:
        try:
            return bool(san.validate_param(name, value, typ))
        except Exception:  # noqa: BLE001
            return False
    return _fallback_valid(value, typ)


# ---------------------------------------------------------------- numbers
def _number_of(value: Any):
    """int/float for digits ('1,000', '3.5', '50%'), numeric int/float, or a number-word phrase; else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if value == value and abs(value) != float("inf") else None
    if not isinstance(value, str):
        return None
    s = value.strip().lower()
    if _NUM_RX.match(s):
        s = s.rstrip("%").replace(",", "")
        try:
            f = float(s)
        except ValueError:
            return None
        return int(f) if f == int(f) and "." not in s else f
    words = [w for w in re.split(r"[\s-]+", s) if w and w != "and"]
    return _words_to_number(words)


def _words_to_number(words: list):
    if not words:
        return None
    total, cur, seen = 0, 0, False
    for w in words:
        if w in _UNITS:
            cur += _UNITS[w]
        elif w in _TENS:
            cur += _TENS[w]
        elif w == "a" and not seen and len(words) > 1:
            cur += 1
        elif w == "hundred":
            cur = (cur or 1) * 100
        elif w == "thousand":
            total += (cur or 1) * 1000
            cur = 0
        else:
            return None
        seen = True
    return total + cur


def _num_str(n) -> str:
    return str(int(n)) if isinstance(n, float) and n == int(n) else str(n)


# ---------------------------------------------------------------- utterance
@dataclasses.dataclass
class _Tok:
    a: int
    b: int
    text: str


def _tokens(utt: str) -> list:
    out = []
    for m in re.finditer(r"\S+", utt):
        a, b = m.start(), m.end()
        while a < b and utt[a] in _EDGE:
            a += 1
        while b > a and utt[b - 1] in _EDGE:
            b -= 1
        if b > a:
            out.append(_Tok(a, b, utt[a:b]))
    return out


def _stop_only(span: str) -> bool:
    ws = re.findall(r"[\w']+", span.lower())
    return not ws or all(w in STOPWORDS for w in ws)


def _spans(utt: str, toks: list) -> list:
    """(a, b, text) for every 1..6 word span, longest first."""
    out = []
    for i in range(len(toks)):
        for j in range(i, min(len(toks), i + MAX_SPAN_WORDS)):
            a, b = toks[i].a, toks[j].b
            out.append((a, b, utt[a:b]))
    out.sort(key=lambda s: -(s[1] - s[0]))
    return out


def _boundary_positions(hay: str, needle: str) -> list:
    out, start = [], 0
    while needle:
        p = hay.find(needle, start)
        if p < 0:
            break
        before = hay[p - 1] if p else ""
        after = hay[p + len(needle)] if p + len(needle) < len(hay) else ""
        ok_l = not (before.isalnum() and needle[0].isalnum())
        ok_r = not (after.isalnum() and needle[-1].isalnum())
        if ok_l and ok_r:
            out.append(p)
        start = p + 1
    return out


def _forms(span: str) -> list:
    """Ways the span may be written inside an argument."""
    forms = [span]
    if " " in span:
        forms += [span.replace(" ", "+"), span.replace(" ", "%20"), span.replace(" ", "-"), span.replace(" ", "_")]
    n = _number_of(span)
    if n is not None and not re.fullmatch(r"[+-]?[\d.,]+%?", span.strip()):
        forms.append(_num_str(n))
    if _SPOKEN_DOT.search(span):
        forms.append(_SPOKEN_DOT.sub(".", span))
    return list(dict.fromkeys(forms))


# ---------------------------------------------------------------- step walking
@dataclasses.dataclass
class _Leaf:
    idx: int
    path: tuple          # from the step root: ("args", "query") or ("query",) or ("rev", "args", "text")
    step_i: int
    do: str
    key: str
    value: Any
    in_rev: bool = False


def _walk_step(step: dict, si: int, out: list, prefix: tuple = (), do: str = "", in_rev: bool = False) -> None:
    do = str(step.get("do") or step.get("call") or do)
    for k, v in step.items():
        if k == "rev" and isinstance(v, dict) and not in_rev:
            _walk_step(v, si, out, prefix + ("rev",), do, True)
        elif k in _SKIP_STEP_KEYS or k == "rev":
            continue
        elif k == "args" and isinstance(v, dict):
            _walk_val(v, si, out, prefix + ("args",), do, "", in_rev)
        else:
            _walk_val(v, si, out, prefix + (k,), do, k, in_rev)


def _walk_val(v: Any, si: int, out: list, path: tuple, do: str, key: str, in_rev: bool) -> None:
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(k, str):
                _walk_val(x, si, out, path + (k,), do, k, in_rev)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _walk_val(x, si, out, path + (i,), do, key, in_rev)
    elif isinstance(v, str) or (isinstance(v, (int, float)) and not isinstance(v, bool)):
        out.append(_Leaf(len(out), path, si, do, key, v, in_rev))


def _get(obj: Any, path: tuple):
    for p in path:
        obj = obj[p]
    return obj


def _set(obj: Any, path: tuple, value: Any) -> None:
    for p in path[:-1]:
        obj = obj[p]
    obj[path[-1]] = value


def _eligible(leaf: _Leaf) -> bool:
    k = leaf.key
    if not k or k in _NEVER_KEYS or k in _SHELL_KEYS or leaf.do == "run":
        return False
    if (leaf.do, k) in _NEVER_DO_KEYS or _SECRET_KEY.search(k):
        return False
    if isinstance(leaf.value, str):
        if not leaf.value.strip() or len(leaf.value) > 400 or _SLOT.search(leaf.value) or _is_secret(leaf.value):
            return False
    return True


def _is_url_pos(do: str, key: str, s: str) -> bool:
    return key == "url" or (do == "web_go" and key == "target") or bool(re.match(r"(?i)^(?:https?://|www\.)", s))


def _host_end(s: str) -> int:
    m = re.match(r"(?i)^(?:[a-z][a-z0-9+.\-]*://)?[^/?#]*", s)
    return m.end() if m else 0


_QUERY_NAMES = {"q": "query", "query": "query", "search": "query", "search_query": "query", "s": "query",
                "k": "query", "term": "query", "text": "query", "keyword": "query", "keywords": "query"}


def _slot_type(do: str, key: str, whole: bool, first: bool, s: str) -> str | None:
    """Mirror of sanitize's rule for where a {slot} may sit; None = not allowed."""
    if key in _SHELL_KEYS or do == "run":
        return None
    in_url = _is_url_pos(do, key, s)
    if in_url:
        return "url" if whole else (None if first else "urlpart")
    if key == "keys":
        return None
    if key == "target":
        return "target" if whole else None
    if key in _NUMBER_KEYS:
        return "number" if whole else None
    if key in _PATH_KEYS:
        return "path" if whole else None
    if key in _NAME_KEYS:
        return "name" if whole else None
    return "text"


@dataclasses.dataclass
class _Prop:
    leaf: _Leaf
    a: int               # utterance interval
    b: int
    start: int           # position inside the leaf string (numbers: 0, len)
    end: int
    whole: bool
    typ: str
    example: Any
    key: str             # grouping identity of the spoken span (casefolded text, or number)
    numeric: bool = False
    family: dict | None = None


def _slot_errors(steps: list) -> list:
    san = _mod("sanitize")
    if san is None:
        return []
    try:
        return [e for e in san.validate_steps(steps) if "slot" in e]
    except Exception:  # noqa: BLE001
        return ["sanitize failed"]


# ---------------------------------------------------------------- proposals
def _number_mentions(utt: str, toks: list) -> list:
    """(a, b, value) for every number in the utterance: digits and spoken numbers."""
    out, i = [], 0
    while i < len(toks):
        n = None
        for j in range(min(len(toks), i + 5), i, -1):
            piece = utt[toks[i].a:toks[j - 1].b]
            v = _number_of(piece)
            if v is not None:
                n = (toks[i].a, toks[j - 1].b, v)
                i = j - 1
                break
        if n:
            out.append(n)
        i += 1
    return out


def _string_props(leaf: _Leaf, spans: list, utt_cf: str) -> list:
    s = leaf.value
    scf = s.casefold()
    if len(scf) != len(s):
        scf = s.lower()
    props = []
    for a, b, text in spans:
        if _stop_only(text):
            continue
        if re.search(r"[A-Za-z]", text) and _number_of(text) is not None:
            continue    # a spoken number ("fifty") never becomes a text slot for the literal "50": numeric keys only
        for form in _forms(text):
            f = form.casefold() if len(form.casefold()) == len(form) else form.lower()
            if not f:
                continue
            if f == scf or f == scf.strip():
                typ = _slot_type(leaf.do, leaf.key, True, True, s)
                if typ:
                    props.append(_Prop(leaf, a, b, 0, len(s), True, typ, text, text.casefold()))
                break
            if len(f) < 3 and not re.search(r"\d", f):
                continue
            pos = _boundary_positions(scf, f)
            if len(pos) == 1:
                p = pos[0]
                if _is_url_pos(leaf.do, leaf.key, s) and p < _host_end(s):
                    break          # never slot the scheme or host of a URL piecemeal
                typ = _slot_type(leaf.do, leaf.key, False, p == 0, s)
                if typ:
                    props.append(_Prop(leaf, a, b, p, p + len(f), False, typ, text, text.casefold()))
                break
    return props


def _numeric_props(leaf: _Leaf, mentions: list) -> list:
    if leaf.key not in _NUMBER_KEYS:
        return []
    want = _number_of(leaf.value)
    if want is None:
        return []
    typ = "number"
    hits = [m for m in mentions if m[2] == want]
    return [_Prop(leaf, a, b, 0, len(str(leaf.value)), True, typ, want, f"#{_num_str(want)}", numeric=True)
            for a, b, _ in hits]


def _family_props(steps: list, leaves: list, utt: str, spans: list, families: list, claimed: set) -> list:
    out = []
    for fam in families:
        items = fam.get("items")
        picked = fam.get("picked")
        if not isinstance(items, list) or not isinstance(picked, str) or len(items) < 2:
            continue
        items = [str(x) for x in items[:200]]
        if picked.casefold() not in {x.casefold() for x in items} or any(_is_secret(x) for x in items):
            continue
        si, key = fam.get("step"), fam.get("key")
        targets = [lf for lf in leaves if isinstance(lf.value, str) and lf.value.strip().casefold() == picked.casefold()
                   and (si is None or lf.step_i == si) and (not key or lf.key == key) and _eligible(lf)]
        if not targets:
            continue
        claimed.update(lf.idx for lf in targets)   # a family's picked value is only ever slotted as {item}
        pcf = picked.casefold()
        best = None
        for a, b, text in spans:
            if _stop_only(text) or (len(text) < 3 and not text.isdigit()):
                continue
            tcf = text.casefold()
            if tcf == pcf or _boundary_positions(pcf, tcf):
                best = (a, b, text)
                break
        if not best:
            continue
        a, b, text = best
        if len(_boundary_positions(utt.casefold(), text.casefold())) != 1:
            continue
        # other family members matching the same words would make "the picked one" unclear
        if sum(1 for x in items if _boundary_positions(x.casefold(), text.casefold())) > 1 and text.casefold() != pcf:
            continue
        shown = {"items": [x[:120] for x in items[:MAX_FAMILY]], "picked": picked[:120], "key": key or targets[0].key}
        for lf in targets:
            typ = _slot_type(lf.do, lf.key, True, True, lf.value)
            if typ in ("name", "text"):
                out.append(_Prop(lf, a, b, 0, len(lf.value), True, typ, text, text.casefold(), family=shown))
    return out


# ---------------------------------------------------------------- inference
def _group_type(types: set) -> str | None:
    if len(types) == 1:
        return next(iter(types))
    if types <= _COMPATIBLE:
        return next(t for t in _TYPE_RANK if t in types)
    return None


def _slot_name(base_key: str, typ: str, used: set, family: bool, hint: str = "") -> str:
    base = "item" if family else (hint or _NAME_FOR_KEY.get(base_key) or re.sub(r"[^a-z0-9_]", "_", base_key.lower()))
    if not family and not hint and typ in ("url", "urlpart") and base_key in ("target", "url"):
        base = "url" if typ == "url" else "part"
    if not re.match(r"^[a-z_]", base or ""):
        base = {"number": "number", "url": "url", "path": "path"}.get(typ, "text")
    name, i = base, 2
    while name in used:
        name, i = f"{base}_{i}", i + 1
    used.add(name)
    return name


def infer_full(utterance: str, steps: list, families: list | None = None) -> Inference:
    """infer() plus the trigger template ('play {query} on youtube'). The input steps are never modified."""
    out = copy.deepcopy(steps) if isinstance(steps, list) else []
    utt = re.sub(r"\s+", " ", str(utterance or "")).strip()[:MAX_UTTERANCE]
    if not utt or not out or any(not isinstance(s, dict) for s in out):
        return Inference(out, {}, utt)
    toks = _tokens(utt)
    spans = _spans(utt, toks)
    utt_cf = utt.casefold()
    leaves: list = []
    for i, s in enumerate(out):
        _walk_step(s, i, leaves, (i,))
    fams = list(families or [])
    for i, s in enumerate(out):
        a = s.get("annot")
        if isinstance(a, dict) and isinstance(a.get("family"), dict):
            fams.append({**a["family"], "step": i})

    fam_leaves: set = set()
    props: list = _family_props(out, leaves, utt, spans, [f for f in fams if isinstance(f, dict)], fam_leaves)
    mentions = _number_mentions(utt, toks)
    for lf in leaves:
        if lf.idx in fam_leaves or not _eligible(lf):
            continue
        if lf.key in _NUMBER_KEYS or (isinstance(lf.value, (int, float))):
            props += _numeric_props(lf, mentions)
        elif isinstance(lf.value, str):
            props += _string_props(lf, spans, utt_cf)

    # ambiguity: the same words said twice, or a number that fits arguments under different keys
    props = [p for p in props if not _secret_span(utt, toks, p.a, p.b)]
    kept = []
    for p in props:
        if p.numeric:
            if sum(1 for m in mentions if m[2] == _number_of(p.leaf.value)) > 1:
                continue
            keys = {(q.leaf.do, q.leaf.key) for q in props if q.key == p.key and q.numeric}
            if len(keys) > 1:
                continue
        elif len(_boundary_positions(utt_cf, p.key)) > 1 and p.family is None:
            continue
        elif p.family is not None and len(_boundary_positions(utt_cf, p.key)) > 1:
            continue
        kept.append(p)

    # a group = every proposal with the same utterance interval; pick non-overlapping, longest words first
    groups: dict = {}
    for p in kept:
        groups.setdefault((p.a, p.b), []).append(p)
    ordered = sorted(groups.items(), key=lambda kv: (-(kv[0][1] - kv[0][0]), min(q.leaf.idx for q in kv[1])))
    accepted: list = []        # (a, b, props)
    for (a, b), ps in ordered:
        if any(a < ob and oa < b for oa, ob, _ in accepted):
            continue
        if any(q.leaf.idx == r.leaf.idx and q.start < r.end and r.start < q.end
               for _, _, others in accepted for q in others for r in ps):
            continue
        types = {p.typ for p in ps}
        t = _group_type(types)
        if t is None or (any(p.family for p in ps) and not all(p.family for p in ps)):
            continue
        accepted.append((a, b, ps))
    accepted.sort(key=lambda g: min(q.leaf.idx for q in g[2]))

    params: dict = {}
    used: set = set()
    applied: list = []         # (a, b, name)
    edits: dict = {}           # leaf idx -> [(start, end, new length)] of replacements already made
    for a, b, ps in accepted:
        typ = _group_type({p.typ for p in ps})
        fam = next((p.family for p in ps if p.family), None)
        name = _slot_name(ps[0].leaf.key, typ, used, fam is not None, _name_hint(ps[0]))
        example = ps[0].example
        if typ == "number":
            example = _number_of(example)
        if example is None or _is_secret(str(example)) or not _valid(name, example, typ):
            used.discard(name)
            continue
        trial = copy.deepcopy(out)
        by_leaf: dict = {}
        for p in ps:
            by_leaf.setdefault(p.leaf.idx, []).append(p)
        for idx, lps in by_leaf.items():
            lf = leaves[idx]
            cur = _get(trial, lf.path)
            if not isinstance(cur, str):
                cur = str(cur)
            for p in sorted(lps, key=lambda q: -q.start):
                if p.whole:
                    cur = "{" + name + "}"
                    continue
                # earlier groups already rewrote this leaf: shift the positions measured on the original text
                sh = sum(nl - (e - s) for s, e, nl in edits.get(idx, []) if e <= p.start)
                cur = cur[:p.start + sh] + "{" + name + "}" + cur[p.end + sh:]
            _set(trial, lf.path, cur)
        if _slot_errors(trial) or _bad_slots(trial):
            used.discard(name)
            continue
        out = trial
        for idx, lps in by_leaf.items():
            for p in lps:
                edits.setdefault(idx, []).append((p.start, p.end, len(name) + 2))
        spec = {"type": typ, "example": example, "source": "family" if fam else "utterance", "required": True,
                "used_in": sorted({".".join(str(x) for x in ps[i].leaf.path) for i in range(len(ps))})}
        if fam:
            spec["family"] = fam["items"]
            spec["picked"] = fam["picked"]
        params[name] = spec
        applied.append((a, b, name))
    trigger = _template(utt, applied)
    return Inference(out, params, trigger)


def _name_hint(p: "_Prop") -> str:
    """'...?search_query={x}' -> 'query': the URL parameter the words went into says what they are."""
    if p.whole or not isinstance(p.leaf.value, str):
        return ""
    m = re.search(r"[?&;/]([A-Za-z_]+)=$", p.leaf.value[:p.start])
    return _QUERY_NAMES.get(m.group(1).lower(), "") if m else ""


_SECRET_WORD = re.compile(r"(?i)^(pass(word|wd|code|phrase)s?|pin|otp|secret|token|cvv|cvc|credentials?|apikey|"
                          r"2fa|passwd)$")


def _secret_span(utt: str, toks: list, a: int, b: int) -> bool:
    """Words that overlap a secret the guard finds, or that follow 'password' / 'pin' / 'token' ..."""
    sg = _mod("secrets_guard")
    if sg is not None:
        try:
            for f in sg.scan(utt):
                fa, fb = f.span
                if fa < b and a < fb:
                    return True
        except Exception:  # noqa: BLE001
            return True
    before = [t.text for t in toks if t.b <= a][-3:]
    return any(_SECRET_WORD.match(w.strip(".,:;!?")) for w in before)


def _bad_slots(steps: list) -> bool:
    """Fallback structural check when sanitize is absent: slots only in args strings of non-shell keys."""
    leaves: list = []
    for i, s in enumerate(steps):
        _walk_step(s, i, leaves, (i,))
    for lf in leaves:
        if isinstance(lf.value, str) and _SLOT.search(lf.value):
            if lf.key in _SHELL_KEYS or lf.do == "run":
                return True
            if re.search(r"[{}]", _SLOT.sub("", lf.value)):
                return True
    return False


def _template(utt: str, applied: list) -> str:
    out, pos = [], 0
    for a, b, name in sorted(applied):
        out.append(utt[pos:a].replace("{", "").replace("}", ""))
        out.append("{" + name + "}")
        pos = b
    out.append(utt[pos:].replace("{", "").replace("}", ""))
    return re.sub(r"\s+", " ", "".join(out)).strip().rstrip(".!?, ")


def infer(utterance: str, steps: list, families: list | None = None) -> tuple:
    """(steps_with_slots, params). Same steps and {} when nothing in the utterance can be tied to an argument."""
    r = infer_full(utterance, steps, families)
    return r.steps, r.params


# ---------------------------------------------------------------- bind
def _all_slots(steps: list) -> list:
    found: list = []
    leaves: list = []
    for i, s in enumerate(steps):
        _walk_step(s, i, leaves, (i,))
    for lf in leaves:
        if isinstance(lf.value, str):
            found += _SLOT.findall(lf.value)
    return list(dict.fromkeys(found))


def _position_types(steps: list) -> dict:
    san = _mod("sanitize")
    if san is not None:
        try:
            return dict(san.slot_types(steps))
        except Exception:  # noqa: BLE001
            pass
    types: dict = {}
    leaves: list = []
    for i, s in enumerate(steps):
        _walk_step(s, i, leaves, (i,))
    for lf in leaves:
        if not isinstance(lf.value, str):
            continue
        for m in _SLOT.finditer(lf.value):
            whole = m.start() == 0 and m.end() == len(lf.value)
            t = _slot_type(lf.do, lf.key, whole, m.start() == 0, lf.value) or "name"
            old = types.get(m.group(1))
            types[m.group(1)] = t if not old else next(x for x in _TYPE_RANK if x in (old, t))
    return types


def _normalise_params(params: Any) -> dict:
    if isinstance(params, dict):
        return {k: (v if isinstance(v, dict) else {"type": str(v)}) for k, v in params.items()}
    if isinstance(params, list):
        return {p["name"]: p for p in params if isinstance(p, dict) and isinstance(p.get("name"), str)}
    return {}


def coerce(value: Any, typ: str):
    """Tidy a spoken value for its type ('fifty' -> 50, 'youtube dot com' -> 'youtube.com'); None when impossible."""
    if typ == "number":
        return _number_of(value)
    if not isinstance(value, str):
        return None
    v = value.strip()
    while len(v) > 1 and v[0] in "\"'“‘" and v[-1] in "\"'”’":
        v = v[1:-1].strip()
    v = v.rstrip(".,!?;:").strip() if typ in ("name", "text", "url", "urlpart", "target") else v.strip()
    if typ in ("url", "target") and not re.search(r"[/:]", v):
        v = _SPOKEN_DOT.sub(".", v).replace(" ", "") if _SPOKEN_DOT.search(v) else v
    return re.sub(r"\s+", " ", v) if typ in ("name", "text", "urlpart") else v


def bind(steps: list, values: dict, params: Any = None) -> list:
    """Fill every {slot}. Raises BindError when a value is missing or fails sanitize.validate_param, when it looks
    like a secret or a prompt injection, or when the bound steps no longer validate. Returns new steps."""
    if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
        raise BindError("steps are not a list of steps")
    values = dict(values or {})
    spec = _normalise_params(params)
    ptypes = _position_types(steps)
    needed = _all_slots(steps)
    final: dict = {}
    problems: list = []
    for name in needed:
        if name not in values:
            problems.append(f"missing value for {{{name}}}")
    for name, raw in values.items():
        types = [t for t in (ptypes.get(name), (spec.get(name) or {}).get("type")) if t]
        types = list(dict.fromkeys(types)) or ["text"]
        v = raw
        if "number" in types:
            v = coerce(raw, "number")
        elif isinstance(raw, str):
            v = coerce(raw, types[0])
        if v is None or not isinstance(name, str):
            problems.append(f"parameter {name}: not usable")
            continue
        if not all(_valid(name, v, t) for t in types if not (t == "urlpart" and "url" in types)):
            problems.append(f"parameter {name}: not a valid {'/'.join(types)}")
            continue
        text = v if isinstance(v, str) else _num_str(v)
        if isinstance(v, str) and v.lstrip().startswith("-"):
            problems.append(f"parameter {name}: looks like a command option")
            continue
        if _is_secret(text):
            problems.append(f"parameter {name}: looks like a secret")
            continue
        ig = _mod("injection_guard")
        if ig is not None and isinstance(v, str):
            try:
                fl = ig.scan(v)
                if fl and getattr(fl, "score", 0) >= getattr(ig, "QUARANTINE_AT", 0.6):
                    problems.append(f"parameter {name}: looks like an injection")
                    continue
            except Exception:  # noqa: BLE001
                problems.append(f"parameter {name}: could not be checked")
                continue
        final[name] = v
    if problems:
        raise BindError("; ".join(problems))
    san = _mod("sanitize")
    if san is not None:
        errs = san.check_params(steps, final)
        if errs:
            raise BindError("; ".join(errs))
    out = copy.deepcopy(steps)
    leaves: list = []
    for i, s in enumerate(out):
        _walk_step(s, i, leaves, (i,))
    for lf in leaves:
        s = lf.value
        if not isinstance(s, str) or not _SLOT.search(s):
            continue
        for m in _SLOT.finditer(s):
            if _slot_type(lf.do, lf.key, m.start() == 0 and m.end() == len(s), m.start() == 0, s) is None:
                raise BindError(f"slot {{{m.group(1)}}} is not allowed in {lf.do}.{lf.key}")
        whole = _SLOT.fullmatch(s)
        if whole:
            _set(out, lf.path, final[whole.group(1)])
            continue
        url_pos = _is_url_pos(lf.do, lf.key, s)

        def fill(m, url_pos=url_pos, s=s):
            v = final[m.group(1)]
            t = v if isinstance(v, str) else _num_str(v)
            return quote(t, safe="") if url_pos and m.start() > 0 else t
        _set(out, lf.path, _SLOT.sub(fill, s))
    if san is not None:
        bad = [e for e in san.validate_steps(out) if "slot" in e or "url" in e or "path" in e]
        if bad:
            raise BindError("; ".join(bad))
    if _all_slots(out):
        raise BindError("a slot was left unfilled")
    return out


# ---------------------------------------------------------------- trigger-template matches
def extract_from_template_match(slots: dict, params: Any) -> dict:
    """Values for a skill's params from a template match ({'query': 'lofi beats'} out of 'play {query}').
    Only declared params are read; each is coerced to its type and kept only if sanitize accepts it, so a missing
    key means 'unfilled or unusable' and bind() will refuse rather than guess."""
    values, _ = extract_checked(slots, params)
    return values


def extract_checked(slots: dict, params: Any) -> tuple:
    """(values, errors) version of extract_from_template_match."""
    spec = _normalise_params(params)
    values: dict = {}
    errors: list = []
    for name, p in spec.items():
        if not isinstance(slots, dict) or name not in slots:
            continue
        typ = p.get("type") or "text"
        v = coerce(slots[name], typ)
        if v is None or not _valid(name, v, typ):
            errors.append(f"{name}: not a valid {typ}")
            continue
        if _is_secret(v if isinstance(v, str) else _num_str(v)):
            errors.append(f"{name}: looks like a secret")
            continue
        values[name] = v
    return values, errors


class _Service:
    infer = staticmethod(infer)
    infer_full = staticmethod(infer_full)
    bind = staticmethod(bind)
    coerce = staticmethod(coerce)
    extract_from_template_match = staticmethod(extract_from_template_match)
    extract_checked = staticmethod(extract_checked)
    BindError = BindError


def register(L) -> None:
    L.register_service("param_infer", _Service())
