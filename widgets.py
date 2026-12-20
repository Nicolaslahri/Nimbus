"""Nimbus widget runtime core: small desktop widgets made from a JSON spec or a sandboxed QML file.

This module has no GUI code. It defines the spec format (docs/widgets.md), validates it, stores widgets and their
positions in the config folder, samples the data sources, turns a spec plus live data into a resolved "frame" (a plain
tree the Quickshell bar on Linux and the Qt bar on Windows both draw with shell/WidgetView.qml), and runs the actions
a widget's buttons trigger. nimbusd.py owns one Engine and forwards "widget_*" commands to it.

Events the engine emits (through the daemon's emit):
    widgets        {widgets: [summary...], templates: [name...]}   the list changed (also the answer to widget_list)
    widget_frame   {id, frame}        a spec widget's new picture (only sent when it changed)
    widget_qml     {id, source}       a QML widget's checked source text
    widget_data    {id, data, vars}   a QML widget's live data
    widget_confirm {token, id, kind, prompt}   asks the user; answer with {"cmd":"widget_answer","token":..,"ok":true|false}
    widget_run     {id, text}         the UI runs `text` exactly as if it had been typed
    widget_error   {id, error}

Commands it accepts (see Engine.handle): widget_list, widget_reload, widget_show/hide/toggle, widget_move,
widget_resize, widget_action, widget_answer, widget_delete, widget_create, widget_secret.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor

import widget_expr as ex
import widget_sources as src

SPEC_VERSION = 1
WIN = sys.platform.startswith("win")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
RESERVED = {"vars", "it", "index", "args", "widget", "theme", "true", "false", "null"}
LAYERS = ("bottom", "overlay")
COLOR_TOKENS = ("cyan", "violet", "ink", "dim", "danger", "warn", "ok")
HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
MAX_SPEC_BYTES = 128 * 1024
MAX_QML_BYTES = 64 * 1024
MAX_NODES, MAX_DEPTH, MAX_SOURCES, MAX_ACTIONS = 200, 8, 12, 24
MAX_FRAME_NODES = 400


# ================================================================ paths and private files

def config_dir() -> str:
    env = os.environ.get("NIMBUS_CONFIG_DIR")
    if env:
        return env
    home = os.path.expanduser("~")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def write_private(path: str, text: str) -> None:
    """Atomic write, owner-only (chmod 600; on Windows the file sits in the user's own profile folder)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def read_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# ================================================================ QML sandbox (static check)

QML_TYPES = {
    "Item", "Rectangle", "Text", "Row", "Column", "Grid", "Flow", "RowLayout", "ColumnLayout", "GridLayout", "Repeater",
    "MouseArea", "Timer", "Canvas", "Shape", "ShapePath", "PathLine", "PathArc", "PathAngleArc", "PathMove", "PathQuad",
    "PathSvg", "Gradient", "GradientStop", "Rotation", "Scale", "Translate", "NumberAnimation", "ColorAnimation",
    "SequentialAnimation", "ParallelAnimation", "PauseAnimation", "PropertyAnimation", "Behavior", "State",
    "Transition", "PropertyChanges", "QtObject", "HoverHandler", "TapHandler",
}
QML_IMPORTS = {"QtQuick", "QtQuick.Layouts", "QtQuick.Shapes"}
_QML_FORBIDDEN = re.compile(
    r"\b(XMLHttpRequest|WebSocket|fetch|eval|Function|Process|Loader|Component|createQmlObject|createComponent|"
    r"createObject|WorkerScript|Quickshell|Wayland|FileView|FileDialog|Window|Image|AnimatedImage|BorderImage|"
    r"ShaderEffect|FontLoader|MediaPlayer|WebView|globalThis|require|importScripts|import)\b"
    r"|(?<!widget)\.\s*data\b"
    r"|\.\s*(?:children|resources|parent|contentItem|window|__proto__|constructor|prototype)\b"
    r"|\b(?:source|sourceComponent|url|sourceItem)\s*:")
_QML_QT = re.compile(r"\bQt\s*\.\s*(\w+)")
_QT_OK = {"rgba", "alpha", "lighter", "darker", "tint", "hsla", "hsva", "point", "size", "rect", "formatTime",
          "formatDate", "formatDateTime"}
_QML_PARENT = re.compile(r"(?<![\w.])parent\b(?!\s*\.\s*(?:width|height|left|right|top|bottom|horizontalCenter|"
                         r"verticalCenter|x|y|implicitWidth|implicitHeight)\b)")


def _blank_strings_and_comments(code: str) -> str:
    out, i, n = [], 0, len(code)
    while i < n:
        c, d = code[i], code[i + 1] if i + 1 < n else ""
        if c == "/" and d == "/":
            j = code.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif c == "/" and d == "*":
            j = code.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", code[i:j]))
            i = j
        elif c in "\"'`":
            j = i + 1
            while j < n and code[j] != c:
                j += 2 if code[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(c + re.sub(r"[^\n]", " ", code[i + 1:j - 1]) + (c if j - i > 1 else ""))
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def check_qml(text: str) -> list[str]:
    """Why a QML widget may not run ([] = fine). A static allow-list, not an operating-system sandbox: it keeps a
    widget to drawing, layout, timers and `widget.data` / `widget.act()`, and refuses networking, files, processes,
    other imports and reaching up into the host. Only run QML you wrote or read."""
    errs: list[str] = []
    if len(text.encode("utf-8")) > MAX_QML_BYTES:
        return ["the QML file is larger than 64 KB"]
    for m in re.finditer(r"^\s*import\s+(.*)$", text, re.M):
        mod = re.match(r"^([A-Za-z][\w.]*)(?:\s+[\d.]+)?\s*(?://.*)?$", m.group(1).strip())
        if not mod or mod.group(1) not in QML_IMPORTS:
            errs.append(f"import {m.group(1).strip()!r} is not allowed (allowed: {', '.join(sorted(QML_IMPORTS))})")
    code = _blank_strings_and_comments(text)
    code_no_imports = re.sub(r"^\s*import\b.*$", "", code, flags=re.M)
    for m in _QML_FORBIDDEN.finditer(code_no_imports):
        errs.append(f"{m.group(0).strip()!r} is not allowed in a widget")
    for m in re.finditer(r"https?://|file://", text):
        errs.append("addresses are not allowed in QML (use an http_json source and widget.data)")
        break
    for m in _QML_QT.finditer(code_no_imports):
        name = m.group(1)
        if not name[:1].isupper() and name not in _QT_OK:
            errs.append(f"Qt.{name} is not allowed")
    if _QML_PARENT.search(code_no_imports) and not all(
            re.search(r"anchors\s*\.\s*(?:fill|centerIn)\s*:\s*$", code_no_imports[max(0, m.start() - 40):m.start()])
            for m in _QML_PARENT.finditer(code_no_imports)):
        errs.append("'parent' may only be used for anchors.fill / anchors.centerIn or its width/height/x/y")
    local = set(re.findall(r"\bcomponent\s+([A-Z]\w*)\s*:", code_no_imports))
    for m in re.finditer(r"\b([A-Z]\w*(?:\.[A-Z]\w*)*)\s*(?:on\s+\w+\s*)?\{", code_no_imports):
        name = m.group(1)
        if name not in QML_TYPES and name not in local:
            errs.append(f"the type {name} is not allowed (allowed: {', '.join(sorted(QML_TYPES))})")
    if not re.search(r"^\s*(?:Item|Rectangle|Column|Row|ColumnLayout|RowLayout)\s*\{", code_no_imports, re.M):
        errs.append("the file needs one root Item (or Rectangle, Column, Row)")
    return sorted(set(errs))[:12]


# ================================================================ spec validation

def _num(v, lo, hi, default):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, x))


