"""Desktop apps: the same FormGraph, built from an accessibility tree.

AT-SPI on Linux, UI Automation on Windows. The tree reader is separated from the pure ``build_form_graph`` step,
which takes plain nested dicts, so everything below the readers is testable without a desktop:

    {"role": str, "name": str, "description": str, "help_text": str, "value": str (read for its length only),
     "is_password": bool | None, "states": [str], "enabled": bool, "showing": bool, "editable": bool,
     "read_only": bool, "checked": bool, "selected": bool, "focused": bool, "labelled_by": str,
     "automation_id": str, "class_name": str, "box": [x, y, w, h], "children": [...]}

Rules that matter:
  * The ONLY password signal is the accessibility "is password" state (UIA IsPassword, AT-SPI password-text role).
    Names, labels and automation ids never set ``input_type='password'``; the classifier may still read the label.
  * Values never enter the graph: only ``has_value`` and a length (zero for password fields).
  * Fills go through the wallet's secure path: ``plan_desktop_fill`` obtains a ticket, and the wallet's native host
    writes with UIA ValuePattern / AT-SPI EditableText. There is no copy-paste route in this module, on purpose.
  * The origin of a desktop app is ``app:<id>``; wallet items must list that exact app id to be filled into it.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.util
import os
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Protocol, Sequence

from checkout.types import FieldRef, FillTicket, FormGraph, Node

__all__ = [
    "build_form_graph", "app_origin", "DesktopObservation", "A11yReader", "AtspiReader", "UiaReader",
    "RepoA11yReader", "DesktopBackend", "SecureWriter", "AtspiExecutor", "UiaExecutor", "DesktopUnsupported",
    "build_with_refs", "discover_backends", "discover_repo_hooks", "observe_desktop", "plan_desktop_fill",
    "DesktopFillPlan", "MAX_NODES", "MAX_DEPTH",
]

MAX_NODES = 600
MAX_DEPTH = 40
NEARBY_CAP = 80
NAME_CAP = 120


def _key(role: str) -> str:
    return re.sub(r"[\s_\-]+", "", (role or "").lower())


_FIELD = {"entry", "edit", "passwordtext", "textbox", "searchbox", "spinbutton", "spinner", "terminal", "textfield",
          "securetextfield", "searchfield", "textarea", "multilinetext"}
_COMBO = {"combobox", "dropdown", "popupbutton"}
_CHOICE = {"checkbox", "radiobutton", "togglebutton", "switch", "menuitemcheckbox", "menuitemradio", "checkmenuitem",
           "radiomenuitem", "tabitem", "pagetab", "radio", "toggle"}
_BUTTON = {"pushbutton", "button", "splitbutton", "defaultbutton", "link", "hyperlink", "menuitem", "buttonmenu"}
_TEXT = {"label", "static", "statictext", "heading", "header", "paragraph", "title", "titlebar", "caption",
         "headeritem", "description", "tooltip", "alert", "notification", "text", "textblock"}
_IMAGE = {"image", "img", "icon", "canvas", "graphic", "figure"}
_WINDOWISH = {"window", "frame", "dialog", "filechooser", "pane", "panel", "group", "document", "documentframe",
              "documentweb", "section", "form", "scrollpane", "viewport", "grouping", "layeredpane", "custom",
              "list", "listbox", "table", "tablecell", "tree", "toolbar", "tabpanel", "tablist", "menu", "menubar",
              "application", "rootpane", "splitpane", "statusbar", "separator", "scrollbar", "slider", "listitem",
              "dataitem", "treeitem"}


def app_origin(app: str) -> str:
    a = re.sub(r"[^a-z0-9._-]+", "-", (app or "").lower().replace(".exe", "")).strip("-._")[:60]
    return f"app:{a or 'unknown'}"


def _clip(s: Any, n: int = NAME_CAP) -> str:
    return " ".join(str(s or "").split())[:n]


def _slug(s: str, n: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:n]


def _flag(d: Mapping[str, Any], key: str, state: str, default: Optional[bool] = None) -> Optional[bool]:
    if d.get(key) is not None:
        return bool(d[key])
    st = {str(x).lower().replace("_", "-") for x in d.get("states") or ()}
    if state in st:
        return True
    return default


def _is_password(d: Mapping[str, Any], role_key: str) -> bool:
    """The a11y is-password state, nothing else. A role that IS 'password text' (AT-SPI) counts as the state."""
    if d.get("is_password") is True or d.get("IsPassword") is True:
        return True
    return role_key == "passwordtext"


class _Ctx:
    def __init__(self, app_id: str, win: str, platform: str, pw_signal: bool) -> None:
        self.origin = app_id
        self.win = win
        self.platform = platform
        self.pw_signal = pw_signal
        self.nodes: list[Node] = []
        self.refs: dict[str, Any] = {}
        self.visited = 0


def build_form_graph(tree: Optional[Mapping[str, Any]], *, app: str = "", title: str = "", platform: str = "",
                     lang: str = "", password_signal: bool = True, window_id: str = "w0",
                     now: Optional[float] = None) -> FormGraph:
    """Pure: nested a11y dict -> FormGraph(source='a11y'). ``password_signal=False`` says the reader could not
    report is-password at all (so no field is ever marked password and every field is tagged ``pw_signal=none``)."""
    return build_with_refs(tree, app=app, title=title, platform=platform, lang=lang, password_signal=password_signal,
                           window_id=window_id, now=now)[0]


def build_with_refs(tree: Optional[Mapping[str, Any]], *, app: str = "", title: str = "", platform: str = "",
                    lang: str = "", password_signal: bool = True, window_id: str = "w0",
                    now: Optional[float] = None) -> tuple[FormGraph, dict[str, Any]]:
    """Like ``build_form_graph`` but also returns ``{nid: ref}`` for nodes whose tree dict carried a ``_ref`` (the live
    accessible object). Refs stay on this side of the engine boundary: they are never put in the graph."""
    ctx = _Ctx(app_origin(app), window_id, (platform or "").lower(), password_signal)
    if tree:
        _walk(tree, ctx, path="", depth=0, prev_text="", parent_name="")
    t = _clip(title or (tree or {}).get("name", ""), NAME_CAP)
    g = FormGraph(url_origin=ctx.origin, url_path="/" + _slug(t), title=t, lang=lang, nodes=tuple(ctx.nodes),
                  frames=(ctx.origin,), captured_at=time.time() if now is None else now, source="a11y")
    return g, ctx.refs


def _walk(d: Mapping[str, Any], ctx: _Ctx, path: str, depth: int, prev_text: str, parent_name: str) -> str:
    """Emit nodes for ``d`` and its subtree. Returns the last static text seen (for 'nearby' of later siblings)."""
    if depth > MAX_DEPTH or ctx.visited >= MAX_NODES:
        return prev_text
    ctx.visited += 1
    role = str(d.get("role") or d.get("control_type") or "")
    rk = _key(role)
    name = _clip(d.get("name"))
    kids = list(d.get("children") or ())
    showing = _flag(d, "showing", "showing")
    visible_state = _flag(d, "visible", "visible")
    offscreen = d.get("offscreen")
    vis = not (showing is False or visible_state is False or offscreen is True)
    enabled = _flag(d, "enabled", "enabled", True)
    emitted_text = prev_text

    # AT-SPI 'text' is an (editable) text widget; UIA 'Text' is static text
    editable_text = ctx.platform in ("atspi", "linux") and rk == "text" and d.get("editable", True) is not False
    is_field = rk in _FIELD or editable_text or (rk in _COMBO and (_flag(d, "editable", "editable", False)))
    nid = f"a11y:{ctx.win}/{path or '0'}:{rk or 'node'}:" + hashlib.sha1(
        (str(d.get('automation_id') or '') + '|' + name + '|' + role).encode()).hexdigest()[:6]

    if d.get("_ref") is not None:
        ctx.refs[nid] = d["_ref"]
    if is_field:
        pw = _is_password(d, rk) if ctx.pw_signal else False
        raw_val = d.get("value")
        has_value = bool(raw_val) if raw_val is not None else bool(d.get("has_value"))
        vlen = 0 if pw else (len(str(raw_val)) if raw_val is not None else int(d.get("value_len") or 0))
        itype = "password" if pw else ("number" if rk in ("spinbutton", "spinner") else
                                       "search" if rk in ("searchbox", "searchfield") else "text")
        label = _clip(d.get("labelled_by")) or name
        attrs = [("a11y_role", role[:40])]
        if d.get("automation_id"):
            attrs.append(("automation_id", _clip(d["automation_id"], 60)))
        if d.get("class_name"):
            attrs.append(("class", _clip(d["class_name"], 60)))
        if not ctx.pw_signal:
            attrs.append(("pw_signal", "none"))
        ctx.nodes.append(Node(
            nid=nid, kind="field", frame_path=ctx.win, role="textbox", tag="input" if rk != "textarea" else
            "textarea", input_type=itype, name="", ident=_clip(d.get("automation_id"), 60), label=label,
            placeholder=_clip(d.get("help_text"), 80), aria=name, title=_clip(d.get("description"), 80),
            nearby=_clip(prev_text, NEARBY_CAP), readonly=bool(_flag(d, "read_only", "read-only", False)),
            disabled=enabled is False, visible=vis, frame_origin=ctx.origin,
            rect=_box(d.get("box")), has_value=has_value, value_len=min(vlen, 500), attrs=tuple(attrs)))
        return emitted_text
    if rk in _COMBO:
        opts = tuple(_clip(c.get("name"), 60) for c in kids if _key(str(c.get("role", ""))) in
                     ("listitem", "menuitem", "option", "comboboxitem", "dataitem") and c.get("name"))[:50]
        ctx.nodes.append(Node(
            nid=nid, kind="field", frame_path=ctx.win, role="combobox", tag="select", input_type="select",
            ident=_clip(d.get("automation_id"), 60), label=_clip(d.get("labelled_by")) or name, aria=name,
            title=_clip(d.get("description"), 80), nearby=_clip(prev_text, NEARBY_CAP),
            disabled=enabled is False, visible=vis, frame_origin=ctx.origin, options=opts,
            readonly=bool(_flag(d, "read_only", "read-only", False)), has_value=bool(d.get("value")),
            rect=_box(d.get("box")), attrs=(("a11y_role", role[:40]),)))
        return emitted_text
    if rk in _CHOICE:
        itype = "radio" if "radio" in rk else "checkbox"
        ctx.nodes.append(Node(
            nid=nid, kind="choice", frame_path=ctx.win, role=("radio" if itype == "radio" else "checkbox"),
            tag="input", input_type=itype, label=name, aria=name, text=name, nearby=_clip(prev_text, NEARBY_CAP),
            disabled=enabled is False, visible=vis, frame_origin=ctx.origin,
            checked=bool(_flag(d, "checked", "checked", False)), selected=bool(_flag(d, "selected", "selected", False)),
            rect=_box(d.get("box")), ident=_clip(d.get("automation_id"), 60), attrs=(("a11y_role", role[:40]),)))
        return emitted_text
    if rk in _BUTTON:
        ctx.nodes.append(Node(
            nid=nid, kind="button", frame_path=ctx.win, role="link" if rk in ("link", "hyperlink") else "button",
            tag="button", text=name, aria=name, title=_clip(d.get("description"), 80), disabled=enabled is False,
            visible=vis, frame_origin=ctx.origin, rect=_box(d.get("box")), ident=_clip(d.get("automation_id"), 60),
            attrs=(("a11y_role", role[:40]),)))
        return emitted_text
    if rk in _IMAGE:
        if name or d.get("description"):
            ctx.nodes.append(Node(nid=nid, kind="text", frame_path=ctx.win, role="img", tag="img", aria=name,
                                  title=_clip(d.get("description"), 80), visible=vis, frame_origin=ctx.origin,
                                  rect=_box(d.get("box")), ident=_clip(d.get("automation_id"), 60)))
        return emitted_text
    if rk in _TEXT and not (rk == "text" and editable_text):
        txt = name
        if txt:
            ctx.nodes.append(Node(nid=nid, kind="text", frame_path=ctx.win, role="heading" if rk in (
                "heading", "header") else "text", tag="span", text=_clip(txt), visible=vis,
                frame_origin=ctx.origin, rect=_box(d.get("box"))))
            emitted_text = _clip(txt, NEARBY_CAP)
    # containers (and unknown roles) just recurse; a group's own name is the best 'nearby' for its children
    group_name = name if rk in _WINDOWISH and name else parent_name
    for i, c in enumerate(kids):
        if ctx.visited >= MAX_NODES:
            break
        emitted_text = _walk(c, ctx, f"{path}/{i}" if path else str(i), depth + 1, emitted_text or group_name,
                             group_name)
    return emitted_text


def _box(b: Any) -> tuple[float, float, float, float]:
    try:
        x, y, w, h = (float(v) for v in list(b)[:4])
        return (x, y, w, h)
    except (TypeError, ValueError):
        return (0.0, 0.0, 0.0, 0.0)


# --------------------------------------------------------------------------------------------------------------
# readers


class A11yReader(Protocol):
    platform: str
    password_signal: bool

    def available(self) -> bool: ...

    def read(self, window: Optional[Mapping[str, Any]] = None) -> Optional[Mapping[str, Any]]: ...


@dataclass(frozen=True)
class DesktopObservation:
    graph: FormGraph
    backend: str
    password_signal: bool
    warnings: tuple[str, ...] = ()
    refs: Any = field(default_factory=dict, compare=False, repr=False)


class AtspiReader:
    """AT-SPI via gi.repository.Atspi. Reads roles, names, states and value LENGTHS only (never text content)."""

    platform = "atspi"
    password_signal = True

    def __init__(self, atspi: Any = None) -> None:
        self._atspi = atspi
        self.app = ""
        self.title = ""

    def _lib(self) -> Any:
        if self._atspi is not None:
            return self._atspi
        try:
            import gi  # type: ignore
            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi  # type: ignore
            self._atspi = Atspi
        except Exception:
            self._atspi = False
        return self._atspi

    def available(self) -> bool:
        return bool(self._lib()) and sys.platform.startswith("linux")

    def read(self, window: Optional[Mapping[str, Any]] = None) -> Optional[Mapping[str, Any]]:
        A = self._lib()
        if not A:
            return None
        try:
            desktop = A.get_desktop(0)
            want_app = str((window or {}).get("app", "")).lower()
            best = None
            for i in range(desktop.get_child_count()):
                app = desktop.get_child_at_index(i)
                aname = (app.get_name() or "") if app else ""
                if want_app and want_app not in aname.lower():
                    continue
                for j in range(app.get_child_count()):
                    w = app.get_child_at_index(j)
                    if w is None:
                        continue
                    if self._state(w, "ACTIVE"):
                        best = (aname, w)
                        break
                if best:
                    break
            if not best:
                return None
            self.app, root = best[0], best[1]
            self.title = root.get_name() or ""
            budget = [MAX_NODES * 3]
            return self._node(root, 0, budget)
        except Exception:
            return None

    def _state(self, acc: Any, name: str) -> bool:
        A = self._lib()
        try:
            return bool(acc.get_state_set().contains(getattr(A.StateType, name)))
        except Exception:
            return False

    def _node(self, acc: Any, depth: int, budget: list) -> dict[str, Any]:
        A = self._lib()
        budget[0] -= 1
        role = ""
        try:
            role = acc.get_role_name() or ""
        except Exception:
            pass
        d: dict[str, Any] = {"_ref": acc, "role": role, "name": acc.get_name() or "",
                             "description": acc.get_description() or "",
                             "enabled": self._state(acc, "ENABLED") or self._state(acc, "SENSITIVE"),
                             "showing": self._state(acc, "SHOWING"), "editable": self._state(acc, "EDITABLE"),
                             "checked": self._state(acc, "CHECKED"), "selected": self._state(acc, "SELECTED"),
                             "focused": self._state(acc, "FOCUSED"), "read_only": False}
        d["is_password"] = (role == "password text")
        if d["editable"] or role in ("text", "entry", "password text"):
            try:
                n = A.Text.get_character_count(acc.get_text_iface() if hasattr(acc, "get_text_iface") else acc)
                d["value_len"] = int(n)
                d["has_value"] = n > 0
            except Exception:
                pass
        try:
            rels = acc.get_relation_set()
            for r in rels or ():
                if r.get_relation_type() == A.RelationType.LABELLED_BY and r.get_n_targets():
                    d["labelled_by"] = r.get_target(0).get_name() or ""
        except Exception:
            pass
        try:
            ext = acc.get_component_iface().get_extents(A.CoordType.SCREEN)
            d["box"] = [ext.x, ext.y, ext.width, ext.height]
        except Exception:
            pass
        kids = []
        if depth < MAX_DEPTH:
            try:
                for i in range(acc.get_child_count()):
                    if budget[0] <= 0:
                        break
                    c = acc.get_child_at_index(i)
                    if c is not None:
                        kids.append(self._node(c, depth + 1, budget))
            except Exception:
                pass
        d["children"] = kids
        return d


class UiaReader:
    """Windows UI Automation through the ``uiautomation`` package. Reads IsPassword, roles, names, value lengths."""

    platform = "uia"
    password_signal = True

    def __init__(self, auto: Any = None) -> None:
        self._auto = auto
        self.app = ""
        self.title = ""

    def _lib(self) -> Any:
        if self._auto is None:
            try:
                import uiautomation  # type: ignore
                self._auto = uiautomation
            except Exception:
                self._auto = False
        return self._auto

    def available(self) -> bool:
        return bool(self._lib()) and sys.platform == "win32"

    def read(self, window: Optional[Mapping[str, Any]] = None) -> Optional[Mapping[str, Any]]:
        auto = self._lib()
        if not auto:
            return None
        try:
            root = auto.GetForegroundControl()
            self.title = getattr(root, "Name", "") or ""
            hooks = discover_repo_hooks()
            ws = hooks.get("winsys")
            try:
                hwnd = getattr(root, "NativeWindowHandle", 0)
                self.app = os.path.basename(ws.window_exe(hwnd)) if ws and hwnd else ""
            except Exception:
                self.app = ""
            self.app = self.app or getattr(root, "ClassName", "") or ""
            return self._node(root, 0, [MAX_NODES * 3])
        except Exception:
            return None

    def _node(self, el: Any, depth: int, budget: list) -> dict[str, Any]:
        budget[0] -= 1
        d: dict[str, Any] = {"_ref": el, "role": getattr(el, "ControlTypeName", "").replace("Control", ""),
                             "name": getattr(el, "Name", "") or "", "automation_id": getattr(el, "AutomationId", ""),
                             "class_name": getattr(el, "ClassName", ""), "help_text": getattr(el, "HelpText", ""),
                             "enabled": bool(getattr(el, "IsEnabled", True)),
                             "offscreen": bool(getattr(el, "IsOffscreen", False)),
                             "is_password": bool(getattr(el, "IsPassword", False))}
        try:
            r = el.BoundingRectangle
            d["box"] = [r.left, r.top, r.width(), r.height()]
        except Exception:
            pass
        rk = _key(d["role"])
        if rk in _FIELD or rk in _COMBO:
            try:
                vp = el.GetValuePattern()
                d["read_only"] = bool(getattr(vp, "IsReadOnly", False))
                v = vp.Value if not d["is_password"] else ""
                d["value_len"] = len(v or "")  # length only; the string is dropped on the next line
                d["has_value"] = bool(v)
                del v
            except Exception:
                pass
        if rk in _CHOICE:
            try:
                st = el.GetTogglePattern().ToggleState
                d["checked"] = int(st) == 1
            except Exception:
                pass
        kids = []
        if depth < MAX_DEPTH:
            try:
                for c in el.GetChildren():
                    if budget[0] <= 0:
                        break
                    kids.append(self._node(c, depth + 1, budget))
            except Exception:
                pass
        d["children"] = kids
        return d


class RepoA11yReader:
    """Wraps the repo's own a11y grounding module (sky-a11y-grounding: ``a11y._read_atspi`` / ``_read_uia``) when it
    is importable. Its nodes carry no is-password state, so ``password_signal`` is False and no field is ever
    marked password through this reader."""

    password_signal = False

    def __init__(self, module: Any = None) -> None:
        self._mod = module if module is not None else discover_repo_hooks().get("a11y")
        self.platform = "uia" if sys.platform == "win32" else "atspi"
        self.app = ""
        self.title = ""

    def available(self) -> bool:
        return self._mod is not None and callable(getattr(self._mod, "_read_atspi", None) or getattr(
            self._mod, "_read_uia", None))

    def read(self, window: Optional[Mapping[str, Any]] = None) -> Optional[Mapping[str, Any]]:
        fn = getattr(self._mod, "_read_uia" if sys.platform == "win32" else "_read_atspi", None)
        if not callable(fn):
            return None
        try:
            return fn(dict(window) if window else None)
        except Exception:
            return None


_HOOK_CACHE: dict[str, Any] = {}


def discover_repo_hooks(refresh: bool = False) -> dict[str, Any]:
    """Find existing repo modules at runtime (winsys.py, win_uia.py, a11y.py). Missing ones map to None; importing
    never raises. The repo root is the parent of the ``checkout`` package."""
    if _HOOK_CACHE and not refresh:
        return dict(_HOOK_CACHE)
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    out: dict[str, Any] = {}
    added = False
    if root not in sys.path:
        sys.path.append(root)
        added = True
    try:
        for name in ("winsys", "win_uia", "a11y"):
            mod = None
            try:
                if importlib.util.find_spec(name) is not None:
                    mod = importlib.import_module(name)
            except Exception:
                mod = None
            out[name] = mod
    finally:
        if added:
            try:
                sys.path.remove(root)
            except ValueError:
                pass
    _HOOK_CACHE.clear()
    _HOOK_CACHE.update(out)
    return dict(out)


def discover_backends(platform: Optional[str] = None) -> list[A11yReader]:
    """Readers usable here, best first: native readers that report is-password, then the repo's a11y module."""
    plat = platform or sys.platform
    cands: list[Any] = []
    if plat.startswith("linux"):
        cands.append(AtspiReader())
    if plat == "win32":
        cands.append(UiaReader())
    cands.append(RepoA11yReader())
    out = []
    for c in cands:
        try:
            if c.available():
                out.append(c)
        except Exception:
            continue
    return out


