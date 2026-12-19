"""[A03] Layer and property resolver for After Effects skills.

    layers(ctx, "the logo")      -> [layer dict, ...]     from ctx.snapshot(), no extra bridge call (one only to find a renamed alias)
    prop("position")             -> {"path": ["ADBE Transform Group", "ADBE Position"], "dims": 2, "unit": "px", ...}
    value("100 pixels right", p, comp) -> {"mode": "add", "value": [100, 0]}
    describe(layer)              -> "Logo (layer 3, shape)"

Index rules (the classic trap): comp.layer(i) and the snapshot's "index" are 1-BASED, `comp.selectedLayers` is a
0-based JS array. Everything in this module uses the snapshot's 1-based "index"; the host guards the other side.
Aliases live in ~/.nimbus/ae-aliases.json per project and are mirrored into the layer comment (aeAliasMark) so they
survive a rename.
"""
from __future__ import annotations

import contextlib
import difflib
import importlib
import json
import os
import re
import tempfile

try:  # the shared registry (A02). Until it lands, the commands simply are not registered.
    from ae.core import SkillError, command, tool
except ImportError:  # pragma: no cover - exercised only while ae/core.py is missing
    class SkillError(Exception):
        """A user-facing reason a skill could not do what was asked."""

    def command(name, *patterns, examples=None, priority=0):
        def wrap(fn):
            return fn
        return wrap

    def tool(name, description, params=None, keywords=None):
        def wrap(fn):
            return fn
        return wrap

FUZZY_THRESHOLD = 0.6
TIE_MARGIN = 0.04
SHOW = 8   # names listed in a "which layer?" question

# ================================================================ text helpers

_ONES = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
         "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
        "ninth": 9, "tenth": 10}
_NUMWORD = "|".join(sorted(list(_ONES) + list(_TENS) + ["hundred"], key=len, reverse=True))
_NUMSEQ = re.compile(r"\b(?:%s)(?:[- ](?:%s))*\b" % (_NUMWORD, _NUMWORD))
_NUM = r"-?\d+(?:\.\d+)?"


def _words_to_int(seq: str) -> int:
    total = cur = 0
    for w in re.split(r"[- ]", seq):
        if w in _ONES:
            cur += _ONES[w]
        elif w in _TENS:
            cur += _TENS[w]
        elif w == "hundred":
            cur = max(cur, 1) * 100
    return total + cur


def norm(s) -> str:
    t = re.sub(r"\s+", " ", str(s or "").replace("’", "'").strip().lower())
    return t.rstrip(".!?,").strip()


def digitize(t: str) -> str:
    """'fifty percent' -> '50 percent', 'minus 20' -> '-20'."""
    t = _NUMSEQ.sub(lambda m: str(_words_to_int(m.group(0))), t)
    return re.sub(r"\b(?:minus|negative)\s+(?=\d)", "-", t)


def _strip_art(t: str) -> str:
    t = re.sub(r"^(?:the|my|our|a|an|that|this one called|layer (?:called|named|titled))\s+", "", t)
    t = re.sub(r"^(?:layer (?:called|named|titled))\s+", "", t)
    t = re.sub(r"\s+(?:layer|one)$", "", t)
    return t.strip()


def _tokens(name: str) -> list[str]:
    name = re.sub(r"([a-z])([A-Z])", r"\1 \2", str(name))
    return re.findall(r"[a-z0-9]+", name.lower())


# ================================================================ layer model helpers

_TYPE_ORDER = [("text", "text"), ("shape", "shape"), ("camera", "camera"), ("light", "light"), ("null", "null"),
               ("adjust", "adjustment"), ("solid", "solid"), ("precomp", "precomp"), ("comp", "precomp"),
               ("audio", "audio")]


def ltype(layer: dict) -> str:
    """Canonical type word of a snapshot layer: text shape null solid camera light adjustment precomp footage audio."""
    if layer.get("adjustment") or layer.get("adjustmentLayer"):
        return "adjustment"
    t = str(layer.get("type", "")).lower()
    for key, word in _TYPE_ORDER:
        if key in t:
            return word
    return "footage"


_KIND_WORDS = {"text": "text", "texts": "text", "shape": "shape", "shapes": "shape", "null": "null", "nulls": "null",
               "solid": "solid", "solids": "solid", "camera": "camera", "cameras": "camera", "light": "light",
               "lights": "light", "adjustment": "adjustment", "adjustments": "adjustment", "precomp": "precomp",
               "precomps": "precomp", "comp": "precomp", "comps": "precomp", "footage": "footage",
               "video": "footage", "videos": "footage", "image": "footage", "images": "footage", "audio": "audio"}

