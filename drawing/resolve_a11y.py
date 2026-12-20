"""Accessibility anchors: AT-SPI (Linux) and UI Automation (Windows) controls -> boxes in layout points.

The trees are first reduced to plain dicts {role, name, box:[x,y,w,h], states, children}; everything after that is pure
and testable. AT-SPI extents are window-relative, so the Hyprland window origin is added; UIA rectangles are physical
screen pixels, so the monitor's dpr is divided out."""
from __future__ import annotations

import re
import time
from typing import Callable, Iterable

from .geometry import Box, Monitor, monitor_for

MAX_NODES = 1500
INTERACTIVE = {"button", "push button", "toggle button", "check box", "checkbox", "radio button", "menu item",
               "check menu item", "radio menu item", "link", "text", "entry", "password text", "combo box", "list item",
               "page tab", "tab", "tab item", "slider", "spin button", "switch", "tree item", "menu", "edit",
               "hyperlink", "splitbutton", "listitem", "tabitem", "menuitem", "combobox", "checkbox"}
SKIP_STATES = {"invisible", "offscreen", "defunct"}


class Node(dict):
    """A flattened control: id, role, name, box (layout points), states."""

    @property
    def interactive(self) -> bool:
        return str(self.get("role", "")).lower() in INTERACTIVE


def _role(r) -> str:
    return re.sub(r"[_-]+", " ", str(r or "")).strip().lower()


def flatten(tree: dict | None, origin: tuple[float, float] = (0.0, 0.0), screen: str = "", *, relative: bool = True,
            now: Callable[[], float] = time.time, limit: int = MAX_NODES, id_prefix: str = "") -> list[Node]:
    """Depth-first list of visible, non-empty controls. `relative` boxes get `origin` added (AT-SPI window coords);
    absolute ones (UIA, already in layout points) do not."""
    out: list[Node] = []
    ox, oy = origin if relative else (0.0, 0.0)
    stamp = now()

    def walk(n: dict, path: str):
        if len(out) >= limit or not isinstance(n, dict):
            return
        states = {str(s).lower() for s in n.get("states", [])}
        if states & SKIP_STATES:
            return                       # a hidden control hides its children
        bx = n.get("box") or n.get("extents")
        if bx and len(bx) >= 4 and bx[2] > 1 and bx[3] > 1 and bx[0] > -1e5:
            b = Box(bx[0] + ox, bx[1] + oy, bx[2], bx[3], screen, "a11y", stamp)
            name = str(n.get("name") or n.get("text") or "").strip()
            role = _role(n.get("role"))
            if name or role in INTERACTIVE:
                out.append(Node(id=f"{id_prefix}{path}", role=role, name=name, box=b, states=sorted(states)))
        for i, c in enumerate(n.get("children", []) or []):
            walk(c, f"{path}.{i}")

    walk(tree or {}, "0")
    return out


def uia_to_layout(rect: Iterable[float], monitors: list[Monitor]) -> Box:
    """UIA BoundingRectangle [l, t, r, b] in physical px -> layout points on the monitor holding most of it."""
    l, t, r, b = rect
    mon = monitor_for(Box(l, t, r - l, b - t), monitors) or (monitors[0] if monitors else None)
    d = (mon.dpr if mon else 1.0) or 1.0
    return Box(l / d, t / d, (r - l) / d, (b - t) / d, mon.name if mon else "", "a11y")


def atspi_tree(window_title: str = "", pid: int = 0, depth: int = 14) -> dict | None:
    """The accessibility tree of one window through gi.Atspi, or None when AT-SPI is missing. Extents are
    window-relative (Atspi.CoordType.WINDOW), matching `flatten(..., relative=True)`."""
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
    except Exception:  # noqa: BLE001
        return None
    try:
        desk = Atspi.get_desktop(0)
    except Exception:  # noqa: BLE001
        return None
    want = window_title.lower()

    def conv(acc, d: int, budget: list) -> dict | None:
        if d > depth or budget[0] <= 0:
            return None
        budget[0] -= 1
        try:
            comp = acc.get_component_iface()
            ext = comp.get_extents(Atspi.CoordType.WINDOW) if comp else None
            states = acc.get_state_set()
            st = []
            if states:
                if not states.contains(Atspi.StateType.VISIBLE) or not states.contains(Atspi.StateType.SHOWING):
                    st.append("invisible")
            node = {"role": acc.get_role_name(), "name": acc.get_name() or "", "states": st,
                    "box": [ext.x, ext.y, ext.width, ext.height] if ext else None, "children": []}
            for i in range(acc.get_child_count()):
                c = conv(acc.get_child_at_index(i), d + 1, budget)
                if c:
                    node["children"].append(c)
            return node
        except Exception:  # noqa: BLE001
            return None

    for ai in range(desk.get_child_count()):
        app = desk.get_child_at_index(ai)
        try:
            if pid and app.get_process_id() != pid:
                continue
            for wi in range(app.get_child_count()):
                w = app.get_child_at_index(wi)
                if not want or want in (w.get_name() or "").lower():
                    return conv(w, 0, [MAX_NODES])
        except Exception:  # noqa: BLE001
            continue
    return None


class A11yResolver:
    """Look controls up by mark id or by name. `nodes` come from flatten()."""

    def __init__(self, nodes: list[dict] | None):
        self.nodes = list(nodes or [])
        self.by_id = {n["id"]: n for n in self.nodes}

    def box(self, mark_id: str) -> Box | None:
        n = self.by_id.get(mark_id)
        return n["box"] if n else None

    _ROLE_WORDS = re.compile(r"(?:\s+(?:button|icon|key|tab|link|field|box|menu|item|control|toggle|checkbox|option))+$")

    def named(self, text: str) -> list[Box]:
        t = text.lower().strip()
        if not t:
            return []
        found = self._named(t)
        if not found:   # winfix-r5: "the equals button" names the control "Equals": drop the role word the user added
            t2 = self._ROLE_WORDS.sub("", re.sub(r"^(?:the|a|an)\s+", "", t)).strip()
            if t2 and t2 != t:
                found = self._named(t2)
        return found

    def _named(self, t: str) -> list[Box]:
        scored = []
        for i, n in enumerate(self.nodes):
            name = str(n.get("name", "")).lower()
            if name == t:
                s = 3
            elif name.startswith(t):
                s = 2
            elif len(t) > 2 and t in name:
                s = 1
            else:
                continue
            scored.append((-s - (0.5 if n.get("role", "") in INTERACTIVE else 0), i, n["box"]))
        return [b for _, _, b in sorted(scored, key=lambda x: (x[0], x[1]))]

    def elements(self) -> list[Box]:
        return [n["box"] for n in self.nodes]

    def labels(self) -> dict:
        return {n["id"]: n.get("name", "") for n in self.nodes}