def observe_desktop(window: Optional[Mapping[str, Any]] = None, readers: Optional[Sequence[Any]] = None,
                    lang: str = "") -> Optional[DesktopObservation]:
    """Read the focused window and return its FormGraph, or None when no usable tree exists (Electron without
    accessibility, games). The caller then falls back to screenshots; handoffs still apply to whatever is seen."""
    warnings: list[str] = []
    for r in (readers if readers is not None else discover_backends()):
        tree = r.read(window)
        if not tree:
            warnings.append(f"{type(r).__name__}:empty")
            continue
        if not r.password_signal:
            warnings.append("no_is_password_signal")
        g, refs = build_with_refs(tree, app=getattr(r, "app", "") or str((window or {}).get("app", "")),
                                  title=getattr(r, "title", "") or str((window or {}).get("title", "")),
                                  platform=r.platform, lang=lang, password_signal=r.password_signal)
        return DesktopObservation(g, type(r).__name__, r.password_signal, tuple(warnings), refs)
    return None


# --------------------------------------------------------------------------------------------------------------
# fills: wallet secure path only


@dataclass(frozen=True)
class DesktopFillPlan:
    ok: bool
    reason: str = ""
    ticket: Optional[FillTicket] = None
    nid: str = ""
    app_origin: str = ""
    method: str = ""  # how the wallet's native host writes: uia_value_pattern | atspi_editable_text