def _clean_color(v, where: str, errs: list[str]):
    if v is None:
        return None
    if not isinstance(v, str):
        errs.append(f"{where}: color must be text")
        return None
    if "{{" in v or v in COLOR_TOKENS or HEX_RE.match(v):
        return v
    errs.append(f"{where}: color {v!r} is not one of {', '.join(COLOR_TOKENS)} or a #hex value")
    return None


def _check_template(text, where: str, errs: list[str], names: set[str], allow_it: bool = False) -> bool:
    if not isinstance(text, str):
        return True
    try:
        refs = ex.references(text)
    except ex.ExprError as e:
        errs.append(f"{where}: {e}")
        return False
    bad = {r for r in refs if r not in names and not (allow_it and r in ("it", "index")) and r not in ("vars", "args", "widget", "theme")}
    if bad:
        errs.append(f"{where}: unknown name {sorted(bad)[0]!r} (sources: {', '.join(sorted(names - {'vars'})) or 'none'})")
        return False
    return True


NODE_PROPS = {
    "column": {"spacing", "align", "children"},
    "row": {"spacing", "align", "children"},
    "stack": {"children"},
    "text": {"text", "size", "weight", "color", "align", "lines", "mono"},
    "image": {"src", "radius", "fit"},
    "progress": {"value", "max", "color", "style", "label", "height"},
    "button": {"text", "icon", "action", "args", "style", "color"},
    "spacer": set(),
    "divider": {"color"},
    "list": {"items", "item", "limit", "empty", "direction", "spacing"},
}
COMMON_PROPS = {"type", "when", "grow", "width", "height", "opacity"}
PRIVATE_SOURCES = {"calendar", "notes", "timers", "media", "http_json"}


def _clean_node(n, where, errs, names, depth, count, ctx):
    """Validate and copy one node; returns the clean node or None."""
    count[0] += 1
    if count[0] > MAX_NODES:
        if count[0] == MAX_NODES + 1:
            errs.append(f"{where}: more than {MAX_NODES} nodes")
        return None
    if depth > MAX_DEPTH:
        errs.append(f"{where}: nested deeper than {MAX_DEPTH} levels")
        return None
    if not isinstance(n, dict) or n.get("type") not in NODE_PROPS:
        errs.append(f"{where}: needs a \"type\" of {', '.join(sorted(NODE_PROPS))}")
        return None
    t = n["type"]
    allowed = NODE_PROPS[t] | COMMON_PROPS
    out: dict = {"type": t}
    allow_it = ctx.get("it", False)
    for k, v in n.items():
        if k == "type":
            continue
        if k not in allowed:
            errs.append(f"{where}: \"{k}\" is not a property of {t}")
            continue
        w = f"{where}.{k}"
        if k == "when":
            if not isinstance(v, str):
                errs.append(f"{w}: must be an expression string")
                continue
            try:
                refs = ex.expression_references(v)
            except ex.ExprError as e:
                errs.append(f"{w}: {e}")
                continue
            bad = {r for r in refs if r not in names and not (allow_it and r in ("it", "index")) and r not in ("vars", "widget")}
            if bad:
                errs.append(f"{w}: unknown name {sorted(bad)[0]!r}")
                continue
            out[k] = v
        elif k == "children":
            if not isinstance(v, list):
                errs.append(f"{w}: must be a list")
                continue
            kids = [_clean_node(c, f"{where}.children[{i}]", errs, names, depth + 1, count, ctx) for i, c in enumerate(v)]
            out[k] = [c for c in kids if c]
        elif k in ("item", "empty"):
            sub_ctx = dict(ctx, it=(k == "item") or ctx.get("it", False))
            c = _clean_node(v, w, errs, names, depth + 1, count, sub_ctx)
            if c:
                out[k] = c
        elif k == "items":
            if not isinstance(v, str):
                errs.append(f"{w}: must be an expression like \"cal.items\"")
                continue
            try:
                refs = ex.expression_references(v)
            except ex.ExprError as e:
                errs.append(f"{w}: {e}")
                continue
            if refs - names - {"vars", "it"}:
                errs.append(f"{w}: unknown name {sorted(refs - names - {'vars', 'it'})[0]!r}")
                continue
            out[k] = v
        elif k == "args":
            if not isinstance(v, dict) or len(v) > 8:
                errs.append(f"{w}: must be an object of up to 8 values")
                continue
            clean = {}
            for ak, av in v.items():
                if _check_template(av if isinstance(av, str) else "", f"{w}.{ak}", errs, names, allow_it):
                    clean[str(ak)[:24]] = av if isinstance(av, (str, int, float, bool)) or av is None else str(av)
            out[k] = clean
        elif k in ("color",):
            c = _clean_color(v, w, errs)
            if c is not None and _check_template(c, w, errs, names, allow_it):
                out[k] = c
        elif k == "action":
            if not isinstance(v, str) or not NAME_RE.match(v):
                errs.append(f"{w}: must be the name of an entry in \"actions\"")
                continue
            ctx.setdefault("used_actions", set()).add(v)
            out[k] = v
        elif k == "src":
            if not isinstance(v, str):
                errs.append(f"{w}: must be text")
                continue
            if _check_template(v, w, errs, names, allow_it):
                if "{{" in v:
                    leaked = ex.references(v) & ctx.get("private_names", set())
                    if leaked:
                        errs.append(f"{w}: an image address may not contain private data ({sorted(leaked)[0]}): "
                                    "it is fetched from the network")
                        continue
                out[k] = v
        elif isinstance(v, str):
            if _check_template(v, w, errs, names, allow_it):
                out[k] = v[:2000]
        elif isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        else:
            errs.append(f"{w}: unsupported value")
    if t == "button" and "action" not in out:
        errs.append(f"{where}: a button needs an \"action\"")
    if t == "list" and "items" not in out:
        errs.append(f"{where}: a list needs \"items\"")
    if t == "list" and "item" not in out:
        errs.append(f"{where}: a list needs an \"item\" node")
    return out


ACTION_PROPS = {
    "run": {"text", "confirm"}, "open_url": {"url"}, "timer": {"seconds", "label"}, "note": {"text"},
    "set": {"var", "value"}, "toggle": {"var"}, "refresh": set(), "hide": set(),
    "http": {"url", "method", "body", "headers"}, "sequence": {"steps"},
}


