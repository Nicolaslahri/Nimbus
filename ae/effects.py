"""Effects by match name: add, set, list, remove, toggle, reorder and copy After Effects effects.

  "add glow" / "blur 20" / "gaussian blur 15" / "add drop shadow" / "fill it red" / "tint it" / "add turbulent displace" /
  "add noise" / "add a vignette" / "make the glow stronger" / "set blur to 40" / "remove the blur" / "turn off the glow" /
  "remove all effects" / "copy effects to the other layers" / "what effects are on this" / "add effect <any name>" /
  "isme glow daal do"; tools ae_effect, ae_effect_list.

Effects and parameters travel as MATCH NAMES (display names are localised). ae/effects_table.json maps phrases to them;
every parameter matchName in it is verified:false until the laptop smoke run dumps the real ones. A parameter without a
known matchName is found on the host by display name, and what it found is cached per After Effects version in
~/.nimbus/ae-effects-cache.json. An effect the table does not know is looked up (fuzzy) in app.effects, also cached.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .core import SkillError, command, tool

try:                                            # A03 owns it; effects work without it for "this layer" phrases
    from . import resolve as _resolve
except Exception:                               # noqa: BLE001
    _resolve = None

# ================================================================ the table

_TABLE_PATH = Path(__file__).with_name("effects_table.json")
TABLE: dict = json.loads(_TABLE_PATH.read_text(encoding="utf-8"))
EFFECTS: dict = TABLE["effects"]


def key(s) -> str:
    """Loose comparison form: 'Brightness & Contrast', 'brightness and contrast' and 'colour'/'color' all agree."""
    t = str(s).lower().replace("&", " and ").replace("colour", "color")
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _build_index() -> dict[str, str]:
    idx: dict[str, str] = {}
    for k, e in EFFECTS.items():
        for a in [*e["aliases"], e["label"], e["matchName"]]:
            idx.setdefault(key(a), k)
    return idx


EFFECT_INDEX = _build_index()


@dataclass
class EffectDef:
    key: str | None
    label: str
    match: str
    params: dict = field(default_factory=dict)
    default_param: str | None = None
    strength_param: str | None = None
    verified: bool = False


def _def_from_table(k: str) -> EffectDef:
    e = EFFECTS[k]
    return EffectDef(k, e["label"], e["matchName"], e["params"], e.get("default_param"), e.get("strength_param"),
                     bool(e.get("verified")))


def table_effect(name: str) -> EffectDef | None:
    k = EFFECT_INDEX.get(key(name))
    return _def_from_table(k) if k else None


# ================================================================ cache (per After Effects version)

_LOCK = threading.Lock()


def cache_path() -> Path:
    return Path(os.environ.get("NIMBUS_AE_FX_CACHE") or (Path.home() / ".nimbus" / "ae-effects-cache.json"))


def load_cache() -> dict:
    try:
        d = json.loads(cache_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(d: dict) -> None:
    p = cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass                                    # a cache that cannot be written only costs a lookup next time


def _ver(cache: dict, version) -> dict:
    v = str(version if version is not None else cache.get("last_version") or "unknown")
    cache["last_version"] = v
    return cache.setdefault("versions", {}).setdefault(v, {})


def cached_param(eff_match: str, alias: str) -> str | None:
    c = load_cache()
    v = (c.get("versions") or {}).get(str(c.get("last_version")), {})
    return (v.get("params") or {}).get(eff_match, {}).get(alias)


def remember_params(version, resolved: list[dict]) -> None:
    """resolved = the host's [{effect, alias, matchName, name}] (parameters it found by display name)."""
    rows = [r for r in resolved or [] if r.get("effect") and r.get("alias") and r.get("matchName")]
    if not rows:
        return
    with _LOCK:
        c = load_cache()
        v = _ver(c, version)
        for r in rows:
            v.setdefault("params", {}).setdefault(r["effect"], {})[r["alias"]] = r["matchName"]
        _save_cache(c)


def remember_effect(version, k: str, match: str) -> None:
    with _LOCK:
        c = load_cache()
        _ver(c, version).setdefault("effects", {})[k] = match
        _save_cache(c)


def learn_from_list(r: dict) -> dict:
    """An aeEffectList result: cache the real parameter matchNames of every table effect in it, and return how the table
    differs from them: {effectMatch: {alias: [table matchName, real matchName]}}."""
    diffs: dict = {}
    learned = []
    for row in r.get("layers") or []:
        for e in row.get("effects") or []:
            t = next((x for x in EFFECTS.values() if x["matchName"] == e.get("matchName")), None)
            if not t:
                continue
            for node in e.get("params") or []:
                if node.get("kind") == "group":
                    continue
                for alias, p in t["params"].items():
                    if key(p["name"]) == key(node.get("name", "")):
                        if node.get("matchName") and p.get("matchName") != node["matchName"]:
                            diffs.setdefault(e["matchName"], {})[alias] = [p.get("matchName"), node["matchName"]]
                        learned.append({"effect": e["matchName"], "alias": alias, "matchName": node["matchName"]})
    remember_params(r.get("version"), learned)
    return diffs