def plan_desktop_fill(wallet: Any, handle: str, role: str, node: Node, graph: FormGraph,
                      platform: str = "") -> DesktopFillPlan:
    """Ask the wallet for a fill ticket for ``node``. Returns a plan the native host executes; this module never
    holds the value and has no other way to put text in a field. Refuses: hidden / disabled / read-only targets,
    a password role into anything that is not a11y-password (and the reverse), CVV (secure input only)."""
    from checkout.wallet_bridge import FillRole, normalize_role  # local: keeps import graph acyclic
    if node.kind != "field":
        return DesktopFillPlan(False, "not_a_field")
    if not node.visible:
        return DesktopFillPlan(False, "hidden_field")
    if node.disabled or node.readonly:
        return DesktopFillPlan(False, "field_not_writable")
    r = normalize_role(role)
    if r is None:
        return DesktopFillPlan(False, "unknown_role")
    if r == FillRole.CC_CSC:
        return DesktopFillPlan(False, "cvv_secure_input_only")
    pw_field = node.input_type == "password"
    if r == FillRole.PASSWORD and not pw_field:
        return DesktopFillPlan(False, "password_signal_missing")
    if pw_field and r != FillRole.PASSWORD:
        return DesktopFillPlan(False, "password_field_for_non_password_role")
    origin = graph.url_origin
    if not origin.startswith("app:"):
        return DesktopFillPlan(False, "not_a_desktop_origin")
    if not wallet.authorise_origin(handle, origin, ""):
        return DesktopFillPlan(False, "origin_not_authorised", app_origin=origin)
    ticket = wallet.request_fill(handle, r.value, FieldRef(nid=node.nid, frame_path=node.frame_path, frame_origin=""))
    if not getattr(ticket, "ok", False):
        return DesktopFillPlan(False, getattr(ticket, "reason", "") or "wallet_refused", app_origin=origin)
    plat = platform or ("uia" if sys.platform == "win32" else "atspi")
    return DesktopFillPlan(True, "", ticket, node.nid, origin,
                           "uia_value_pattern" if plat == "uia" else "atspi_editable_text")