def _clean_source(name, s, errs):
    if not NAME_RE.match(name) or name in RESERVED:
        errs.append(f"sources.{name}: the name must be lowercase letters, digits and _ (and not {', '.join(sorted(RESERVED))})")
        return None
    if not isinstance(s, dict) or s.get("type") not in src.SOURCE_TYPES:
        errs.append(f"sources.{name}: \"type\" must be one of {', '.join(src.SOURCE_TYPES)}")
        return None
    t = s["type"]
    default, least = src.EVERY[t]
    out = {"type": t, "every": _num(s.get("every", default), least, 86400, default)}
    if t == "clock" and s.get("tz"):
        out["tz"] = str(s["tz"])[:40]
    if t == "calendar":
        out["days"] = int(_num(s.get("days", 1), 1, 31, 1))
        out["limit"] = int(_num(s.get("limit", 5), 1, 20, 5))
    if t == "notes":
        out["limit"] = int(_num(s.get("limit", 5), 1, 30, 5))
    if t == "http_json":
        url = s.get("url")
        if not isinstance(url, str) or not re.match(r"^https?://", url) or "{{" in url:
            errs.append(f"sources.{name}.url: an http(s) address (it cannot contain {{{{ }}}})")
            return None
        out["url"] = url[:500]
        out["timeout"] = _num(s.get("timeout", 8), 1, 15, 8)
        pick = s.get("pick") or {}
        if not isinstance(pick, dict) or len(pick) > 24:
            errs.append(f"sources.{name}.pick: an object of up to 24 \"name\": \"path.in.json\" pairs")
            return None
        out["pick"] = {str(k): str(v) for k, v in pick.items() if NAME_RE.match(str(k))}
        hdr = s.get("headers") or {}
        if not isinstance(hdr, dict) or len(hdr) > 8:
            errs.append(f"sources.{name}.headers: an object of up to 8 headers")
            return None
        out["headers"] = {str(k)[:40]: str(v)[:300] for k, v in hdr.items()}
    return out


def _clean_action(name, a, errs, names, actions_raw):
    where = f"actions.{name}"
    if not NAME_RE.match(name):
        errs.append(f"{where}: the name must be lowercase letters, digits and _")
        return None
    if not isinstance(a, dict) or a.get("type") not in ACTION_PROPS:
        errs.append(f"{where}: \"type\" must be one of {', '.join(ACTION_PROPS)}")
        return None
    t = a["type"]
    out: dict = {"type": t}
    for k, v in a.items():
        if k == "type":
            continue
        if k not in ACTION_PROPS[t]:
            errs.append(f"{where}: \"{k}\" is not a property of {t}")
            continue
        if k == "steps":
            if not isinstance(v, list) or not all(isinstance(x, str) and x in actions_raw for x in v) or len(v) > 8:
                errs.append(f"{where}.steps: a list of up to 8 other action names")
                continue
            out[k] = list(v)
        elif k == "headers":
            out[k] = {str(hk)[:40]: str(hv)[:300] for hk, hv in (v or {}).items()} if isinstance(v, dict) else {}
        elif k == "confirm":
            out[k] = v if isinstance(v, str) else bool(v)
        elif k == "seconds":
            out[k] = v if isinstance(v, str) else _num(v, 1, 86400 * 7, 60)
        elif isinstance(v, str):
            if _check_template(v, f"{where}.{k}", errs, names):
                out[k] = v[:1000]
        else:
            out[k] = v
    need = {"run": "text", "open_url": "url", "note": "text", "set": "var", "toggle": "var", "http": "url", "timer": "seconds"}
    if t in need and need[t] not in out:
        errs.append(f"{where}: \"{need[t]}\" is required")
    if t in ("set", "toggle") and not NAME_RE.match(str(out.get("var", ""))):
        errs.append(f"{where}.var: lowercase letters, digits and _")
    return out


def validate_spec(raw) -> tuple[dict | None, list[str]]:
    """(clean spec, errors). A spec with errors is never run; `errors` says what to fix, in plain words."""
    errs: list[str] = []
    if not isinstance(raw, dict):
        return None, ["the widget file must hold one JSON object"]
    if len(json.dumps(raw, default=str)) > MAX_SPEC_BYTES:
        return None, ["the widget spec is larger than 128 KB"]
    wid = raw.get("id")
    if not isinstance(wid, str) or not ID_RE.match(wid):
        errs.append("\"id\" must be 1-40 characters: lowercase letters, digits, - and _")
    ver = raw.get("version", SPEC_VERSION)
    if ver != SPEC_VERSION:
        errs.append(f"\"version\" {ver!r} is not supported (this Nimbus reads version {SPEC_VERSION})")
    kind = raw.get("kind", "spec")
    if kind not in ("spec", "qml"):
        errs.append("\"kind\" must be \"spec\" or \"qml\"")
    layer = raw.get("layer", "bottom")
    if layer not in LAYERS:
        errs.append(f"\"layer\" must be one of {', '.join(LAYERS)}")
    size = raw.get("size") if isinstance(raw.get("size"), dict) else {}
    out: dict = {
        "version": SPEC_VERSION, "id": wid, "name": str(raw.get("name") or wid or "Widget")[:60], "kind": kind,
        "layer": layer if layer in LAYERS else "bottom",
        "description": str(raw.get("description", ""))[:200],
        "size": {"w": int(_num(size.get("w", 260), 60, 1600, 260)), "h": int(_num(size.get("h", 140), 40, 1200, 140)),
                 "min_w": int(_num(size.get("min_w", 100), 60, 1600, 100)), "min_h": int(_num(size.get("min_h", 60), 40, 1200, 60))},
        "draggable": bool(raw.get("draggable", True)), "resizable": bool(raw.get("resizable", True)),
        "style": {},
    }
    st = raw.get("style") if isinstance(raw.get("style"), dict) else {}
    bg = st.get("background", "glass")
    if bg not in ("glass", "solid", "none"):
        errs.append("style.background must be glass, solid or none")
        bg = "glass"
    out["style"] = {"background": bg, "radius": int(_num(st.get("radius", 22), 0, 60, 22)),
                    "padding": int(_num(st.get("padding", 14), 0, 48, 14)),
                    "accent": _clean_color(st.get("accent", "cyan"), "style.accent", errs) or "cyan"}
    pos = raw.get("position")
    if isinstance(pos, dict):
        out["position"] = {"x": int(_num(pos.get("x", 60), -10000, 20000, 60)), "y": int(_num(pos.get("y", 60), -10000, 20000, 60))}
    # sources
    srcs_raw = raw.get("sources") or {}
    if not isinstance(srcs_raw, dict) or len(srcs_raw) > MAX_SOURCES:
        errs.append(f"\"sources\" must be an object with at most {MAX_SOURCES} entries")
        srcs_raw = {}
    sources = {}
    for name, s in srcs_raw.items():
        c = _clean_source(name, s, errs)
        if c:
            sources[name] = c
    out["sources"] = sources
    names = set(sources) | {"vars"}
    private = {n for n, s in sources.items() if s["type"] in PRIVATE_SOURCES}
    # actions
    acts_raw = raw.get("actions") or {}
    if not isinstance(acts_raw, dict) or len(acts_raw) > MAX_ACTIONS:
        errs.append(f"\"actions\" must be an object with at most {MAX_ACTIONS} entries")
        acts_raw = {}
    actions = {}
    for name, a in acts_raw.items():
        c = _clean_action(name, a, errs, names | {"args"}, acts_raw)
        if c:
            actions[name] = c
    out["actions"] = actions
    # vars (the widget's own small state: strings, numbers, booleans)
    dv = raw.get("vars") if isinstance(raw.get("vars"), dict) else {}
    out["vars"] = {str(k): v for k, v in list(dv.items())[:16] if NAME_RE.match(str(k)) and isinstance(v, (str, int, float, bool))}
    if kind == "spec":
        used: set = set()
        ctx = {"private_names": private, "used_actions": used}
        root = _clean_node(raw.get("root"), "root", errs, names, 0, [0], ctx)
        if root is None and not any(e.startswith("root") for e in errs):
            errs.append("root: the widget needs a \"root\" node")
        out["root"] = root
        for a in used:
            if a not in actions:
                errs.append(f"a button uses the action {a!r}, which is not in \"actions\"")
    else:
        q = raw.get("qml", f"{wid}.qml")
        if not isinstance(q, str) or not re.match(r"^[A-Za-z0-9_-]+\.qml$", q):
            errs.append("\"qml\" must be a plain file name like clock.qml (kept next to the JSON file)")
        else:
            out["qml"] = q
    return (None if errs else out), errs