# ================================================================ app.effects fuzzy search

def search_catalog(catalog: list[dict], query: str, limit: int = 5) -> list[dict]:
    """catalog = app.effects as [{displayName, matchName, category}]. Best matches first; weak ones are left out."""
    q = key(query)
    if not q:
        return []
    qt = q.split()
    scored = []
    for e in catalog or []:
        n = key(e.get("displayName", ""))
        m = key(e.get("matchName", ""))
        if not n:
            continue
        if q in (n, m):
            s = 100.0
        elif n.startswith(q):
            s = 85.0 - 0.1 * len(n)
        elif all(t in n.split() or any(w.startswith(t) for w in n.split()) for t in qt):
            s = 75.0 - 0.1 * len(n)
        elif q in n or q in m:
            s = 62.0 - 0.1 * len(n)
        else:
            s = 55.0 * difflib.SequenceMatcher(None, q, n).ratio()
        scored.append((s, e))
    scored.sort(key=lambda x: -x[0])
    return [e for s, e in scored[:limit] if s >= 40.0]


def catalog_for(ctx) -> tuple[list[dict], object]:
    """The installed effects, from the cache when this After Effects version is known, else asked once and cached."""
    c = load_cache()
    v = (c.get("versions") or {}).get(str(c.get("last_version")), {})
    if v.get("catalog"):
        return v["catalog"], c.get("last_version")
    r = ctx.ae("aeEffectCatalog", {}, timeout=30)
    with _LOCK:
        c = load_cache()
        _ver(c, r.get("version"))["catalog"] = r.get("effects") or []
        _save_cache(c)
    return r.get("effects") or [], r.get("version")


_MATCH_LIKE = re.compile(r"^(?:ADBE |CC |CS |APC |Keylight|PSOFT|Pr |VIDEOCOPILOT )[\w &\-\.\(\)/]+$")


def resolve_effect(name: str, ctx=None) -> EffectDef:
    """'glow' / 'Gaussian Blur' / 'ADBE Glo2' / 'cc light rays' -> EffectDef. Table first, then the learned names, then
    app.effects (fuzzy, one host call the first time). Raises SkillError when nothing fits."""
    if not name or not str(name).strip():
        raise SkillError("which effect?")
    d = table_effect(name)
    if d:
        return d
    k = key(name)
    c = load_cache()
    learned = ((c.get("versions") or {}).get(str(c.get("last_version")), {}).get("effects") or {}).get(k)
    if learned:
        return EffectDef(None, str(name), learned)
    if ctx is not None:
        catalog, version = catalog_for(ctx)
        hits = search_catalog(catalog, name, 1)
        if hits:
            remember_effect(version, k, hits[0]["matchName"])
            return EffectDef(None, hits[0]["displayName"], hits[0]["matchName"])
        raise SkillError(f"no effect called '{name}' is installed ({len(catalog)} effects searched)")
    if _MATCH_LIKE.match(str(name)):
        return EffectDef(None, str(name), str(name))
    raise SkillError(f"I do not know an effect called '{name}'")


# ================================================================ values

_COLORS = {
    "red": (1, 0, 0), "green": (0, 0.6, 0.1), "lime": (0, 1, 0), "blue": (0, 0.2, 1), "yellow": (1, 0.9, 0),
    "orange": (1, 0.5, 0), "purple": (0.5, 0, 0.8), "violet": (0.55, 0.2, 0.9), "pink": (1, 0.4, 0.7),
    "white": (1, 1, 1), "black": (0, 0, 0), "grey": (0.5, 0.5, 0.5), "gray": (0.5, 0.5, 0.5), "cyan": (0, 1, 1),
    "magenta": (1, 0, 1), "brown": (0.4, 0.2, 0.05), "gold": (1, 0.75, 0), "teal": (0, 0.5, 0.5), "navy": (0, 0, 0.5),
    "maroon": (0.5, 0, 0), "silver": (0.75, 0.75, 0.75), "beige": (0.96, 0.9, 0.75), "turquoise": (0.25, 0.88, 0.82),
}
COLOR_WORDS = sorted(_COLORS, key=len, reverse=True)