# --------------------------------------------------------------------------------------------------------------
# PageDriver backend (used by checkout/drivers.py::DesktopDriver)


class DesktopUnsupported(RuntimeError):
    pass


class SecureWriter(Protocol):
    """Implemented by the wallet's native host: writes the secret for ``nonce`` into ``ref`` through UIA ValuePattern
    or AT-SPI EditableText, re-checking the app identity first. The checkout engine never sees what it writes."""

    def write(self, nonce: str, ref: Any, origin: str) -> bool: ...


class AtspiExecutor:
    """Click and non-secret text through AT-SPI. Needs a live desktop; unit-tested only with fakes."""

    def __init__(self, atspi: Any = None) -> None:
        self._a = atspi if atspi is not None else AtspiReader()._lib()

    def click(self, ref: Any) -> None:
        if not self._a or not self._a.Action.do_action(ref, 0):
            raise DesktopUnsupported("accessible has no default action")

    def set_text(self, ref: Any, text: str) -> None:
        if not self._a or not self._a.EditableText.set_text_contents(ref, text):
            raise DesktopUnsupported("accessible is not editable")


class UiaExecutor:
    def click(self, ref: Any) -> None:
        for name in ("Invoke", "Click"):
            fn = getattr(ref, name, None)
            if callable(fn):
                fn()
                return
        try:
            ref.GetInvokePattern().Invoke()
        except Exception as e:
            raise DesktopUnsupported("control cannot be invoked") from e

    def set_text(self, ref: Any, text: str) -> None:
        try:
            ref.GetValuePattern().SetValue(text)
        except Exception as e:
            raise DesktopUnsupported("control has no value pattern") from e