LABELS = {"none": 0, "red": 1, "yellow": 2, "aqua": 3, "pink": 4, "lavender": 5, "peach": 6, "seafoam": 7, "blue": 8,
          "green": 9, "purple": 10, "orange": 11, "brown": 12, "fuchsia": 13, "cyan": 14, "sandstone": 15,
          "darkgreen": 16}


def _label_of(layer: dict):
    v = layer.get("label")
    if isinstance(v, str):
        k = re.sub(r"[^a-z]", "", v.lower())
        return LABELS.get(k, v)
    return v


def _comp_layers(snap: dict) -> tuple[dict, list[dict]]:
    comp = (snap or {}).get("comp")
    if not comp:
        raise SkillError("open a composition first")
    rows = []
    for pos, l in enumerate((snap or {}).get("layers") or []):
        l = dict(l)
        i = l.get("index")
        l["index"] = i if isinstance(i, int) and i >= 1 else pos + 1   # 1-based, always
        rows.append(l)
    if not rows:
        raise SkillError("the comp has no layers")
    return comp, rows


def describe(layer: dict) -> str:
    return f"{layer.get('name', '?')} (layer {layer.get('index', '?')}, {ltype(layer)})"


def _names(rows: list[dict], n: int = SHOW) -> str:
    out = [str(r.get("name")) for r in rows[:n]]
    return ", ".join(out) + (f" and {len(rows) - n} more" if len(rows) > n else "")


def _which(rows, what="layer") -> SkillError:
    return SkillError(f"which {what}? you have {_names(rows)}")


# ================================================================ aliases (~/.nimbus/ae-aliases.json)

def alias_path() -> str:
    return os.path.join(os.path.expanduser("~"), ".nimbus", "ae-aliases.json")


def _load() -> dict:
    try:
        with open(alias_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("projects"), dict) else {"version": 1, "projects": {}}
    except (OSError, ValueError):
        return {"version": 1, "projects": {}}


def _save(d: dict) -> None:
    p = alias_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1, sort_keys=True)
        os.replace(tmp, p)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def project_key(snap: dict) -> str:
    p = (snap or {}).get("project")
    if isinstance(p, dict):
        p = p.get("path") or p.get("name")
    return str(p or "(unsaved)").replace("\\", "/")


def alias_key(a: str) -> str:
    return _strip_art(norm(a))


def aliases(snap: dict) -> dict:
    """{alias: {"layer": name, "comp": comp name}} for the open project."""
    return dict(_load()["projects"].get(project_key(snap), {}))


def set_alias(snap: dict, alias: str, layer: dict) -> str:
    k = alias_key(alias)
    if not k:
        raise SkillError("call it what?")
    d = _load()
    d["projects"].setdefault(project_key(snap), {})[k] = {"layer": layer.get("name"),
                                                           "comp": ((snap or {}).get("comp") or {}).get("name")}
    _save(d)
    return k


def forget_alias(snap: dict, alias: str) -> bool:
    k = alias_key(alias)
    d = _load()
    proj = d["projects"].get(project_key(snap), {})
    if k not in proj:
        return False
    del proj[k]
    _save(d)
    return True


def _alias_target(ctx, snap, rows, key: str):
    """Layer rows an alias points at, or None when the alias is unknown. Follows a renamed layer through the comment."""
    ent = aliases(snap).get(key)
    if not ent:
        return None
    hit = [r for r in rows if r.get("name") == ent.get("layer")]
    if len(hit) > 1:  # two layers share the name: the comment mark says which one carries the alias
        with contextlib.suppress(Exception):
            found = ctx.ae("aeAliasFind", {"alias": key})
            if isinstance(found, dict) and isinstance(found.get("index"), int):
                hit = [r for r in hit if r["index"] == found["index"]] or hit
    if not hit:  # renamed in AE: the alias was mirrored into the layer comment (aeAliasMark); one bridge call to find it
        try:
            found = ctx.ae("aeAliasFind", {"alias": key})
        except Exception:  # noqa: BLE001  bridge down or older host: treat as not found
            found = None
        if isinstance(found, dict) and isinstance(found.get("index"), int):
            hit = [r for r in rows if r["index"] == found["index"]]
            if hit:
                d = _load()
                d["projects"].setdefault(project_key(snap), {})[key] = {"layer": hit[0]["name"],
                                                                         "comp": ent.get("comp")}
                _save(d)
    if not hit:
        raise SkillError(f"'{key}' used to be {ent.get('layer')} but I can't find that layer now. which layer is it? "
                         f"you have {_names(rows)}")
    return hit