def parse_color(v) -> list[float]:
    """'red', 'dark blue', '#ff8800', '#f80', '#ff880080', 'rgb(255,0,0)', '255,0,0', [1,0,0] -> [r, g, b, a] in 0..1.
    A list or triple whose numbers are all <= 1 is already 0..1; anything bigger is 0..255."""
    if isinstance(v, (list, tuple)):
        nums = [float(x) for x in v]
    elif isinstance(v, dict):
        return parse_color([v.get("r", 0), v.get("g", 0), v.get("b", 0), v.get("a", 1)])
    else:
        t = str(v).strip().lower().replace("colour", "color")
        m = re.fullmatch(r"(?:#|0x)([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})", t)
        if m:
            h = m.group(1)
            if len(h) == 3:
                h = "".join(ch * 2 for ch in h)
            nums = [int(h[i:i + 2], 16) / 255 for i in range(0, len(h), 2)]
            return [round(x, 4) for x in (nums + [1.0])[:4]]
        m = re.fullmatch(r"(?:rgba?)?\(?\s*(-?[\d.]+)\s*[, ]\s*(-?[\d.]+)\s*[, ]\s*(-?[\d.]+)(?:\s*[, ]\s*(-?[\d.]+))?\s*\)?", t)
        if m:
            nums = [float(x) for x in m.groups() if x is not None]
        else:
            m = re.fullmatch(r"(?:(dark|deep|light|pale|bright)\s+)?([a-z]+)", t)
            if not m or m.group(2) not in _COLORS:
                raise SkillError(f"I do not know the colour '{v}'. Use a name like red, or a hex like #ff8800")
            r, g, b = _COLORS[m.group(2)]
            tone = m.group(1)
            if tone in ("dark", "deep"):
                r, g, b = r * 0.5, g * 0.5, b * 0.5
            elif tone in ("light", "pale"):
                r, g, b = (1 + r) / 2, (1 + g) / 2, (1 + b) / 2
            return [round(r, 4), round(g, 4), round(b, 4), 1.0]
    if len(nums) not in (3, 4):
        raise SkillError("a colour needs 3 or 4 numbers")
    if max(nums) > 1.0:
        nums = [x / 255 if i < 3 else (x / 255 if x > 1 else x) for i, x in enumerate(nums)]
    if len(nums) == 3:
        nums.append(1.0)
    return [round(min(1.0, max(0.0, x)), 4) for x in nums]


def _number(v) -> float:
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:px|pixels?|%|percent|deg|degrees?|°|s|secs?|seconds?|fps)?\s*", str(v), re.I)
    if not m:
        raise SkillError(f"'{v}' is not a number")
    return float(m.group(1))


def coerce(p: dict, v):
    """A user value -> what the host sets, by the parameter's type (slider/angle number, colour RGBA, point [x, y],
    checkbox bool, dropdown 1-based index or option name, layer index or name)."""
    t = p.get("type", "slider")
    if t in ("slider", "angle"):
        return _number(v)
    if t == "color":
        return parse_color(v)
    if t == "point":
        if isinstance(v, str):
            v = [x for x in re.split(r"[,\s]+", v.strip()) if x]
        if not isinstance(v, (list, tuple)) or len(v) not in (2, 3):
            raise SkillError("a point needs x and y")
        return [float(x) for x in v]
    if t == "checkbox":
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "on", "yes", "enable", "enabled")
        return bool(v)
    if t == "dropdown":
        opts = p.get("options") or []
        if isinstance(v, str) and not re.fullmatch(r"\d+", v.strip()):
            for i, o in enumerate(opts):
                if key(o) == key(v):
                    return i + 1
            raise SkillError(f"{p.get('name', 'that menu')} has no option '{v}'" + (f" (options: {', '.join(opts)})" if opts else ""))
        return int(float(v))
    if t == "layer":
        return int(v) if re.fullmatch(r"\d+", str(v).strip()) else str(v)
    return v


def find_param(eff: EffectDef, name: str, fuzzy: bool = True) -> tuple[str | None, dict | None]:
    """A parameter alias/name/matchName -> (table alias, table param). (None, None) when the table has no such parameter."""
    k = key(name)
    if not k:
        return None, None
    for alias, p in eff.params.items():
        if k in (key(alias), key(p["name"])) or k in {key(a) for a in p.get("aliases", [])} \
                or (p.get("matchName") and key(p["matchName"]) == k):
            return alias, p
    if not fuzzy:
        return None, None
    names = {key(a): a for a in eff.params} | {key(p["name"]): a for a, p in eff.params.items()}
    close = difflib.get_close_matches(k, list(names), 1, 0.82)
    if close:
        a = names[close[0]]
        return a, eff.params[a]
    return None, None


def build_params(eff: EffectDef, params: dict | None) -> list[dict]:
    """{'blurriness': 20, 'color': 'red', 'intensity': {'mul': 1.5}, 'radius': {'keys': [{'time':0,'value':0},...]}} ->
    the host's parameter specs [{alias, matchName, name, value | keys | op, ...}]. Unknown names are passed on as display
    names for the host to find (an effect the table does not know still works)."""
    out = []
    for name, val in (params or {}).items():
        alias, p = find_param(eff, name)
        if p is None and re.search(r"-\d{4}$", str(name)):
            p, alias = {"name": str(name), "type": "slider", "matchName": str(name)}, str(name)
        p = p or {"name": str(name), "type": "slider", "matchName": None, "guess": True}
        spec: dict = {"alias": alias or str(name), "name": p["name"],
                      "matchName": (cached_param(eff.match, alias) if alias else None) or p.get("matchName")}
        if isinstance(val, dict) and "keys" in val:
            spec["keys"] = [{"time": float(k["time"]), "value": coerce(p, k["value"])} for k in val["keys"]]
        elif isinstance(val, dict) and ("mul" in val or "add" in val):
            op = "mul" if "mul" in val else "add"
            spec["op"], spec["value"] = op, _number(val[op])
        elif isinstance(val, dict) and "expression" in val:
            spec["expression"] = str(val["expression"])
        else:
            spec["value"] = coerce(p, val)
        out.append(spec)
    return out


