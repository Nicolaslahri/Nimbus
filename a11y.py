"""Accessibility-tree grounding for native apps.

snapshot() walks the focused window's accessibility tree (AT-SPI on Linux, UI Automation on Windows) and returns a
short numbered list of actionable elements, so the model can say "ui_click 12" instead of guessing pixels.
It returns None whenever there is no usable tree (Electron without accessibility, games, missing libraries) and the
caller falls back to screenshot coordinates. Nothing here ever raises into the caller.

Boxes are in layout points (the compositor's logical coordinates), the same space as Hands.move().

The tree reader is separated from the pure flatten() step, which takes plain nested dicts:
    {"role": str, "name": str, "value": str, "box": [x, y, w, h], "focused": bool, "enabled": bool,
     "showing": bool, "children": [...]}
"""
from __future__ import annotations

import sys
import threading
import time

CACHE_SECONDS = 0.3
MAX_DEPTH = 40
MAX_VISIT = 4000  # nodes looked at per snapshot; a hard stop for huge trees

# Roles worth showing to the model. Everything else is a container (collapsed) or decoration (dropped).
ACTIONABLE = {
    "button", "link", "menu item", "text field", "checkbox", "tab", "list item",
    "radio button", "combo box", "toggle button", "slider", "spin button", "tree item", "search field",
}

# Role names (AT-SPI, UIA, lowercased) -> our short vocabulary.
ROLE_MAP = {
    "push button": "button", "button": "button", "splitbutton": "button", "split button": "button",
    "link": "link", "hyperlink": "link",
    "menu item": "menu item", "menuitem": "menu item", "check menu item": "menu item", "radio menu item": "menu item",
    "text": "text field", "entry": "text field", "edit": "text field", "password text": "text field",
    "text field": "text field", "document text": "text field", "terminal": "text field",
    "search field": "search field", "search box": "search field",
    "check box": "checkbox", "checkbox": "checkbox",
    "page tab": "tab", "tab item": "tab", "tabitem": "tab", "tab": "tab",
    "list item": "list item", "listitem": "list item", "table cell": "list item", "dataitem": "list item",
    "radio button": "radio button", "radiobutton": "radio button",
    "combo box": "combo box", "combobox": "combo box",
    "toggle button": "toggle button",
    "slider": "slider", "spin button": "spin button", "spinner": "spin button",
    "tree item": "tree item", "treeitem": "tree item",
}

_cache: dict = {"key": None, "at": 0.0, "snap": None}
_lock = threading.Lock()


def _norm_role(role: str) -> str:
    r = str(role or "").strip().lower().replace("_", " ").replace("-", " ")
    r = r.replace("atspi role ", "").replace("controltype.", "")
    return ROLE_MAP.get(r, ROLE_MAP.get(r.replace(" ", ""), r))


def flatten(root: dict | None, max_elems: int = 120, origin: tuple = (0, 0), clip: tuple | None = None) -> list[dict]:
    """Walk a plain nested-dict tree and return numbered actionable elements.

    Kept: actionable roles that are showing, enabled-or-not (reported), have a box inside `clip` (x, y, w, h in
    layout points, normally the window). Dropped: invisible, offscreen, zero-size, and unnamed controls without a
    value (text fields and checkboxes are kept unnamed). Containers pass through (their children are visited).
    `origin` is added to every box (for toolkits that report window-relative coordinates). Numbering is 1.. in
    tree order, so it is stable between snapshots of the same window."""
    out: list[dict] = []
    if not root:
        return out
    seen = 0
    stack = [(root, 0)]
    # iterative depth-first, children pushed reversed so tree order is preserved
    while stack and len(out) < max_elems and seen < MAX_VISIT:
        node, depth = stack.pop()
        seen += 1
        if not isinstance(node, dict) or depth > MAX_DEPTH:
            continue
        if node.get("showing") is False:
            continue  # an invisible node hides its whole subtree
        role = _norm_role(node.get("role", ""))
        box = node.get("box")
        if role in ACTIONABLE and box and len(box) == 4:
            x, y, w, h = (float(v) for v in box)
            x, y = x + origin[0], y + origin[1]
            name = " ".join(str(node.get("name") or "").split())[:80]
            value = " ".join(str(node.get("value") or "").split())[:80]
            if w > 0 and h > 0 and (name or value or role in ("text field", "search field", "checkbox")):
                if _inside(x, y, w, h, clip):
                    out.append({"n": len(out) + 1, "role": role, "name": name, "value": value,
                                "box": [round(x), round(y), round(w), round(h)],
                                "focused": bool(node.get("focused")), "enabled": node.get("enabled", True) is not False})
        kids = node.get("children") or []
        for k in reversed(kids):
            stack.append((k, depth + 1))
    return out


def _inside(x: float, y: float, w: float, h: float, clip: tuple | None) -> bool:
    if not clip:
        return True
    cx, cy, cw, ch = clip
    return x + w > cx and y + h > cy and x < cx + cw and y < cy + ch


def click_point(el: dict) -> tuple[int, int]:
    """Centre of an element's box, in layout points."""
    x, y, w, h = el["box"]
    return round(x + w / 2), round(y + h / 2)


def format_lines(snap: dict | None) -> list[str]:
    """Lines for the model, the same shape as the browser's: 12 button “Save”."""
    if not snap:
        return []
    return [f"{e['n']} {e['role']} “{e['name']}”" + (f" value=“{e['value']}”" if e.get("value") else "") +
            (" (focused)" if e.get("focused") else "") + ("" if e.get("enabled", True) else " (disabled)")
            for e in snap.get("elements", [])]


