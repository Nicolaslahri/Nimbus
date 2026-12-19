"""Widget spec format, validation and layout resolution.

Spec keys: id, name, description, icon (Material Symbols name), accent (#rrggbb), category, size {w,h} in grid cells,
refresh_s (seconds between provider calls), provider (key in providers.PROVIDERS), platforms (subset of
linux/windows/darwin), params [{key,label,type,default,options?}], layout [elements], actions [{id,label,confirm?}].

Layout elements, each bound to a dotted path in the provider's data:
  {"type":"text","bind":"time","style":"display|title|body|caption"}
  {"type":"bar","pct":"cpu","label":"CPU","text":"cpu_text","optional":true}   optional: hidden when the value is missing
  {"type":"list","bind":"items","empty":"Nothing here"}      items: {id,title,sub?,checked?}
  {"type":"buttons","bind":"buttons"}                         items: {id,label,action}
"""
from __future__ import annotations

import re
from typing import Any

OSES = ("linux", "windows", "darwin")
PARAM_TYPES = ("text", "number", "bool", "choice", "lines")
ELEMENT_TYPES = ("text", "bar", "list", "buttons")
STYLES = ("display", "title", "body", "caption")
_ID = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def validate_spec(spec: dict) -> list[str]:
    """Problems with a spec, as readable strings; empty means it is fine."""
    bad: list[str] = []
    if not isinstance(spec, dict):
        return ["spec is not a dict"]
    if not _ID.match(str(spec.get("id", ""))):
        bad.append("id must be lowercase letters, digits and underscores")
    for k in ("name", "description", "icon", "category", "provider"):
        if not isinstance(spec.get(k), str) or not spec[k]:
            bad.append(f"{k} is missing")
    if not _COLOR.match(str(spec.get("accent", ""))):
        bad.append("accent must be #rrggbb")
    size = spec.get("size") or {}
    if not (isinstance(size.get("w"), int) and isinstance(size.get("h"), int) and 1 <= size["w"] <= 4 and 1 <= size["h"] <= 4):
        bad.append("size needs integer w and h between 1 and 4")
    if not isinstance(spec.get("refresh_s"), (int, float)) or spec["refresh_s"] < 1:
        bad.append("refresh_s must be at least 1")
    if not set(spec.get("platforms") or []) <= set(OSES) or not spec.get("platforms"):
        bad.append("platforms must be a non-empty subset of linux/windows/darwin")
    seen = set()
    for p in spec.get("params") or []:
        if not isinstance(p, dict) or not p.get("key") or p.get("type") not in PARAM_TYPES:
            bad.append(f"bad param {p!r}")
            continue
        if p["key"] in seen:
            bad.append(f"duplicate param {p['key']}")
        seen.add(p["key"])
        if p["type"] == "choice" and not p.get("options"):
            bad.append(f"choice param {p['key']} needs options")
        if not p.get("label"):
            bad.append(f"param {p['key']} needs a label")
    if not spec.get("layout"):
        bad.append("layout is empty")
    for el in spec.get("layout") or []:
        t = el.get("type") if isinstance(el, dict) else None
        if t not in ELEMENT_TYPES:
            bad.append(f"unknown layout element {t!r}")
        elif t == "text" and (not el.get("bind") or el.get("style", "body") not in STYLES):
            bad.append("text element needs bind and a known style")
        elif t == "bar" and not el.get("pct"):
            bad.append("bar element needs pct")
        elif t in ("list", "buttons") and not el.get("bind"):
            bad.append(f"{t} element needs bind")
    ids = set()
    for a in spec.get("actions") or []:
        if not isinstance(a, dict) or not a.get("id") or not a.get("label"):
            bad.append(f"bad action {a!r}")
        else:
            ids.add(a["id"])
    return bad


def default_params(spec: dict) -> dict[str, Any]:
    return {p["key"]: p.get("default") for p in spec.get("params", [])}


def coerce_params(spec: dict, given: dict | None) -> dict[str, Any]:
    """Defaults plus the user's values, each forced to its declared type; unknown keys are dropped."""
    out = default_params(spec)
    for p in spec.get("params", []):
        if not given or p["key"] not in given:
            continue
        v, t = given[p["key"]], p["type"]
        try:
            if t == "number":
                v = float(v)
                v = int(v) if v == int(v) else v
            elif t == "bool":
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            elif t == "choice":
                v = v if v in p["options"] else p.get("default")
            else:
                v = str(v)[:2000]
        except (TypeError, ValueError):
            continue
        out[p["key"]] = v
    return out


def dig(data: Any, path: str, default: Any = None) -> Any:
    for part in str(path).split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        else:
            return default
    return data


def _pct(v: Any) -> int:
    try:
        return max(0, min(100, round(float(v))))
    except (TypeError, ValueError):
        return 0


def render_model(spec: dict, data: dict) -> dict:
    """Turn provider data into the flat, ready-to-draw model the bar renders. Never raises on odd data."""
    head = {"type": spec["id"], "name": spec["name"], "icon": spec["icon"], "accent": spec["accent"]}
    if data.get("error"):
        return {**head, "error": str(data["error"]), "rows": []}
    rows: list[dict] = []
    for el in spec["layout"]:
        t = el["type"]
        if t == "text":
            v = dig(data, el["bind"], el.get("fallback", ""))
            rows.append({"type": "text", "style": el.get("style", "body"), "text": "" if v is None else str(v)})
        elif t == "bar":
            if el.get("optional") and dig(data, el["pct"]) is None:
                continue
            rows.append({"type": "bar", "label": el.get("label", ""), "pct": _pct(dig(data, el["pct"])),
                         "text": str(dig(data, el["text"], "")) if el.get("text") else ""})
        elif t == "list":
            items = []
            for it in dig(data, el["bind"], []) or []:
                if isinstance(it, dict):
                    items.append({"id": str(it.get("id", "")), "title": str(it.get("title", "")),
                                  "sub": str(it.get("sub", "")), "checked": bool(it.get("checked", False))})
            rows.append({"type": "list", "items": items, "empty": el.get("empty", "Nothing here")})
        elif t == "buttons":
            items = [{"id": str(b.get("id", "")), "label": str(b.get("label", "")), "action": str(b.get("action", "press"))}
                     for b in dig(data, el["bind"], []) or [] if isinstance(b, dict)]
            rows.append({"type": "buttons", "items": items})
    return {**head, "error": "", "rows": rows}