def param(phrase: str) -> dict | None:
    """For ae.resolve.prop: 'glow intensity' / 'the blur amount' / 'blurriness' -> {path:[...matchNames], dims, unit, name}
    when the table (or the cache) knows the parameter's matchName. Raises SkillError otherwise."""
    t = key(re.sub(r"^(?:the|its|their)\s+", "", str(phrase).strip().lower()))
    m = re.fullmatch(r"(?P<p>.+?) (?:of|on|for) (?:the )?(?P<e>.+)", t)
    cands = []
    if m:
        cands.append((m.group("e"), m.group("p")))
    words = t.split()
    for i in range(len(words), 0, -1):
        cands.append((" ".join(words[:i]), " ".join(words[i:])))
    for ename, pname in cands:
        eff = table_effect(ename)
        if not eff:
            continue
        alias, p = find_param(eff, pname) if pname else (eff.default_param, eff.params.get(eff.default_param or ""))
        if not p:
            continue
        mn = cached_param(eff.match, alias) or p.get("matchName")
        if not mn:
            continue
        dims = {"point": 2, "color": 4}.get(p["type"], 1)
        return {"path": ["ADBE Effect Parade", eff.match, mn], "dims": dims, "unit": p.get("unit", ""), "name": f"{eff.label} {p['name']}"}
    raise SkillError(f"no effect parameter '{phrase}'")


# ================================================================ talking to the host

_SELF = ("", "this", "it", "these", "them", "selected", "this layer", "that", "that layer", "the layer", "the selected layer",
         "selected layers", "these layers", "the selection", "the selected layers")


def _targets(ctx, phrase) -> object:
    """'selected' (the host reads the selection: no extra round trip) or a list of layer indexes."""
    if isinstance(phrase, bool):
        phrase = None
    if isinstance(phrase, int):
        return [phrase]
    if isinstance(phrase, (list, tuple)):
        out: list = []
        for x in phrase:
            t = _targets(ctx, x)
            out += t if isinstance(t, list) else []
        return out or "selected"
    p = key(phrase or "")
    if re.fullmatch(r"\d+", p):
        return [int(p)]
    if p in _SELF or p.startswith("this"):
        return "selected"
    if _resolve is not None:
        rows = _resolve.layers(ctx, phrase)
        return [int(r["index"]) for r in rows]
    snap = ctx.snapshot(light=True)
    rows = [r for r in snap.get("layers") or [] if key(r.get("name", "")) == p or p == f"layer {r.get('index')}"]
    if not rows:
        raise SkillError(f"which layer is '{phrase}'?")
    return [int(r["index"]) for r in rows]


def _n(v) -> str:
    if isinstance(v, bool):
        return "on" if v else "off"
    if isinstance(v, (int, float)):
        return f"{v:.3f}".rstrip("0").rstrip(".")
    if isinstance(v, list):
        return "(" + ", ".join(_n(x) for x in v) + ")"
    return str(v)


def _layer_words(rows: list[dict]) -> str:
    names = [r.get("layerName") or f"layer {r.get('layer')}" for r in rows]
    return names[0] if len(names) == 1 else f"{len(names)} layers"


def _first_error(rows: list[dict]) -> str:
    for r in rows:
        if r.get("error"):
            return r["error"]
        for e in r.get("effects") or []:
            if e.get("error"):
                return e["error"]
    return ""


def _param_note(rows: list[dict]) -> str:
    done, bad, unverified = [], [], False
    for r in rows:
        sets = list(r.get("set") or [])
        fails = list(r.get("failed") or [])
        for e in r.get("effects") or []:
            sets += e.get("set") or []
            fails += e.get("failed") or []
        for s in sets:
            if s.get("keys"):
                done.append(f"{s['name']} keyed")
            elif "value" in s:
                done.append(f"{s['name']} {_n(s['value'])}")
            unverified = unverified or s.get("verified") is False
        bad += [f"{f['param']} ({f['error']})" for f in fails]
    note = ""
    if done:
        note += ": " + ", ".join(dict.fromkeys(done))
    if bad:
        note += f". Could not set {', '.join(dict.fromkeys(bad))}"
    if unverified:
        note += ". After Effects did not report the value I asked for"
    return note


def apply_effect(ctx, effect: str, layers="selected", params: dict | None = None, reuse: bool = False,
                 name: str | None = None, label: str | None = None) -> dict:
    """Add (or with reuse=True, re-use) an effect on layers and set parameters: ONE host call, one undo entry."""
    eff = resolve_effect(effect, ctx)
    spec = {"layers": layers, "reuse": bool(reuse), "label": label or f"{eff.label}",
            "effect": {"matchName": eff.match, "label": eff.label, "params": build_params(eff, params)}}
    if name:
        spec["effect"]["name"] = name
    r = ctx.change("aeEffectApply", {"specJson": json.dumps(spec)})
    remember_params(r.get("version"), r.get("resolved"))
    rows = r.get("layers") or []
    if rows and all(x.get("error") for x in rows):
        raise SkillError(_first_error(rows))
    r["_eff"] = eff
    r["_summary"] = ""
    ok = [x for x in rows if not x.get("error")]
    verb = "Updated" if ok and all(x.get("reused") for x in ok) else "Added"
    where = _layer_words(ok)
    r["_summary"] = f"{verb} {eff.label} on {where}{_param_note(ok)}."
    bad = [x for x in rows if x.get("error")]
    if bad:
        r["_summary"] += f" Skipped {_layer_words(bad)}: {bad[0]['error']}."
    return r