def snapshot(window: dict | None = None, max_elems: int = 120, force: bool = False) -> dict | None:
    """{app, title, elements:[...]} for the focused window, or None when there is no tree.

    `window` is the compositor's record ({app, title, lat:[x,y], lsize:[w,h]}); it is used to pick the right
    frame and to place window-relative coordinates. Cached for 300 ms (force=True skips the cache)."""
    try:
        key = (window or {}).get("id"), (window or {}).get("title"), max_elems
        now = time.time()
        with _lock:
            if not force and _cache["key"] == key and now - _cache["at"] < CACHE_SECONDS:
                return _cache["snap"]
        snap = _backend_snapshot(window, max_elems)
        with _lock:
            _cache.update(key=key, at=time.time(), snap=snap)
        return snap
    except Exception:  # noqa: BLE001 - grounding is a bonus; never break the task
        return None


def _backend_snapshot(window: dict | None, max_elems: int) -> dict | None:
    if sys.platform.startswith("win"):
        raw = _read_uia(window)
    else:
        raw = _read_atspi(window)
    if not raw:
        return None
    tree, origin, clip = raw
    els = flatten(tree, max_elems, origin, clip)
    if not els:
        return None  # a tree with nothing to press (an Electron app that never turned a11y on) is no better than pixels
    return {"app": (window or {}).get("app") or tree.get("name", ""),
            "title": (window or {}).get("title") or tree.get("name", ""), "elements": els}


# ------------------------------------------------------------------ Linux: AT-SPI

def _import_atspi():
    import gi  # lazy: not installed everywhere
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    return Atspi


def _read_atspi(window: dict | None):
    try:
        Atspi = _import_atspi()
    except Exception:  # noqa: BLE001
        return None
    desktop = Atspi.get_desktop(0)
    title = ((window or {}).get("title") or "").strip().lower()
    app = ((window or {}).get("app") or "").strip().lower()
    frame = None
    best = -1
    for i in range(desktop.get_child_count()):
        a = desktop.get_child_at_index(i)
        if a is None:
            continue
        aname = (a.get_name() or "").lower()
        for j in range(a.get_child_count()):
            f = a.get_child_at_index(j)
            if f is None:
                continue
            try:
                states = f.get_state_set()
                active = states.contains(Atspi.StateType.ACTIVE)
            except Exception:  # noqa: BLE001
                continue
            fname = (f.get_name() or "").strip().lower()
            score = (4 if active else 0) + (3 if title and fname and (fname == title or title.startswith(fname)) else 0) \
                + (1 if app and aname and (app in aname or aname in app) else 0)
            if active or score >= 3:
                if score > best:
                    best, frame = score, f
    if frame is None or best < 3:
        return None
    ext = frame.get_extents(Atspi.CoordType.SCREEN)
    lat = (window or {}).get("lat") or [0, 0]
    lsize = (window or {}).get("lsize") or [ext.width, ext.height]
    # Wayland-native toolkits (GTK4) report window-relative coordinates: the frame then sits at 0,0.
    origin = (0, 0)
    if ext.x == 0 and ext.y == 0 and (lat[0] or lat[1]):
        origin = (lat[0], lat[1])
    clip = (lat[0], lat[1], lsize[0], lsize[1]) if window and window.get("lat") else None
    budget = [MAX_VISIT]
    return _atspi_node(Atspi, frame, 0, budget), origin, clip


def _atspi_node(Atspi, acc, depth: int, budget: list) -> dict:
    budget[0] -= 1
    node: dict = {"role": "", "name": "", "children": []}
    try:
        st = acc.get_state_set()
        node["showing"] = st.contains(Atspi.StateType.SHOWING) and st.contains(Atspi.StateType.VISIBLE)
        node["enabled"] = st.contains(Atspi.StateType.ENABLED) or st.contains(Atspi.StateType.SENSITIVE)
        node["focused"] = st.contains(Atspi.StateType.FOCUSED)
        node["role"] = acc.get_role_name() or ""
        node["name"] = acc.get_name() or ""
        if not node["showing"]:
            return node
        if _norm_role(node["role"]) in ACTIONABLE:
            e = acc.get_extents(Atspi.CoordType.SCREEN)
            node["box"] = [e.x, e.y, e.width, e.height]
            try:
                ti = acc.get_text_iface()
                if ti is not None:
                    node["value"] = Atspi.Text.get_text(ti, 0, min(Atspi.Text.get_character_count(ti), 80))
            except Exception:  # noqa: BLE001
                pass
        if depth < MAX_DEPTH:
            for i in range(acc.get_child_count()):
                if budget[0] <= 0:
                    break
                c = acc.get_child_at_index(i)
                if c is not None:
                    node["children"].append(_atspi_node(Atspi, c, depth + 1, budget))
    except Exception:  # noqa: BLE001
        pass
    return node


# ------------------------------------------------------------------ Windows: UI Automation

def _read_uia(window: dict | None):
    try:
        import uiautomation as auto  # lazy: optional
    except Exception:  # noqa: BLE001
        return None
    try:
        win = auto.GetForegroundControl()
        win = win.GetTopLevelControl() or win
        budget = [MAX_VISIT]

        def walk(c, depth: int) -> dict:
            budget[0] -= 1
            r = c.BoundingRectangle
            node = {"role": str(c.ControlTypeName or "").replace("Control", ""), "name": c.Name or "",
                    "box": [r.left, r.top, r.width(), r.height()],
                    "showing": not c.IsOffscreen, "enabled": c.IsEnabled,
                    "focused": bool(c.HasKeyboardFocus), "children": []}
            if depth < MAX_DEPTH and node["showing"]:
                for k in c.GetChildren():
                    if budget[0] <= 0:
                        break
                    node["children"].append(walk(k, depth + 1))
            return node

        r = win.BoundingRectangle
        return walk(win, 0), (0, 0), (r.left, r.top, r.width(), r.height())
    except Exception:  # noqa: BLE001
        return None