# ================================================================ rendering a spec into a frame

def _scope(spec: dict, data: dict, vars_: dict, extra: dict | None = None) -> dict:
    s = dict(data)
    s["vars"] = vars_
    s["widget"] = {"id": spec["id"], "name": spec["name"]}
    if extra:
        s.update(extra)
    return s


def _resolve(v, scope):
    if isinstance(v, str):
        r = ex.render_value(v, scope) if "{{" in v else v
        return r if isinstance(r, (int, float, bool)) or r is None else ex.to_text(r)[:2000]
    return v


def _render_node(n: dict, scope: dict, budget: list[int]):
    if budget[0] <= 0:
        return None
    if n.get("when") and not ex.truthy(ex.evaluate(n["when"], scope)):
        return None
    budget[0] -= 1
    t = n["type"]
    if t == "list":
        items = ex.evaluate(n["items"], scope)
        items = items if isinstance(items, list) else []
        kids = []
        for i, it in enumerate(items[:int(_num(n.get("limit", 20), 0, 50, 20))]):
            k = _render_node(n["item"], dict(scope, it=it, index=i), budget)
            if k:
                kids.append(k)
        if not kids and n.get("empty"):
            k = _render_node(n["empty"], scope, budget)
            if k:
                kids.append(k)
        return {"type": n.get("direction") if n.get("direction") in ("row", "column") else "column",
                "spacing": n.get("spacing", 6), "children": kids, **{k: n[k] for k in ("grow", "width", "height", "opacity") if k in n}}
    out: dict = {}
    for k, v in n.items():
        if k in ("when", "item", "empty", "items"):
            continue
        if k == "children":
            out[k] = [c for c in (_render_node(c, scope, budget) for c in v) if c]
        elif k == "args":
            out[k] = {ak: _resolve(av, scope) for ak, av in v.items()}
        else:
            out[k] = _resolve(v, scope)
    if t == "progress":
        mx = ex._num(out.get("max", 1)) or 1
        val = ex._num(out.get("value"))
        out["fraction"] = 0 if val is None else max(0.0, min(1.0, val / mx))
    return out


def render_frame(spec: dict, data: dict, vars_: dict) -> dict:
    """The resolved picture of a spec widget: the same tree, with every {{ }} filled in and `when` applied."""
    scope = _scope(spec, data, vars_)
    root = _render_node(spec["root"], scope, [MAX_FRAME_NODES]) or {"type": "column", "children": []}
    return {"v": 1, "style": dict(spec["style"]), "root": root}


# ================================================================ templates (the widgets Nimbus ships)

def _card(children, **kw):
    return {"type": "column", "spacing": kw.get("spacing", 6), "children": children}


TEMPLATES: dict[str, dict] = {
    "clock": {"id": "clock", "name": "Clock", "description": "Big time and date", "size": {"w": 240, "h": 120},
              "sources": {"clock": {"type": "clock"}},
              "root": _card([{"type": "text", "text": "{{ clock.time }}", "size": 44, "weight": "bold", "mono": True},
                             {"type": "text", "text": "{{ clock.date }}", "size": 15, "color": "dim"}], spacing=2)},
    "now-playing": {"id": "now-playing", "name": "Now playing", "description": "Song, artist and playback controls",
                    "size": {"w": 320, "h": 130},
                    "sources": {"np": {"type": "media"}},
                    "actions": {"toggle": {"type": "run", "text": "play pause"}, "next": {"type": "run", "text": "next song"},
                                "prev": {"type": "run", "text": "previous song"}},
                    "root": _card([
                        {"type": "text", "text": "{{ np.title | default:\"Nothing playing\" | trunc:34 }}", "size": 17, "weight": "bold"},
                        {"type": "text", "text": "{{ np.artist }}", "size": 13, "color": "dim", "when": "np.active"},
                        {"type": "progress", "value": "{{ np.progress }}", "max": 1, "height": 4, "when": "np.active"},
                        {"type": "row", "spacing": 6, "children": [
                            {"type": "button", "icon": "skip_previous", "text": "Prev", "action": "prev", "style": "ghost"},
                            {"type": "button", "icon": "play_pause", "text": "{{ np.playing | yesno:\"Pause\":\"Play\" }}", "action": "toggle"},
                            {"type": "button", "icon": "skip_next", "text": "Next", "action": "next", "style": "ghost"}]}])},
    "system": {"id": "system", "name": "System", "description": "CPU, memory and disk", "size": {"w": 240, "h": 150},
               "sources": {"sys": {"type": "system", "every": 2}},
               "root": _card([
                   {"type": "progress", "label": "CPU  {{ sys.cpu | default:0 }}%", "value": "{{ sys.cpu }}", "max": 100},
                   {"type": "progress", "label": "RAM  {{ sys.ram_used_gb }} / {{ sys.ram_total_gb }} GB", "value": "{{ sys.ram }}", "max": 100, "color": "violet"},
                   {"type": "progress", "label": "Disk  {{ sys.disk_free_gb }} GB free", "value": "{{ sys.disk }}", "max": 100, "color": "ok"}], spacing=8)},
    "timers": {"id": "timers", "name": "Timers", "description": "Running timers and reminders", "size": {"w": 240, "h": 130},
               "sources": {"tm": {"type": "timers"}},
               "root": _card([
                   {"type": "list", "items": "tm.items", "limit": 4, "spacing": 6,
                    "item": {"type": "column", "spacing": 3, "children": [
                        {"type": "text", "text": "{{ it.label | trunc:26 }}  ·  {{ it.remaining | duration }}", "size": 14},
                        {"type": "progress", "value": "{{ it.progress }}", "max": 1, "height": 3}]},
                    "empty": {"type": "text", "text": "No timers running", "color": "dim", "size": 14}}])},
    "notes": {"id": "notes", "name": "Notes", "description": "Your latest notes", "size": {"w": 280, "h": 150},
              "sources": {"nt": {"type": "notes", "limit": 4}},
              "root": _card([
                  {"type": "list", "items": "nt.items", "limit": 4, "spacing": 4,
                   "item": {"type": "text", "text": "• {{ it | trunc:44 }}", "size": 14},
                   "empty": {"type": "text", "text": "No notes yet. Say \"note that ...\"", "color": "dim", "size": 14}}])},
    "agenda": {"id": "agenda", "name": "Agenda", "description": "Today on your calendar", "size": {"w": 300, "h": 160},
               "sources": {"cal": {"type": "calendar", "days": 1, "limit": 4}},
               "root": _card([
                   {"type": "text", "text": "{{ cal.error }}", "color": "danger", "size": 13, "when": "cal.error"},
                   {"type": "list", "items": "cal.items", "limit": 4, "spacing": 5,
                    "item": {"type": "text", "text": "{{ it.when }}  {{ it.title | trunc:28 }}", "size": 14},
                    "empty": {"type": "text", "text": "Nothing else today", "color": "dim", "size": 14, "when": "!cal.error"}}])},
}


# ================================================================ store: specs, positions, secrets