# ================================================================ layers()

_SEL = {"this", "these", "it", "selected", "this layer", "these layers", "selected layers", "the selected layers",
        "the selected layer", "selection", "this one", "that", "that one", "them", "those", "the selection",
        "current layer", "the current layer", "selected layer", "this selected layer"}
_ALL = {"all layers", "all", "everything", "every layer", "all the layers", "all of them", "everything here"}


def _pick(rows: list[dict], cands: list[dict], what: str, q: str) -> list[dict]:
    """cands is a tie: one selected wins, otherwise ask."""
    sel = [r for r in cands if r.get("selected")]
    if len(sel) == 1:
        return sel
    desc = " or ".join(describe(r) for r in cands[:SHOW])
    raise SkillError(f"which layer: {desc}?")


def _score(q_tokens: list[str], name: str) -> float:
    n_tokens = _tokens(name)
    qn, nn = " ".join(q_tokens), " ".join(n_tokens)
    if not qn or not nn:
        return 0.0
    if qn == nn:
        return 1.0
    ratio = difflib.SequenceMatcher(None, qn, nn).ratio()
    hits = []
    for qt in q_tokens:
        best = 0.0
        for nt in n_tokens:
            if qt == nt:
                best = 1.0
                break
            if len(qt) >= 3 and (nt.startswith(qt) or qt.startswith(nt) and len(nt) >= 3):
                best = max(best, 0.85)
            else:
                r = difflib.SequenceMatcher(None, qt, nt).ratio()
                if r >= 0.8:
                    best = max(best, r)
        hits.append(best)
    tok = sum(hits) / len(hits)
    return round(0.4 * ratio + 0.6 * tok, 4)


def fuzzy(rows: list[dict], q: str) -> list[dict]:
    """Best matching layers for a name: [one] when clear, SkillError when a tie or no match."""
    qt = _tokens(q)
    scored = sorted(((_score(qt, r.get("name", "")), r) for r in rows), key=lambda x: (-x[0], x[1]["index"]))
    if not scored or scored[0][0] < FUZZY_THRESHOLD:
        raise SkillError(f"which layer is '{q}'? you have {_names(rows)}")
    top = [r for s, r in scored if scored[0][0] - s <= TIE_MARGIN]
    if len(top) > 1:
        return _pick(rows, top, "layer", q)
    return top


def layers(ctx, phrase=None) -> list[dict]:
    """Resolve what the user means to snapshot layer dicts (1-based "index"). Raises SkillError, phrased as a question
    when it has to ask."""
    snap = ctx.snapshot()
    comp, rows = _comp_layers(snap)
    q = norm(phrase)
    selected = [r for r in rows if r.get("selected")]

    if not q or q in _SEL:
        if not selected:
            raise _which(rows)
        return selected

    q = digitize(q)
    if q in _ALL:
        return rows

    # everything except <x> / all but <x>
    m = re.fullmatch(r"(?:everything|all(?: the)?(?: other)? layers|all|every layer|the rest|everything else)"
                     r"\s*(?:except(?: for)?|but|besides|other than|apart from)\s+(?P<x>.+)", q)
    if m:
        out = {r["index"] for r in layers_in(ctx, snap, rows, m.group("x"))}
        rest = [r for r in rows if r["index"] not in out]
        if not rest:
            raise SkillError("that leaves no layers")
        return rest

    # all text layers / every shape layer / all nulls / all red layers / red layers
    m = re.fullmatch(r"(?:(?:all|every|each)(?: of)?(?: the| my)?\s+)?(?P<kind>[a-z]+?)(?: layers?)?", q) \
        if re.match(r"(?:all|every|each)\b", q) or re.search(r"\blayers$", q) else None
    if m and m.group("kind") not in ("the", "my"):
        kind = m.group("kind")
        if kind in _KIND_WORDS:
            want = _KIND_WORDS[kind]
            hit = [r for r in rows if ltype(r) == want]
            if not hit:
                raise SkillError(f"there are no {want} layers in this comp. you have {_names(rows)}")
            return hit
        if kind in LABELS:
            hit = [r for r in rows if _label_of(r) == LABELS[kind]]
            if not hit:
                raise SkillError(f"no {kind} layers. which layer? you have {_names(rows)}")
            return hit

    return layers_in(ctx, snap, rows, q)