def set_effect(ctx, effect: str, layers="selected", params: dict | None = None, all_: bool = False) -> dict:
    eff = effect if isinstance(effect, EffectDef) else (resolve_effect(effect, ctx) if effect not in (None, "") else None)
    sel = {"matchName": eff.match} if eff else None
    spec = {"layers": layers, "effect": sel, "all": all_, "params": build_params(eff, params) if eff else []}
    r = ctx.change("aeEffectSet", {"specJson": json.dumps(spec)})
    remember_params(r.get("version"), r.get("resolved"))
    rows = r.get("layers") or []
    if rows and all(x.get("error") for x in rows):
        raise SkillError(_first_error(rows))
    ok = [x for x in rows if not x.get("error")]
    r["_eff"] = eff
    r["_summary"] = f"Changed {eff.label if eff else 'the effect'} on {_layer_words(ok)}{_param_note(ok)}."
    return r


# ================================================================ instant commands

def _alt() -> str:
    words = sorted({key(a) for e in EFFECTS.values() for a in e["aliases"]}, key=lambda s: (-len(s), s))
    out = []
    for w in words:
        parts = []
        for tok in w.split():
            parts.append("colou?r" if tok == "color" else "(?:and|&)" if tok == "and" else re.escape(tok))
        out.append(r"[ \-/]".join(parts))
    return "(?:" + "|".join(out) + ")"


_EFF = _alt()
_TO_LAYER = r"(?:\s+(?:to|on|for|onto|in)\s+(?P<layer>{layer}))?"
_VAL = r"-?\d+(?:\.\d+)?"
_UNIT = r"(?:\s?(?:px|pixels?|%|percent|deg|degrees?|s|secs?|seconds?|fps))?"
_COLOR = r"(?:(?:dark |deep |light |pale |bright )?(?:" + "|".join(COLOR_WORDS) + r")|#[0-9a-f]{3,8})"
_UP_W = r"(?:stronger|bigger|larger|heavier|more intense|more|brighter|harder|higher)"
_DOWN_W = r"(?:weaker|smaller|softer|lighter|less intense|less|subtler|dimmer|lower|gentler)"


def _eff_name(e: str) -> str:
    return e


def _layer(slots: dict):
    return slots.get("layer")


@command("ae_fx_list", r"what effects (?:are |do i have )?(?:on|in|applied to) (?P<layer>{layer})", r"what effects (?:are on |does )?(?P<layer>this|it)(?: have)?",
         r"(?:list|show|read)(?: me)?(?: out)?(?: the| all the| all)? effects(?: (?:on|of|for|in) (?P<layer2>{layer}))?",
         r"which effects (?:are )?(?:on|in) (?P<layer3>{layer})", r"what effects(?: are there| have i got)?",
         examples=["what effects are on this", "list effects"], priority=5)
def cmd_list(ctx, layer=None, layer2=None, layer3=None):
    return list_effects(ctx, layer or layer2 or layer3)["summary"]


@command("ae_fx_remove_all", r"(?:remove|delete|clear|strip|kill|get rid of)(?: all)?(?: the| of the| my)?(?: all)? effects"
         + _TO_LAYER.replace("(?:to|on|for|onto|in)", "(?:from|on|of|in)"),
         r"(?:remove|delete|clear|strip) everything"+ _TO_LAYER.replace("(?:to|on|for|onto|in)", "(?:from|on|of|in)"),
         examples=["remove all effects"], priority=8)
def cmd_remove_all(ctx, layer=None):
    return remove_effect(ctx, None, layer)["summary"]


@command("ae_fx_copy", r"copy (?:all )?(?:the )?effects(?: from (?P<src>{layer}))? to (?:the )?(?P<dst>other layers|all (?:the )?other layers|the rest|all layers|{layer})",
         r"copy (?:the )?(?P<eff>" + _EFF + r")(?: effect)?(?: from (?P<src2>{layer}))? to (?:the )?(?P<dst2>other layers|all (?:the )?other layers|the rest|all layers|{layer})",
         examples=["copy effects to the other layers"], priority=8)
def cmd_copy(ctx, src=None, dst=None, eff=None, src2=None, dst2=None):
    return copy_effects(ctx, src or src2, dst or dst2, eff)["summary"]