class Widget:
    """A widget on disk: its clean spec (or why it is broken), QML text, and where it sits."""

    def __init__(self, wid: str) -> None:
        self.id = wid
        self.spec: dict | None = None
        self.errors: list[str] = []
        self.qml: str = ""

    @property
    def broken(self) -> bool:
        return self.spec is None or bool(self.errors)


class Store:
    def __init__(self, root: str | None = None) -> None:
        self.root = root or config_dir()
        self.dir = os.path.join(self.root, "widgets")
        self.state_path = os.path.join(self.root, "widgets-state.json")
        self.secrets_path = os.path.join(self.root, "widgets-secrets.json")
        self.lock = threading.RLock()
        self.widgets: dict[str, Widget] = {}
        self.state: dict = {}
        self._sig = None
        self.reload()

    # ---- reading
    def signature(self) -> tuple:
        try:
            return tuple(sorted((n, os.stat(os.path.join(self.dir, n)).st_mtime_ns) for n in os.listdir(self.dir)
                                if n.endswith((".json", ".qml"))))
        except OSError:
            return ()

    def reload(self) -> None:
        with self.lock:
            st = read_json(self.state_path, {})
            self.state = st if isinstance(st, dict) else {}
            found: dict[str, Widget] = {}
            try:
                names = sorted(os.listdir(self.dir))
            except OSError:
                names = []
            for n in names:
                if not n.endswith(".json"):
                    continue
                wid = n[:-5]
                w = Widget(wid)
                path = os.path.join(self.dir, n)
                try:
                    if os.path.getsize(path) > MAX_SPEC_BYTES:
                        raise ValueError("the widget file is larger than 128 KB")
                    with open(path, encoding="utf-8") as f:
                        raw = json.load(f)
                except (OSError, ValueError) as e:
                    w.errors = [f"cannot read the file: {e}"]
                    found[wid] = w
                    continue
                spec, errs = validate_spec(raw)
                if spec and spec["id"] != wid:
                    errs.append(f"the file is called {n} but its id is {spec['id']!r}: they must match")
                if spec and spec["kind"] == "qml":
                    try:
                        with open(os.path.join(self.dir, spec["qml"]), encoding="utf-8") as f:
                            w.qml = f.read()
                        errs += check_qml(w.qml)
                    except OSError:
                        errs.append(f"the QML file {spec['qml']} is missing")
                w.spec, w.errors = spec, errs
                found[wid] = w
            self.widgets = found
            self._sig = self.signature()

    def changed(self) -> bool:
        return self.signature() != self._sig

    # ---- positions and per-widget state
    def st(self, wid: str) -> dict:
        return self.state.setdefault(wid, {})

    def save_state(self) -> None:
        with self.lock:
            write_private(self.state_path, json.dumps(self.state, indent=1))

    def geometry(self, w: Widget, index: int = 0) -> dict:
        spec = w.spec or {"size": {"w": 260, "h": 140, "min_w": 100, "min_h": 60}}
        s = self.state.get(w.id, {})
        sz = spec["size"]
        pos = spec.get("position") or {"x": 60 + 36 * index, "y": 60 + 36 * index}
        return {"x": int(s.get("x", pos["x"])), "y": int(s.get("y", pos["y"])),
                "w": max(sz["min_w"], int(s.get("w", sz["w"]))), "h": max(sz["min_h"], int(s.get("h", sz["h"]))),
                "screen": s.get("screen", "")}

    def visible(self, wid: str) -> bool:
        return bool(self.state.get(wid, {}).get("visible", True))

    # ---- writing
    def save_spec(self, raw: dict, qml: str | None = None) -> tuple[str | None, list[str]]:
        spec, errs = validate_spec(raw)
        if spec and spec["kind"] == "qml":
            text = qml if qml is not None else ""
            errs = errs + check_qml(text)
        if errs or not spec:
            return None, errs
        with self.lock:
            os.makedirs(self.dir, exist_ok=True)
            write_private(os.path.join(self.dir, spec["id"] + ".json"), json.dumps(raw, indent=2, ensure_ascii=False))
            if spec["kind"] == "qml":
                write_private(os.path.join(self.dir, spec["qml"]), qml or "")
            self.reload()
        return spec["id"], []

    def delete(self, wid: str) -> bool:
        with self.lock:
            w = self.widgets.get(wid)
            if not w:
                return False
            for name in (wid + ".json", (w.spec or {}).get("qml") or wid + ".qml"):
                try:
                    os.remove(os.path.join(self.dir, name))
                except OSError:
                    pass
            self.state.pop(wid, None)
            self.save_state()
            self.reload()
            return True

    # ---- secrets (header values for http_json: "${secret:NAME}")
    def _secrets(self) -> dict:
        d = read_json(self.secrets_path, {})
        return d if isinstance(d, dict) else {}

    def secret(self, name: str) -> str | None:
        v = self._secrets().get(name)
        return v if isinstance(v, str) else None

    def secret_names(self) -> list[str]:
        return list(self._secrets())

    def set_secret(self, name: str, value: str) -> None:
        if not re.match(r"^[A-Za-z0-9_.-]{1,40}$", name):
            raise ValueError("a secret name is 1-40 letters, digits, _ . -")
        with self.lock:
            d = self._secrets()
            if value:
                d[name] = value
            else:
                d.pop(name, None)
            write_private(self.secrets_path, json.dumps(d))


# ================================================================ actions

RISKY = re.compile(r"\b(send|e-?mail|message|text|whatsapp|dm|reply|post|tweet|publish|delete|remove|erase|wipe|format|"
                   r"empty|trash|buy|purchase|order|pay|checkout|transfer|donate|subscribe|book|uninstall|shut\s?down|"
                   r"restart|reboot|kill|sudo|rm|install|execute|download|upload|share|terminal|shell|curl|wget|chmod|password|"
                   r"credentials?|ssh|grant|disable|sign\s?out|log\s?out)\b", re.I)


def action_prompt(act: dict, text: str, dynamic: bool) -> str | None:
    """The question to ask before an action runs, or None when it may just run."""
    c = act.get("confirm")
    if isinstance(c, str) and c:
        return c[:200]
    if act["type"] == "http":
        return f"Send a {str(act.get('method', 'POST')).upper()} request to {text[:120]}?"
    if act["type"] == "run" and (c is True or RISKY.search(text) or dynamic):
        return f"Run: “{text[:140]}”?"
    if c is True:
        return "Run this action?"
    return None


# ================================================================ the engine