def layers_in(ctx, snap, rows, q: str) -> list[dict]:
    """Resolve one layer phrase (no 'all'/'selected' handling) against rows."""
    q = digitize(norm(q))
    selected = [r for r in rows if r.get("selected")]
    n = len(rows)

    if q in _SEL:
        if not selected:
            raise _which(rows)
        return selected

    # layer 3 / 3rd layer / layer number 3 / third layer
    m = re.fullmatch(r"(?:the )?layer (?:number |no\.? |#)?(?P<i>-?\d+)|(?:the )?(?P<o>\d+)(?:st|nd|rd|th) layer|"
                     r"(?:the )?(?P<w>first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth) layer|"
                     r"(?:the )?number (?P<n>\d+)|#(?P<h>\d+)", q)
    if m:
        w = m.group("w")
        i = int(m.group("i") or m.group("o") or m.group("n") or m.group("h") or _ORD[w])
        if i < 1:
            raise SkillError("layers count from 1, top layer is layer 1")
        if i > n:
            raise SkillError(f"there is no layer {i}, this comp has {n} layer{'s' if n != 1 else ''}")
        return [rows[i - 1]]

    if re.fullmatch(r"(?:the )?(?:top|first|topmost|top most|front) layer", q):
        return [rows[0]]
    if re.fullmatch(r"(?:the )?(?:bottom|last|bottommost|bottom most|back) layer", q):
        return [rows[-1]]

    m = re.fullmatch(r"(?:the )?(?:layer )?(?P<d>above|below|over|under|on top|beneath|underneath)"
                     r"(?: (?:it|this|that|this layer|the selected layer|the selection))?|"
                     r"(?:the )?layer (?P<d2>above|below|over|under) (?:it|this|that)", q)
    if m:
        d = m.group("d") or m.group("d2")
        if not selected:
            raise _which(rows, "layer (select one first)")
        up = d in ("above", "over", "on top")
        # AE stacks layer 1 on top: "above" is a smaller index than the topmost selected, "below" a larger one
        i = (min(r["index"] for r in selected) - 1) if up else (max(r["index"] for r in selected) + 1)
        if i < 1:
            raise SkillError("that is already the top layer, nothing above it")
        if i > n:
            raise SkillError("that is already the bottom layer, nothing below it")
        return [rows[i - 1]]

    key = alias_key(q)
    tgt = _alias_target(ctx, snap, rows, key)
    if tgt:
        return tgt

    cleaned = _strip_art(q)
    for cand in dict.fromkeys([q, cleaned]):
        exact = [r for r in rows if norm(r.get("name")) == cand]
        if exact:
            return exact if len(exact) == 1 else _pick(rows, exact, "layer", cand)

    parts = [p.strip() for p in re.split(r"\s*(?:,|\band\b|\+|&)\s*", cleaned) if p.strip()]
    if len(parts) > 1:
        seen, out = set(), []
        for p in parts:
            for r in layers_in(ctx, snap, rows, p):
                if r["index"] not in seen:
                    seen.add(r["index"])
                    out.append(r)
        return sorted(out, key=lambda r: r["index"])

    return fuzzy(rows, cleaned or q)


# ================================================================ property table

TG = "ADBE Transform Group"
_P = {}


def _def(key, path, dims, unit, names, **extra):
    _P[key] = dict(key=key, path=path, dims=dims, unit=unit, names=names, **extra)


_def("position", [TG, "ADBE Position"], 2, "px", ["position", "pos", "location", "placement"], dims3d=3, spatial=True)
_def("position x", [TG, "ADBE Position_0"], 1, "px", ["x position", "position x", "x pos", "x"], needs_separated=True)
_def("position y", [TG, "ADBE Position_1"], 1, "px", ["y position", "position y", "y pos", "y"], needs_separated=True)
_def("position z", [TG, "ADBE Position_2"], 1, "px", ["z position", "position z", "z pos", "z", "depth"],
     needs_separated=True, needs_3d=True)
_def("scale", [TG, "ADBE Scale"], 2, "percent", ["scale", "size", "zoom"], dims3d=3)
_def("rotation", [TG, "ADBE Rotate Z"], 1, "degrees", ["rotation", "rotate", "angle", "z rotation", "rotation z",
                                                         "spin", "tilt"])
_def("x rotation", [TG, "ADBE Rotate X"], 1, "degrees", ["x rotation", "rotation x"], needs_3d=True)
_def("y rotation", [TG, "ADBE Rotate Y"], 1, "degrees", ["y rotation", "rotation y"], needs_3d=True)
_def("orientation", [TG, "ADBE Orientation"], 3, "degrees", ["orientation"], needs_3d=True)
_def("opacity", [TG, "ADBE Opacity"], 1, "percent", ["opacity", "transparency", "alpha", "visibility"])
_def("anchor point", [TG, "ADBE Anchor Point"], 2, "px", ["anchor point", "anchor", "pivot", "pivot point",
                                                           "origin", "anchorpoint"], dims3d=3, spatial=True)