@command("ae_fx_stronger", r"(?:make|set)(?: the| its| my)? (?P<eff>" + _EFF + r")(?: effect)?(?: (?:a bit |a little |much |way )?(?P<up>" + _UP_W + r")|(?: (?:a bit |a little |much |way )?(?P<down>" + _DOWN_W + r")))"
         + _TO_LAYER, r"(?P<upv>increase|boost|raise)(?: the| its)? (?P<eff2>" + _EFF + r")(?: effect)?" + _TO_LAYER,
         r"(?P<downv>decrease|reduce|lower)(?: the| its)? (?P<eff3>" + _EFF + r")(?: effect)?" + _TO_LAYER,
         r"(?P<up2>more|less) (?P<eff4>" + _EFF + r")" + _TO_LAYER,
         examples=["make the glow stronger", "make the blur smaller"], priority=8)
def cmd_stronger(ctx, eff=None, up=None, down=None, upv=None, eff2=None, downv=None, eff3=None, up2=None, eff4=None, layer=None):
    e = eff or eff2 or eff3 or eff4
    stronger = bool(up or upv or up2 == "more")
    return nudge(ctx, e, 1.5 if stronger else 1 / 1.5, layer)["summary"]


@command("ae_fx_remove", r"(?:remove|delete|kill|get rid of|clear|take off|take out)(?: the| my| that)? (?P<eff>" + _EFF + r")(?: effect)?"
         + _TO_LAYER.replace("(?:to|on|for|onto|in)", "(?:from|on|of|in)"), r"(?:remove|delete|kill|get rid of|clear) (?:the )?(?P<eff2>" + _EFF + r") (?:effect )?(?:from|on) (?P<layer2>{layer})",
         examples=["remove the blur"], priority=6)
def cmd_remove(ctx, eff=None, layer=None, eff2=None, layer2=None):
    return remove_effect(ctx, eff or eff2, layer or layer2)["summary"]


@command("ae_fx_toggle", r"(?:turn|switch|toggle) (?P<state>off|on) (?:the |my )?(?P<eff>" + _EFF + r")(?: effect)?" + _TO_LAYER,
         r"(?P<state2>disable|enable|mute|unmute|hide|show) (?:the |my )?(?P<eff2>" + _EFF + r")(?: effect)?" + _TO_LAYER,
         r"(?:turn|switch) (?:the |my )?(?P<eff3>" + _EFF + r")(?: effect)? (?P<state3>off|on)" + _TO_LAYER,
         examples=["turn off the glow"], priority=6)
def cmd_toggle(ctx, state=None, eff=None, state2=None, eff2=None, eff3=None, state3=None, layer=None):
    s = (state or state3 or state2 or "").lower()
    return toggle_effect(ctx, eff or eff2 or eff3, s in ("on", "enable", "unmute", "show"), layer)["summary"]


@command("ae_fx_set", r"(?:set|make|change|put)(?: the| its| my)? (?P<eff>" + _EFF + r")(?: effect)?(?: (?P<par>[a-z ]{2,24}?))? (?:to|at|=|by) (?P<val>" + _VAL + ")" + _UNIT + _TO_LAYER,
         r"(?:set|make|change|put)(?: the| its| my)? (?P<eff2>" + _EFF + r")(?: effect)?(?: (?P<par2>[a-z ]{2,24}?))? (?:to|at|=) (?P<col>" + _COLOR + r")" + _TO_LAYER,
         examples=["set blur to 40", "set the glow intensity to 2"], priority=7)
def cmd_set(ctx, eff=None, par=None, val=None, eff2=None, par2=None, col=None, layer=None):
    e, pn, v = eff or eff2, par or par2, val if val is not None else col
    return _set_or_add(ctx, e, pn, v, layer)["_summary"]


@command("ae_fx_amount", r"(?:the |my )?(?P<eff>" + _EFF + r")(?: (?P<par>amount|radius|size|strength|intensity|blurriness|opacity))?(?: of| at| =| to)? (?P<val>" + _VAL + ")" + _UNIT + _TO_LAYER,
         examples=["blur 20", "gaussian blur 15"], priority=7)
def cmd_amount(ctx, eff, val, par=None, layer=None):
    return _set_or_add(ctx, eff, par, val, layer)["_summary"]


@command("ae_fx_color", r"(?:fill|paint)(?: it| this| them| the layer| that)?(?: with| in| to| as| solid)? (?P<col>" + _COLOR + r")(?: fill)?" + _TO_LAYER,
         r"(?:tint)(?: it| this| them| the layer| that)? (?:with |in |to )?(?P<tcol>" + _COLOR + r")" + _TO_LAYER,
         examples=["fill it red", "tint it blue"], priority=7)
def cmd_color(ctx, col=None, tcol=None, layer=None):
    if tcol:
        return apply_effect(ctx, "tint", _targets(ctx, layer), {"map_white": tcol}, reuse=True, label="Tint")["_summary"]
    return apply_effect(ctx, "fill", _targets(ctx, layer), {"color": col}, reuse=True, label="Fill")["_summary"]