class Engine:
    """Owns the widgets at runtime: samples sources, renders frames, runs actions, keeps positions."""

    def __init__(self, emit, store: Store | None = None, ctx: src.Context | None = None, *, threads: int = 4,
                 clock=time.time, sync: bool = False, open_url=None) -> None:
        self.emit = emit
        self.store = store or Store()
        self.clock, self.sync = clock, sync
        self.open_url = open_url or (lambda u: webbrowser.open(u))
        self.ctx = ctx or src.Context()
        self.ctx.secrets, self.ctx.secret_names = self.store.secret, self.store.secret_names
        self.pool = None if sync else ThreadPoolExecutor(max_workers=threads, thread_name_prefix="widget")
        self.cache: dict[tuple, dict] = {}     # source key -> {data, next, busy}
        self.frames: dict[str, str] = {}       # widget id -> hash of the last frame sent
        self.pending: dict[str, dict] = {}     # confirm token -> what to do on yes
        self.asked: set[tuple] = set()         # (widget id, host) already asked about
        self.stop_flag = threading.Event()
        self.thread: threading.Thread | None = None
        self.lock = threading.RLock()

    # ---- lifecycle
    def start(self) -> None:
        if self.thread:
            return
        self.thread = threading.Thread(target=self._loop, daemon=True, name="widgets")
        self.thread.start()

    def stop(self) -> None:
        self.stop_flag.set()
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)

    def _loop(self) -> None:
        self.announce()
        while not self.stop_flag.wait(0.5):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001  (never let the widget loop die)
                self.emit("widget_error", {"id": "", "error": f"{e.__class__.__name__}: {e}"[:200]})

    # ---- listing
    def summary(self) -> list[dict]:
        out = []
        for i, w in enumerate(self.store.widgets.values()):
            spec = w.spec
            g = self.store.geometry(w, i)
            out.append({"id": w.id, "name": (spec or {}).get("name", w.id), "kind": (spec or {}).get("kind", "spec"),
                        "description": (spec or {}).get("description", ""), "layer": (spec or {}).get("layer", "bottom"),
                        "visible": self.store.visible(w.id) and not w.broken, "broken": w.broken, "errors": w.errors[:6],
                        "draggable": (spec or {}).get("draggable", True), "resizable": (spec or {}).get("resizable", True),
                        "min_w": (spec or {}).get("size", {}).get("min_w", 100), "min_h": (spec or {}).get("size", {}).get("min_h", 60),
                        "accent": (spec or {}).get("style", {}).get("accent", "cyan"), **g})
        return out

    def announce(self) -> None:
        self.emit("widgets", {"widgets": self.summary(), "templates": sorted(TEMPLATES)})
        self.frames.clear()   # a UI that just (re)started needs every picture again
        self.tick()

    # ---- sampling
    def _key(self, w: Widget, name: str, s: dict) -> tuple:
        params = json.dumps(s, sort_keys=True)
        return (s["type"], params, w.id if s["type"] == "http_json" else "")

    def _approved(self, wid: str) -> set[str]:
        return set(self.store.st(wid).get("approved", []))

    def _do_sample(self, key: tuple, w: Widget, s: dict) -> None:
        ctx = copy_ctx(self.ctx, self._approved(w.id))
        try:
            res = src.sample(s["type"], s, ctx)
        except src.NeedsApproval as e:
            res = {"ok": False, "error": f"waiting for your approval to read {e.host}"}
            self._ask_host(w, e.host, e.secret)
        with self.lock:
            entry = self.cache.setdefault(key, {})
            old = entry.get("data") or {}
            if res.get("ok"):
                entry["data"] = res
            else:   # keep the last good values and say what went wrong
                entry["data"] = {**old, "ok": False, "error": res.get("error", "failed")}
            entry["busy"] = False
            entry["next"] = self.clock() + float(s.get("every", 5))

    def _ask_host(self, w: Widget, host: str, secret: bool = False) -> None:
        if (w.id, host) in self.asked:
            return
        self.asked.add((w.id, host))
        token = f"c{time.time_ns()}"
        self.pending[token] = {"op": "approve_host", "id": w.id, "host": host}
        self.emit("widget_confirm", {"token": token, "id": w.id, "kind": "host",
                                     "prompt": (f"Let the widget “{(w.spec or {}).get('name', w.id)}” send your saved secret to {host}?"
                                                if secret else
                                                f"Let the widget “{(w.spec or {}).get('name', w.id)}” read {host} on your network?")})

    def tick(self) -> None:
        """One pass: sample what is due, render every visible widget, send what changed."""
        now = self.clock()
        if self.store.changed():
            self.store.reload()
            self.announce_list_only()
        live = [w for w in self.store.widgets.values() if not w.broken and self.store.visible(w.id)]
        due: list[tuple] = []
        for w in live:
            for name, s in w.spec["sources"].items():
                key = self._key(w, name, s)
                with self.lock:
                    e = self.cache.setdefault(key, {})
                    if e.get("busy") or now < e.get("next", 0):
                        continue
                    e["busy"] = True
                due.append((key, w, s))
        for key, w, s in due:
            if self.pool and s["type"] in ("http_json", "calendar", "media", "system"):
                self.pool.submit(self._do_sample, key, w, s)
            else:
                self._do_sample(key, w, s)
        for w in live:
            self._push(w)
        # forget cache entries nobody reads any more (a hidden or deleted widget)
        wanted = {self._key(w, n, s) for w in live for n, s in w.spec["sources"].items()}
        with self.lock:
            for k in [k for k in self.cache if k not in wanted and not self.cache[k].get("busy")]:
                del self.cache[k]

    def data_for(self, w: Widget) -> dict:
        with self.lock:
            return {n: (self.cache.get(self._key(w, n, s), {}).get("data") or {"ok": False, "loading": True})
                    for n, s in w.spec["sources"].items()}

    def _push(self, w: Widget, force: bool = False) -> None:
        vars_ = {**w.spec.get("vars", {}), **self.store.st(w.id).get("vars", {})}
        data = self.data_for(w)
        if w.spec["kind"] == "spec":
            frame = render_frame(w.spec, data, vars_)
            h = hashlib.sha1(json.dumps(frame, sort_keys=True, default=str).encode()).hexdigest()
            if force or self.frames.get(w.id) != h:
                self.frames[w.id] = h
                self.emit("widget_frame", {"id": w.id, "frame": frame})
        else:
            payload = {"data": data, "vars": vars_}
            h = hashlib.sha1((w.qml + json.dumps(payload, sort_keys=True, default=str)).encode()).hexdigest()
            if force or self.frames.get(w.id) != h:
                if self.frames.get(w.id + ":qml") != hashlib.sha1(w.qml.encode()).hexdigest() or force:
                    self.frames[w.id + ":qml"] = hashlib.sha1(w.qml.encode()).hexdigest()
                    self.emit("widget_qml", {"id": w.id, "source": w.qml, "style": dict(w.spec["style"])})
                self.frames[w.id] = h
                self.emit("widget_data", {"id": w.id, **payload})

    def announce_list_only(self) -> None:
        self.emit("widgets", {"widgets": self.summary(), "templates": sorted(TEMPLATES)})

    # ---- commands from the UI
    def handle(self, o: dict) -> None:
        cmd = str(o.get("cmd", ""))
        wid = str(o.get("id", ""))
        try:
            if cmd == "widget_list":
                self.announce()
            elif cmd == "widget_reload":
                self.store.reload()
                self.announce()
            elif cmd in ("widget_show", "widget_hide", "widget_toggle"):
                self.set_visible(wid, {"widget_show": True, "widget_hide": False}.get(cmd, None))
            elif cmd == "widget_move":
                self.move(wid, o.get("x"), o.get("y"), o.get("screen"))
            elif cmd == "widget_resize":
                self.resize(wid, o.get("w"), o.get("h"))
            elif cmd == "widget_action":
                self.action(wid, str(o.get("action", "")), o.get("args") if isinstance(o.get("args"), dict) else {})
            elif cmd == "widget_answer":
                self.answer(str(o.get("token", "")), o.get("ok") is True)
            elif cmd == "widget_delete":
                self.ask_delete(wid)
            elif cmd == "widget_create":
                self.create(o)
            elif cmd == "widget_secret":
                self.store.set_secret(str(o.get("name", "")), str(o.get("value", "")))
                self.emit("say", "Saved")
        except Exception as e:  # noqa: BLE001
            self.emit("widget_error", {"id": wid, "error": f"{e.__class__.__name__}: {e}"[:200]})

    def _get(self, wid: str) -> Widget | None:
        w = self.store.widgets.get(wid)
        if not w:
            self.emit("widget_error", {"id": wid, "error": f"no widget called {wid!r}"})
        return w

    def set_visible(self, wid: str, on: bool | None) -> None:
        w = self._get(wid)
        if not w:
            return
        if w.broken and on is not False:
            self.emit("widget_error", {"id": wid, "error": "this widget has errors: " + "; ".join(w.errors[:2])})
            return
        cur = self.store.visible(wid)
        self.store.st(wid)["visible"] = (not cur) if on is None else on
        self.store.save_state()
        self.announce_list_only()
        if self.store.visible(wid):
            self.frames.pop(wid, None)
            self.frames.pop(wid + ":qml", None)
            self.tick()

    def move(self, wid: str, x, y, screen=None) -> None:
        w = self._get(wid)
        if not w:
            return
        st = self.store.st(wid)
        st["x"], st["y"] = int(_num(x, -20000, 40000, 0)), int(_num(y, -20000, 40000, 0))
        if isinstance(screen, str):
            st["screen"] = screen[:80]
        self.store.save_state()
        self.announce_list_only()

    def resize(self, wid: str, w_, h_) -> None:
        w = self._get(wid)
        if not w or not w.spec:
            return
        sz = w.spec["size"]
        st = self.store.st(wid)
        st["w"] = int(_num(w_, sz["min_w"], 4000, sz["w"]))
        st["h"] = int(_num(h_, sz["min_h"], 4000, sz["h"]))
        self.store.save_state()
        self.announce_list_only()

    def create(self, o: dict, quiet: bool = False) -> None:
        raw = o.get("spec")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError as e:
                self.emit("widget_error", {"id": "", "error": f"that is not valid JSON: {e}"})
                return
        if raw is None and o.get("template") in TEMPLATES:
            raw = copy.deepcopy(TEMPLATES[o["template"]])
            if o.get("id"):
                raw["id"] = str(o["id"])
            elif raw["id"] in self.store.widgets:   # a second clock gets its own id
                n = 2
                while f"{raw['id']}-{n}" in self.store.widgets:
                    n += 1
                raw["id"] = f"{raw['id']}-{n}"
        if not isinstance(raw, dict):
            self.emit("widget_error", {"id": "", "error": "give \"spec\" (a widget spec) or \"template\" (one of: "
                                                          + ", ".join(sorted(TEMPLATES)) + ")"})
            return
        replacing = raw.get("id") in self.store.widgets and bool(o.get("replace"))
        if raw.get("id") in self.store.widgets and not o.get("replace"):
            self.emit("widget_error", {"id": raw.get("id", ""), "error": "a widget with that id exists (use \"replace\": true)"})
            return
        wid, errs = self.store.save_spec(raw, o.get("qml") if isinstance(o.get("qml"), str) else None)
        if errs:
            self.emit("widget_error", {"id": str(raw.get("id", "")), "error": "; ".join(errs[:4])})
            return
        self.store.st(wid)["visible"] = True
        if replacing:
            self.store.st(wid).pop("approved", None)  # a replaced widget starts with no approved hosts
        self.store.save_state()
        self.frames.pop(wid, None)
        self.announce()
        if not quiet:
            self.emit("say", f"Added the {self.store.widgets[wid].spec['name']} widget")

    # ---- deleting and asking
    def ask_delete(self, wid: str) -> None:
        w = self._get(wid)
        if not w:
            return
        token = f"c{time.time_ns()}"
        name = (w.spec or {}).get("name", wid)
        self.pending[token] = {"op": "delete", "id": wid}
        self.emit("widget_confirm", {"token": token, "id": wid, "kind": "delete",
                                     "prompt": f"Delete the widget “{name}”? This cannot be undone."})

    def answer(self, token: str, ok: bool) -> None:
        p = self.pending.pop(token, None)
        if not p:
            return
        if not ok:
            self.emit("widget_confirm", {"token": token, "id": p.get("id", ""), "kind": "closed", "prompt": ""})
            return
        op = p["op"]
        if op == "delete":
            self.frames.pop(p["id"], None)
            if self.store.delete(p["id"]):
                self.announce()
                self.emit("say", "Widget deleted")
        elif op == "approve_host":
            st = self.store.st(p["id"])
            st["approved"] = sorted(set(st.get("approved", [])) | {p["host"]})
            self.store.save_state()
            with self.lock:
                for k in self.cache:
                    self.cache[k]["next"] = 0
            self.tick()
        elif op == "action":
            self._execute(p["id"], p["act"], p["text"], p["args"], depth=0)
        self.emit("widget_confirm", {"token": token, "id": p.get("id", ""), "kind": "closed", "prompt": ""})

    # ---- actions
    def _dynamic(self, w: Widget, act: dict) -> bool:
        """Does the action's text depend on data the user did not write (args, a web response, calendar, notes)?"""
        names = set()
        for k in ("text", "url", "body", "value"):
            v = act.get(k)
            if isinstance(v, str) and "{{" in v:
                names |= ex.references(v)
        kinds = {n: s["type"] for n, s in w.spec["sources"].items()}
        return "args" in names or any(kinds.get(n) in ("http_json", "calendar", "notes") for n in names)

    def _scope(self, w: Widget, args: dict) -> dict:
        vars_ = {**w.spec.get("vars", {}), **self.store.st(w.id).get("vars", {})}
        return _scope(w.spec, self.data_for(w), vars_, {"args": args})

    def action(self, wid: str, name: str, args: dict, _depth: int = 0) -> None:
        w = self._get(wid)
        if not w or not w.spec or name not in w.spec["actions"] or _depth > 4:
            if w and w.spec and name not in w.spec["actions"]:
                self.emit("widget_error", {"id": wid, "error": f"no action called {name!r}"})
            return
        act = w.spec["actions"][name]
        sc = self._scope(w, args)
        main = act.get("text") or act.get("url") or ""
        text = ex.render_text(main, sc)[:1000] if isinstance(main, str) else ""
        prompt = action_prompt(act, text, self._dynamic(w, act))
        if prompt:
            token = f"c{time.time_ns()}"
            self.pending[token] = {"op": "action", "id": wid, "act": act, "text": text, "args": args}
            self.emit("widget_confirm", {"token": token, "id": wid, "kind": "action", "prompt": prompt})
            return
        self._execute(wid, act, text, args, _depth)

    def _execute(self, wid: str, act: dict, text: str, args: dict, depth: int) -> None:
        w = self.store.widgets.get(wid)
        if not w or not w.spec:
            return
        t = act["type"]
        sc = self._scope(w, args)
        if t == "run":
            self.emit("widget_run", {"id": wid, "text": text})
        elif t == "open_url":
            if re.match(r"^https?://", text):
                self.open_url(text)
            else:
                self.emit("widget_error", {"id": wid, "error": "open_url only opens http(s) addresses"})
        elif t == "timer":
            secs = act.get("seconds")
            secs = ex.render_value(secs, sc) if isinstance(secs, str) else secs
            n = ex._num(secs)
            if not n or n <= 0:
                self.emit("widget_error", {"id": wid, "error": "the timer needs a number of seconds"})
                return
            self.emit("widget_run", {"id": wid, "text": f"set a timer for {int(n)} seconds"
                                                         + (f" called {ex.render_text(act['label'], sc)[:40]}" if act.get("label") else "")})
        elif t == "note":
            self.emit("widget_run", {"id": wid, "text": "note that " + text})
        elif t in ("set", "toggle"):
            st = self.store.st(wid).setdefault("vars", {})
            if t == "toggle":
                cur = st.get(act["var"], w.spec.get("vars", {}).get(act["var"], False))
                st[act["var"]] = not ex.truthy(cur)
            else:
                v = act.get("value")
                st[act["var"]] = ex.render_value(v, sc) if isinstance(v, str) else v
            self.store.save_state()
            self._push(w)
        elif t == "refresh":
            with self.lock:
                for n, s in w.spec["sources"].items():
                    self.cache.setdefault(self._key(w, n, s), {})["next"] = 0
            self.tick()
        elif t == "hide":
            self.set_visible(wid, False)
        elif t == "sequence":
            for step in act.get("steps", []):
                self.action(wid, step, args, depth + 1)
        elif t == "http":
            ctx = copy_ctx(self.ctx, self._approved(wid))
            body = ex.render_text(act["body"], sc).encode() if act.get("body") else None
            try:
                src.fetch(text, method=str(act.get("method", "POST")).upper(), headers=ctx.headers(act.get("headers") or {}),
                          body=body, approved=ctx.approved_hosts, opener=self.ctx.opener,
                          has_secret=src.uses_secret(act.get("headers")))
                self.emit("say", "Done")
            except src.NeedsApproval as e:
                self._ask_host(w, e.host, e.secret)
            except Exception as e:  # noqa: BLE001
                self.emit("widget_error", {"id": wid, "error": src._scrub(f"{e.__class__.__name__}: {e}", ctx)})

    # ---- voice and text commands ("hide the clock widget")
    def find(self, query: str) -> tuple[Widget | None, str]:
        q = re.sub(r"\b(?:my|the|a|an|widget|widgets)\b", " ", query.lower())
        q = re.sub(r"[^a-z0-9]+", " ", q).strip()
        ws = list(self.store.widgets.values())
        norm = lambda s: re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()  # noqa: E731
        for test in (lambda w: norm(w.id) == q or norm((w.spec or {}).get("name", "")) == q,
                     lambda w: q and (norm(w.id).startswith(q) or norm((w.spec or {}).get("name", "")).startswith(q)),
                     lambda w: q and (q in norm(w.id) or q in norm((w.spec or {}).get("name", "")))):
            hits = [w for w in ws if test(w)]
            if len(hits) == 1:
                return hits[0], ""
            if len(hits) > 1:
                return None, "Which one: " + ", ".join((h.spec or {}).get("name", h.id) for h in hits[:4]) + "?"
        return None, f"I don't have a widget called {query.strip()!r}" if q else "Which widget?"

    def voice(self, op: str, query: str, confirm=None) -> str:
        """Run a spoken/typed widget command and return what to say. `confirm(prompt) -> bool` asks the user."""
        if op in ("hide_all", "show_all"):   # the shell keeps this switch (ui.widgetLayerVisible, the orb menu's sixth bead)
            on = op == "show_all"
            self.emit("widget_layer", {"visible": on})
            return "Widgets are back on the desktop" if on else "Widgets hidden. Say \"show widgets\" to bring them back"
        if op == "list":
            names = [(w.spec or {}).get("name", w.id) for w in self.store.widgets.values()]
            return ("Your widgets: " + ", ".join(names)) if names else "You have no widgets yet. Say \"add a clock widget\"."
        if op == "add":
            key = re.sub(r"[^a-z]+", "-", query.lower()).strip("-")
            tpl = next((k for k in TEMPLATES if k == key or k.replace("-", "") == key.replace("-", "")
                        or TEMPLATES[k]["name"].lower() == query.lower().strip()), None)
            if not tpl:
                return "Widgets I can add: " + ", ".join(sorted(TEMPLATES))
            self.create({"template": tpl}, quiet=True)
            return f"Added the {TEMPLATES[tpl]['name']} widget"
        w, why = self.find(query)
        if not w:
            return why
        name = (w.spec or {}).get("name", w.id)
        if op in ("show", "hide", "toggle"):
            self.set_visible(w.id, {"show": True, "hide": False}.get(op))
            return {"show": f"Showing {name}", "hide": f"Hid {name}"}.get(op, f"Toggled {name}")
        if op == "delete":
            if confirm is None or not confirm(f"Delete the widget “{name}”? This cannot be undone."):
                return "Kept it"
            if self.store.delete(w.id):
                self.announce()
                return f"Deleted {name}"
        return "Not sure what to do with that widget"