_def("audio levels", ["ADBE Audio Group", "ADBE Audio Levels"], 2, "dB", ["audio levels", "audio level", "volume",
                                                                           "levels", "level", "audio", "sound"])
_def("time remap", ["ADBE Time Remapping"], 1, "seconds", ["time remap", "time remapping", "remap", "timeremap"])
_def("text source", ["ADBE Text Properties", "ADBE Text Document"], 1, "text",
     ["text source", "source text", "text", "text document", "the text", "words", "copy", "caption"])
_MASK = {"path": ("ADBE Mask Shape", 1, "shape", ["path", "shape"]),
         "feather": ("ADBE Mask Feather", 2, "px", ["feather", "feathering", "softness"]),
         "opacity": ("ADBE Mask Opacity", 1, "percent", ["opacity"]),
         "expansion": ("ADBE Mask Offset", 1, "px", ["expansion", "expand", "grow", "offset"])}

_ALL_NAMES = sorted(((n, k) for k, v in _P.items() for n in v["names"]), key=lambda x: -len(x[0]))


def prop(phrase: str, *, three_d: bool = False, separated: bool = False) -> dict:
    """'the position' -> {"path": [matchNames...], "dims": n, "unit": ..., "name": ..., "key": ...}.
    Path steps are matchNames; an int step is a 1-based index into an indexed group (mask 2 -> 2). three_d: the layer
    is 3D (position/scale/anchor get 3 dims). separated: position has separate dimensions, so plain 'position' also
    returns "separated_paths" [X, Y(, Z)]. Effect parameters ('the glow intensity') go to ae.effects when it is there."""
    t = digitize(norm(phrase))
    t = re.sub(r"\b(?:the|of|its|their|my)\b", " ", t.replace("'s", ""))
    t = re.sub(r"\s+", " ", re.sub(r"\blayer\b", " ", t)).strip()
    if not t:
        raise SkillError("which property? position, scale, rotation, opacity, anchor point...")

    m = re.fullmatch(r"mask(?: (?P<n>\d+))? (?P<p>[a-z ]+?)(?: of mask (?P<n2>\d+))?", t) or \
        re.fullmatch(r"(?P<p>path|feather|expansion|opacity) (?:of )?mask(?: (?P<n>\d+))?", t)
    if m:
        pn = m.group("p").strip()
        for k, (mn, dims, unit, names) in _MASK.items():
            if pn in names or pn == k:
                n = int(m.groupdict().get("n") or m.groupdict().get("n2") or 1)
                if n < 1:
                    raise SkillError("masks count from 1")
                return {"key": f"mask {k}", "name": f"mask {n} {k}", "path": ["ADBE Mask Parade", n, mn], "dims": dims,
                        "unit": unit, "mask": n}
        raise SkillError(f"which mask property is '{pn}'? path, feather, opacity or expansion")

    for name, k in _ALL_NAMES:
        if t == name:
            return _build(_P[k], three_d, separated)

    eff = _effect(phrase)
    if eff:
        return eff
    raise SkillError(f"don't know a property called '{t}'. try position, scale, rotation, opacity, anchor point, "
                     f"audio levels, time remap, mask path, or an effect parameter")


def _build(spec: dict, three_d: bool, separated: bool) -> dict:
    r = {"key": spec["key"], "name": spec["key"], "path": list(spec["path"]), "dims": spec["dims"], "unit": spec["unit"]}
    if three_d and spec.get("dims3d"):
        r["dims"] = spec["dims3d"]
    for f in ("spatial", "needs_separated", "needs_3d"):
        if spec.get(f):
            r[f] = True
    if separated and spec["key"] == "position":
        r["separated_paths"] = [list(_P[k]["path"]) for k in ("position x", "position y") + (("position z",) if three_d else ())]
    return r


def _effect(phrase: str):
    """Defer 'the <effect> <param>' to ae.effects (A-effects task) when it is importable: param(phrase) -> prop dict."""
    try:
        mod = importlib.import_module("ae.effects")
    except ImportError:
        return None
    fn = getattr(mod, "param", None) or getattr(mod, "resolve_param", None)
    if not callable(fn):
        return None
    try:
        r = fn(phrase)
    except SkillError:
        return None
    if isinstance(r, dict) and r.get("path"):
        r.setdefault("dims", 1)
        r.setdefault("unit", "")
        return r
    return None