@command("ae_fx_add", r"(?:add|apply|put|use|give(?: it| this| them)?|slap on|throw on)(?: on| in)? (?:an? |the |some |a bit of |my )?(?P<eff>" + _EFF + r")(?: effect)?" + _TO_LAYER,
         r"(?P<eff3>" + _EFF + r")(?: it| this| them)" + _TO_LAYER,
         r"(?:isme|is me|ispe|isko|is pe|isme ?pe) (?:ek |thoda |bohot )?(?P<eff2>" + _EFF + r")(?: effect)? (?:daal|dal|laga|laaga|lagao|add|dalo)(?: do| de| dena| dijiye| karo| kar do)?",
         r"(?:add|apply|put|use)(?: an?| the)? effect (?P<name>[a-z0-9 &/\-\.\(\)]{2,40}?)" + _TO_LAYER,
         r"(?:add|apply|put|use)(?: an?| the)? (?P<name2>[a-z0-9 &/\-\.\(\)]{2,40}?) effect" + _TO_LAYER,
         examples=["add glow", "add a vignette", "add drop shadow", "add effect cc light rays", "isme glow daal do"], priority=5)
def cmd_add(ctx, eff=None, eff2=None, eff3=None, name=None, name2=None, layer=None):
    e = eff or eff2 or eff3 or name or name2
    return apply_effect(ctx, e, _targets(ctx, layer), None)["_summary"]


def _set_or_add(ctx, eff: str, par: str | None, val, layer) -> dict:
    """'blur 20' / 'set the glow intensity to 2' / 'fill it red': the effect is re-used when it is already there, so asking
    twice never stacks two blurs."""
    d = resolve_effect(eff, ctx)
    if par:
        alias, p = find_param(d, par)
        if not p:
            raise SkillError(f"{d.label} has no '{par}' setting")
    else:
        alias, p = find_param(d, eff, fuzzy=False)          # "contrast 20", "saturation 50": the word names the setting
        if not p:
            alias = d.default_param
            p = d.params.get(alias or "")
        if not p:
            raise SkillError(f"say which {d.label} setting to set")
    return apply_effect(ctx, d.label if d.key else eff, _targets(ctx, layer), {alias: val}, reuse=True)


def nudge(ctx, eff: str, factor: float, layer=None) -> dict:
    d = resolve_effect(eff, ctx)
    alias = d.strength_param or d.default_param
    if not alias:
        raise SkillError(f"{d.label} has no single strength to change. Say which setting")
    op = {"mul": factor}
    r = set_effect(ctx, d, _targets(ctx, layer), {alias: op})
    rows = [x for x in r.get("layers") or [] if not x.get("error")]
    r["summary"] = f"Made {d.label} {'stronger' if factor > 1 else 'weaker'} on {_layer_words(rows)}{_param_note(rows)}."
    return r


def remove_effect(ctx, eff: str | None, layer=None) -> dict:
    d = resolve_effect(eff, ctx) if eff else None
    spec = {"layers": _targets(ctx, layer), "effect": {"matchName": d.match, "which": "all"} if d else "all"}
    r = ctx.change("aeEffectRemove", {"specJson": json.dumps(spec)})
    rows = r.get("layers") or []
    names = [n for x in rows for n in x.get("removed", [])]
    if rows and all(x.get("error") for x in rows):
        raise SkillError(_first_error(rows))
    if not names:
        raise SkillError(f"There is no {d.label} on {_layer_words(rows)}" if d else f"{_layer_words(rows)} has no effects")
    r["summary"] = f"Removed {', '.join(dict.fromkeys(names))} from {_layer_words(rows)}."
    return r


def toggle_effect(ctx, eff: str, enabled, layer=None) -> dict:
    d = resolve_effect(eff, ctx)
    spec = {"layers": _targets(ctx, layer), "effect": {"matchName": d.match, "which": "all"}, "enabled": enabled}
    r = ctx.change("aeEffectToggle", {"specJson": json.dumps(spec)})
    rows = r.get("layers") or []
    if not r.get("changed"):
        raise SkillError(_first_error(rows) or f"There is no {d.label} on {_layer_words(rows)}")
    r["summary"] = f"Turned {d.label} {'on' if enabled is True else 'off' if enabled is False else 'over'} on {_layer_words(rows)}."
    return r


def reorder_effect(ctx, eff: str, to, layer=None) -> dict:
    d = resolve_effect(eff, ctx)
    r = ctx.change("aeEffectReorder", {"specJson": json.dumps({"layers": _targets(ctx, layer), "effect": {"matchName": d.match, "which": "last"}, "to": to})})
    rows = r.get("layers") or []
    if not r.get("moved"):
        raise SkillError(_first_error(rows) or "nothing moved")
    r["summary"] = f"Moved {d.label} to {to} on {_layer_words(rows)}."
    return r


def list_effects(ctx, layer=None, effect: str | None = None, depth: int = 2) -> dict:
    d = resolve_effect(effect, ctx) if effect else None
    spec = {"layers": _targets(ctx, layer), "depth": int(depth), "effect": {"matchName": d.match, "which": "all"} if d else None}
    r = ctx.ae("aeEffectList", {"specJson": json.dumps(spec)})
    r["table_diff"] = learn_from_list(r) if depth > 1 else {}
    parts = []
    for row in r.get("layers") or []:
        if row.get("error"):
            parts.append(f"{row.get('layerName') or row.get('layer')}: {row['error']}")
            continue
        names = [e["name"] + ("" if e.get("enabled", True) else " (off)") for e in row.get("effects") or []]
        parts.append(f"{row.get('layerName')}: " + (", ".join(names) if names else "no effects"))
    r["summary"] = "; ".join(parts) + "." if parts else "No layers."
    return r