def copy_ctx(ctx: src.Context, approved: set[str]) -> src.Context:
    c = copy.copy(ctx)
    c.approved_hosts = approved
    return c


# ---------------------------------------------------------------- quick-command patterns

_WORD = r"(?:my |the |a |an )?"
_Q = [
    # all of them at once, the orb menu's sixth bead said aloud (the daemon only tells the shell: widget_layer)
    (re.compile(r"^(?:hide|close|dismiss|put away)\s+(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?(?:desktop\s+)?widgets$"), "hide_all", 0),
    (re.compile(r"^(?:show|unhide|bring back|display)\s+(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?(?:desktop\s+)?widgets(?:\s+again)?$"), "show_all", 0),
    (re.compile(r"^(?:list|show|what are|what)\s+(?:all\s+)?(?:my\s+)?widgets(?:\s+do i have)?$"), "list", 0),
    (re.compile(r"^what widgets do i have$"), "list", 0),
    (re.compile(r"^(?:add|create|make|new|put up)\s+" + _WORD + r"(.+?)\s+widget$"), "add", 1),
    (re.compile(r"^(?:add|create|make)\s+(?:a\s+)?(?:new\s+)?widget\s+(?:called|named|for)\s+(.+)$"), "add", 1),
    (re.compile(r"^(?:show|open|bring up|display|unhide)\s+" + _WORD + r"(.+?)\s+widget$"), "show", 1),
    (re.compile(r"^(?:hide|close|dismiss|remove from (?:the )?desktop)\s+" + _WORD + r"(.+?)\s+widget$"), "hide", 1),
    (re.compile(r"^(?:delete|remove|get rid of)\s+" + _WORD + r"(.+?)\s+widget$"), "delete", 1),
]


def match_quick(text: str) -> tuple[str, dict] | None:
    """('label', {"op":..., "q":...}) when the text is a widget command, else None. Needs the word "widget"."""
    low = re.sub(r"^(?:(?:hey|ok|okay)\s+)?nimbus[, ]+", "", text.strip().lower()).rstrip(".!? ")
    if "widget" not in low:
        return None
    for rx, op, grp in _Q:
        m = rx.match(low)
        if m:
            q = m.group(grp) if grp else ""
            return {"list": "My widgets", "add": "Add widget", "show": "Show widget", "hide": "Hide widget",
                    "delete": "Delete widget", "hide_all": "Hide widgets", "show_all": "Show widgets"}[op], {"op": op, "q": q.strip()}
    return None


_ENGINE: Engine | None = None


def engine() -> Engine | None:
    return _ENGINE


def install(emit) -> Engine:
    """Create and start the process-wide engine (the daemon calls this once)."""
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = Engine(emit, Store(), src.Context())
        _ENGINE.start()
    return _ENGINE