# ================================================================ value parsing

_HOR = {"left": 0.0, "centre": 0.5, "center": 0.5, "middle": 0.5, "right": 1.0}
_VER = {"top": 0.0, "upper": 0.0, "bottom": 1.0, "lower": 1.0}
_DIRS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1), "higher": (0, -1), "lower": (0, 1),
         "north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}   # AE y grows downwards
_MUL = {"double": 2.0, "twice": 2.0, "triple": 3.0, "half": 0.5, "halve": 0.5, "quarter": 0.25, "third": 1 / 3}
_UP = r"(?:bigger|larger|more|increase|raise|grow|up|higher|add|plus|extra|brighter|louder)"
_DOWN = r"(?:smaller|less|decrease|reduce|lower|shrink|down|drop|minus|cut|quieter|dimmer|fewer)"


def _comp_wh(comp) -> tuple[float, float, float]:
    c = comp or {}
    return float(c.get("width") or 1920), float(c.get("height") or 1080), float(c.get("fps") or 30)


def _vec(v: float, dims: int):
    return v if dims <= 1 else [v] * dims


def value(phrase: str, p: dict, comp: dict | None = None) -> dict:
    """Parse a spoken value for property p (from prop()) into {"mode": "set"|"add"|"mul", "value": number|list}.
    '50 percent' -> set 50 (scale: [50, 50]); 'double' -> mul 2; '100 pixels right' -> add [100, 0] (y grows down);
    'top left' -> set [0, 0]; 'centre' -> set [w/2, h/2] (anchor: {"fraction": [.5, .5], "of": "layer"}); '10 percent
    bigger' -> mul 1.1; 'half' on opacity -> set 50; 'a quarter turn' -> set 90; 'mute' -> set -192 dB."""
    raw = str(phrase or "").strip()
    t = digitize(norm(raw))
    t = re.sub(r"\b(?:to|the|set|make it|make|at)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    dims, unit, key = int(p.get("dims", 1)), p.get("unit", ""), p.get("key", "")
    w, h, fps = _comp_wh(comp)
    if unit == "text":
        txt = raw.strip().strip("\"'“”")
        if not txt:
            raise SkillError("what should the text say?")
        return {"mode": "set", "value": txt}
    if not t:
        raise SkillError(f"what value for {p.get('name', key)}?")

    # multipliers: double, twice, half the size
    m = re.match(r"(double|twice|triple|half|halve|quarter)\b", t)
    if m and not re.search(r"\d", t) and unit != "degrees":
        f = _MUL[m.group(1)]
        if key == "opacity" and m.group(1) == "half":
            return {"mode": "set", "value": 50.0}
        return {"mode": "mul", "value": f}

    if unit == "px" and dims >= 2 or key in ("position", "anchor point"):
        out = _pixel_value(t, key, w, h)
        if out:
            v = out.get("value")
            if dims == 3 and isinstance(v, list) and len(v) == 2:   # 3D layer: setValue wants 3 numbers; z stays put / 0
                out["value"] = v + [0.0]
            return out

    if key == "opacity":
        if re.fullmatch(r"(?:full|fully|fully visible|opaque|solid|visible|on|show|appear)", t):
            return {"mode": "set", "value": 100.0}
        if re.fullmatch(r"(?:zero|nothing|invisible|transparent|hidden|off|hide|none|gone)", t):
            return {"mode": "set", "value": 0.0}
    if key == "audio levels" and re.fullmatch(r"(?:mute|muted|silent|silence|off)", t):
        return {"mode": "set", "value": [-192.0, -192.0]}   # VERIFY ON LAPTOP: Audio Levels floor is -192 dB
    if unit == "degrees":
        for rx, deg in ((r"(?:a |one )?quarter (?:turn|rotation)", 90.0), (r"(?:a |one )?half (?:turn|rotation)", 180.0),
                        (r"(?:a |one )?(?:full|whole) (?:turn|rotation|circle)|a turn", 360.0)):
            if re.fullmatch(rx, t):
                return {"mode": "set", "value": deg}

    nums = re.findall(_NUM, t)
    if not nums:
        raise SkillError(f"couldn't read a value from '{raw}' for {p.get('name', key)}")
    n = float(nums[0])
    if unit == "degrees" and re.search(r"\b(?:turns?|rotations?|revolutions?)\b", t):
        n *= 360.0
    elif unit == "seconds" and re.search(r"\bframes?\b|\bf\b", t):
        n /= fps
    elif unit == "seconds" and re.search(r"\b(?:ms|milliseconds?)\b", t):
        n /= 1000.0

    up, down = re.search(_UP, t), re.search(_DOWN, t)
    has_by = re.search(r"\bby\b", t) and not re.search(r"\d+\s*by\s*\d", t)
    if unit == "percent" and (up or down) and key == "scale":
        pct = n / 100.0
        return {"mode": "mul", "value": 1.0 + pct if up and not down else max(0.0, 1.0 - pct)}
    if up or down or has_by:
        sign = -1.0 if down and not up else 1.0
        return {"mode": "add", "value": _vec(n * sign, dims)}
    if dims == 2 and unit == "px":
        raise SkillError(f"give me x and y for {p.get('name', key)}, or a direction like '100 pixels right'")
    if len(nums) > 1 and dims >= 2:
        vals = [float(x) for x in nums[:dims]]
        if len(vals) == dims:
            return {"mode": "set", "value": vals}
    return {"mode": "set", "value": _vec(n, dims)}


def _pixel_value(t: str, key: str, w: float, h: float):
    # x 500 y 300 / 500, 300 / 500 by 300
    m = re.search(rf"x\s*(?P<a>{_NUM}).*?y\s*(?P<b>{_NUM})", t) or \
        re.fullmatch(rf"(?P<a>{_NUM})\s*(?:px|pixels?)?\s*(?:,|by|x|and)\s*(?P<b>{_NUM})\s*(?:px|pixels?)?", t)
    if m:
        return {"mode": "set", "value": [float(m.group("a")), float(m.group("b"))]}
    # 100 pixels right and 50 down / up by 20
    dx = dy = 0.0
    found = False
    for mm in re.finditer(rf"(?P<n>\d+(?:\.\d+)?)\s*(?:px|pixels?)?\s*(?:to the |towards? the )?(?P<d>left|right|up|down|higher|lower|north|south|east|west)\b", t):
        vx, vy = _DIRS[mm.group("d")]
        dx += vx * float(mm.group("n"))
        dy += vy * float(mm.group("n"))
        found = True
    if not found:
        for mm in re.finditer(rf"\b(?P<d>left|right|up|down)\b(?: by)?\s*(?P<n>\d+(?:\.\d+)?)", t):
            vx, vy = _DIRS[mm.group("d")]
            dx += vx * float(mm.group("n"))
            dy += vy * float(mm.group("n"))
            found = True
    if found:
        return {"mode": "add", "value": [dx, dy]}
    # centre / top left / bottom right / top
    words = re.findall(r"[a-z]+", t)
    fx = fy = None
    for wd in words:
        if wd in _HOR and fx is None:
            fx = _HOR[wd]
        elif wd in _VER and fy is None:
            fy = _VER[wd]
        elif wd in ("centre", "center", "middle"):
            fx = 0.5 if fx is None else fx
            fy = 0.5 if fy is None else fy
    if "centre" in words or "center" in words or "middle" in words:
        fx = 0.5 if fx is None else fx
        fy = 0.5 if fy is None else fy
    if fx is None and fy is None:
        return None
    fx = 0.5 if fx is None else fx
    fy = 0.5 if fy is None else fy
    if key == "anchor point":   # the anchor lives in layer space: the host turns the fraction into layer coordinates
        return {"mode": "set", "fraction": [fx, fy], "of": "layer"}
    return {"mode": "set", "value": [fx * w, fy * h]}


# ================================================================ commands

_ALIAS = r"(?P<alias>[a-z0-9][a-z0-9' _-]*?)"


def _one(ctx, phrase="this") -> dict:
    got = layers(ctx, phrase)
    if len(got) != 1:
        raise SkillError(f"that is {len(got)} layers, which one? {_names(got)}")
    return got[0]


def _mark(ctx, index, key, label, remove=False) -> bool:
    """Mirror (or drop) an alias in the layer comment as ONE undo entry. True when After Effects read it back."""
    try:
        with ctx.group(label):
            args = {"layerIndex": index, "alias": key}
            if remove:
                args["remove"] = True
            r = ctx.ae("aeAliasMark", args)
    except Exception:  # noqa: BLE001  the json still works, only the rename-proofing is missing
        return False
    return not (isinstance(r, dict) and r.get("verified") is False)


@command("ae_alias_set",
         rf"(?:call|name|label|nickname) (?:this|it|that|this layer|the selected layer) (?:the |my |as |as the )?{_ALIAS}",
         rf"this (?:layer )?is (?:the |my ){_ALIAS}",
         rf"remember (?:this|it|this layer) as (?:the |my )?{_ALIAS}",
         rf"(?:isko|ise|isse|is layer ko) {_ALIAS} (?:bolo|kaho|bulao|naam do)",
         examples=["call this the logo", "this is the product", "isko logo bolo"])
def alias_set(ctx, alias):
    snap = ctx.snapshot()
    layer = _one(ctx, "this")
    k = set_alias(snap, alias, layer)
    mirrored = _mark(ctx, layer["index"], k, "Name layer")
    return f"ok, {describe(layer)} is now 'the {k}'" + ("" if mirrored else " (saved here, could not mark the layer comment)")


@command("ae_alias_forget",
         rf"forget (?:the )?(?:name|alias|nickname) (?:the )?{_ALIAS}",
         rf"forget (?:the )?{_ALIAS} (?:name|alias|nickname)",
         rf"(?:remove|delete|clear) (?:the )?(?:name|alias|nickname) (?:the )?{_ALIAS}",
         examples=["forget the name logo"])
def alias_forget(ctx, alias):
    snap = ctx.snapshot()
    k = alias_key(alias)
    ent = aliases(snap).get(k)
    if not forget_alias(snap, alias):
        known = ", ".join(sorted(aliases(snap))) or "none yet"
        raise SkillError(f"no name '{k}' to forget. names I know: {known}")
    with contextlib.suppress(Exception):   # best effort: strip it from the layer comment too
        rows = (snap.get("layers") or [])
        hit = [r for r in rows if r.get("name") == (ent or {}).get("layer")]
        if len(hit) != 1:   # renamed or duplicated name: the comment mark knows the layer
            found = ctx.ae("aeAliasFind", {"alias": k})
            hit = [found] if isinstance(found, dict) and isinstance(found.get("index"), int) else hit[:1]
        if hit:
            _mark(ctx, hit[0].get("index"), k, "Forget layer name", remove=True)
    return f"ok, forgot the name '{k}'"


_NOT_LAYERS = (r"(?!(?:all |the |every |all the )?(?:keys?\b|keyframes?\b|masks?\b|propert|effects?\b|paths?\b|points?\b"
               r"|vert|clips?\b|markers?\b|everything in\b|text of\b))")


@command("ae_select_layers",
         rf"select (?P<what>{_NOT_LAYERS}(?:all .+|every .+|everything .+|layer .+|the layer .+|(?:the )?(?:top|bottom|first|last) layer|(?:the )?(?:first|second|third|fourth|fifth) layer|(?:the )?[a-z0-9' _-]+))",
         rf"(?P<what>[a-z0-9' _-]+?) ko select (?:karo|kar do|kar)",
         examples=["select the logo", "select all text layers", "select layer 3"], priority=-5)
def select_layers(ctx, what):
    got = layers(ctx, what)
    r = ctx.ae("aeResolveSelect", {"indices": [g["index"] for g in got]})
    ctx.stale()   # the snapshot's "selected" flags just changed
    if isinstance(r, dict) and r.get("verified") is False:
        raise SkillError("asked After Effects to select them but the selection did not change")
    return f"selected {describe(got[0])}" if len(got) == 1 else f"selected {len(got)} layers: {_names(got, 5)}"


@tool("ae_layers", "Turn a spoken name or phrase (the logo, layer 3, all text layers, everything except BG) into exact "
      "layer indexes. Use it to disambiguate a name before acting on it.",
      {"phrase": "string, e.g. 'the logo'; empty means the selected layers"}, ["resolve name", "layer alias", "fuzzy name"])
def layers_tool(ctx, phrase=None):
    return {"layers": [{"index": l["index"], "name": l["name"], "type": ltype(l), "selected": bool(l.get("selected")),
                        "text": describe(l)} for l in layers(ctx, phrase)]}


@tool("ae_alias", "Give a layer a spoken name (alias) for this project, forget one, or list them.",
      {"action": "set|forget|list", "alias": "string", "phrase": "layer phrase for set, default the selected layer"},
      ["alias", "nickname", "call this the"])
def alias_tool(ctx, action="list", alias="", phrase=None):
    snap = ctx.snapshot()
    if action == "list":
        return {"aliases": aliases(snap)}
    if not alias:
        raise SkillError("which name?")
    if action == "forget":
        return {"message": alias_forget(ctx, alias)}
    layer = _one(ctx, phrase or "this")
    k = set_alias(snap, alias, layer)
    mirrored = _mark(ctx, layer["index"], k, "Name layer")
    return {"message": f"{describe(layer)} is now 'the {k}'", "alias": k, "index": layer["index"], "mirrored": mirrored}