def copy_effects(ctx, src=None, dst=None, eff: str | None = None) -> dict:
    snap = ctx.snapshot(light=True)
    rows = snap.get("layers") or []
    sel = [r for r in rows if r.get("selected") or r.get("index") in (snap.get("selection") or [])]
    if src and key(src) not in _SELF:
        s = _targets(ctx, src)
        s_idx = s[0] if isinstance(s, list) else None
    else:
        if not sel:
            raise SkillError("select the layer to copy from")
        s_idx = int(sel[0]["index"])
    d = key(dst or "")
    if d in ("other layers", "all the other layers", "all other layers", "the rest", "all layers") or not d:
        pool = [r for r in sel if r["index"] != s_idx] if len(sel) > 1 else [r for r in rows if r["index"] != s_idx]
        targets = [int(r["index"]) for r in pool]
    else:
        t = _targets(ctx, dst)
        targets = [i for i in (t if isinstance(t, list) else []) if i != s_idx]
    if not targets:
        raise SkillError("there are no other layers to copy to")
    selector = {"matchName": resolve_effect(eff, ctx).match, "which": "all"} if eff else None
    r = ctx.change("aeEffectCopy", {"specJson": json.dumps({"from": {"layer": s_idx, "effect": selector}, "to": targets})})
    if not r.get("copied"):
        raise SkillError(_first_error(r.get("layers") or []) or "nothing was copied")
    r["summary"] = f"Copied {'effects' if not eff else eff} from layer {s_idx} to {len(targets)} layer{'s' if len(targets) != 1 else ''}."
    return r


# ================================================================ tools for the AI

def _rows_out(r: dict) -> dict:
    return {k: v for k, v in r.items() if not k.startswith("_")}


@tool("ae_effect", "Add, change, remove, switch off or move an After Effects effect on layers, by match name (works in any language "
      "of After Effects). Known effects: blurs, glow, fill, tint, drop shadow, turbulent displace, noise, grain, vignette, "
      "hue/saturation, levels, curves, gradient ramp, fractal noise, transform, motion tile, mirror, echo, wipes, keylight, "
      "stroke, wave warp, bulge, sharpen, expression controls; any other name is searched in the installed effects. One undo step.",
      {"layer": "layer name/number/'selected' (default selected)", "effect": "effect name or matchName",
       "params": "{setting: value}: numbers, colours ('red', '#ff8800'), points [x,y], {'keys':[{'time':s,'value':v}]}, "
                 "{'mul':1.5} to scale the current value, {'expression':'wiggle(2,30)'}",
       "action": "add (default) | apply (re-use the effect if present) | set (existing only) | remove | enable | disable | toggle | move | copy",
       "to": "for move: index|top|bottom|up|down; for copy: target layers", "name": "rename the new effect"},
      keywords=["effect", "blur", "glow", "fill", "tint", "shadow", "noise", "grain", "vignette", "displace", "matchname", "gaussian",
                "remove effect", "copy effects", "effects", "color correction", "keylight"])
def effect_tool(ctx, effect: str = "", layer=None, params=None, action: str = "add", to=None, name: str | None = None):
    action = (action or "add").lower()
    targets = _targets(ctx, layer) if layer not in (None, "", "selected") else "selected"
    if action in ("add", "apply"):
        r = apply_effect(ctx, effect, targets, params, reuse=(action == "apply"), name=name)
    elif action == "set":
        r = set_effect(ctx, effect, targets, params)
    elif action == "remove":
        r = remove_effect(ctx, effect or None, layer)
    elif action in ("enable", "disable", "toggle"):
        r = toggle_effect(ctx, effect, True if action == "enable" else False if action == "disable" else "toggle", layer)
    elif action == "move":
        r = reorder_effect(ctx, effect, to if to is not None else "top", layer)
    elif action == "copy":
        r = copy_effects(ctx, layer, to if isinstance(to, str) else "other layers", effect or None)
        if isinstance(to, list):
            raise SkillError("to must be a layer name or 'other layers'")
    else:
        raise SkillError("action must be add, apply, set, remove, enable, disable, toggle, move or copy")
    out = _rows_out(r)
    out["summary"] = r.get("summary") or r.get("_summary")
    return out


@tool("ae_effect_list", "List the effects on layers with their parameters (matchNames, kinds, current values). Also the probe "
      "that teaches Nimbus an effect's real parameter matchNames.",
      {"layer": "layer name/number/'selected' (default selected)", "effect": "limit to one effect", "depth": "1 effects only, 2 + parameters (default), 3 + nested groups"},
      keywords=["effects", "list effects", "what effects", "parameters", "matchname", "probe"])
def effect_list_tool(ctx, layer=None, effect: str | None = None, depth: int = 2):
    return _rows_out(list_effects(ctx, layer, effect, depth))