class DesktopBackend:
    """observe() -> FormGraph, perform(Action). Everything an action can do to a native window is decided here:

      * fill_wallet: ticket nonce (``action.text``) handed to ``secure_writer``; password roles only into a11y
        password fields; hidden / disabled / read-only targets refused; CVV never (secure input only)
      * fill_intent: non-secret text only, never into a password field, never via copy-paste
      * click / choose: through the executor; ``wait`` / ``scroll_into_view`` / ``handoff`` / ``stop_confirm``: no-ops
    """

    def __init__(self, readers: Optional[Sequence[Any]] = None, executor: Any = None,
                 secure_writer: Optional[SecureWriter] = None, window: Optional[Mapping[str, Any]] = None) -> None:
        self.readers = readers
        self.executor = executor
        self.secure_writer = secure_writer
        self.window = window
        self.last: Optional[DesktopObservation] = None
        self._sleep = time.sleep

    def observe(self) -> FormGraph:
        obs = observe_desktop(self.window, self.readers)
        if obs is None:
            raise DesktopUnsupported("no accessibility tree for the focused window")
        self.last = obs
        return obs.graph

    def _target(self, action: Any) -> tuple[Node, Any]:
        if self.last is None:
            raise DesktopUnsupported("observe() before perform()")
        node = self.last.graph.node(action.nid)
        if node is None:
            raise DesktopUnsupported("unknown node")
        if not node.visible or node.disabled:
            raise DesktopUnsupported("target hidden or disabled")
        ref = (self.last.refs or {}).get(action.nid)
        if ref is None:
            raise DesktopUnsupported("no live handle for node")
        return node, ref

    def perform(self, action: Any) -> None:
        op = action.op
        if op in ("wait", "scroll_into_view", "handoff", "stop_confirm"):
            return
        node, ref = self._target(action)
        if op in ("click", "choose"):
            if self.executor is None:
                raise DesktopUnsupported("no executor")
            self.executor.click(ref)
        elif op == "fill_intent":
            if node.kind != "field" or node.readonly or node.input_type == "password":
                raise DesktopUnsupported("fill_intent refused for this field")
            if self.executor is None:
                raise DesktopUnsupported("no executor")
            self.executor.set_text(ref, action.text)
        elif op == "fill_wallet":
            from checkout.wallet_bridge import FillRole, normalize_role  # local import: keep graph acyclic
            r = normalize_role(action.role)
            if r is None or r == FillRole.CC_CSC:
                raise DesktopUnsupported("role not fillable here")
            if node.kind != "field" or node.readonly:
                raise DesktopUnsupported("not a writable field")
            if (r == FillRole.PASSWORD) != (node.input_type == "password"):
                raise DesktopUnsupported("password role and a11y is-password state disagree")
            if self.secure_writer is None or not action.text:
                raise DesktopUnsupported("no secure writer / ticket")
            if not self.secure_writer.write(action.text, ref, self.last.graph.url_origin if self.last else ""):
                raise DesktopUnsupported("secure writer refused")
        else:
            raise DesktopUnsupported(f"unsupported op {op}")

    def settle(self) -> None:
        self._sleep(0.3)


def default_backend() -> DesktopBackend:
    """Backend with the readers discoverable on this machine and the executor for this platform."""
    ex: Any = None
    if sys.platform.startswith("linux") and AtspiReader().available():
        ex = AtspiExecutor()
    elif sys.platform == "win32":
        ex = UiaExecutor()
    return DesktopBackend(executor=ex)
