"""Voice click: numbered badges on every clickable thing, and a mouse grid, all local instant commands (no model).

  show numbers [here | in this app | on screen]   badges from the accessibility tree; "click 12", "double 12", "right 12"
  show grid                                        a numbered 3x3 grid on every monitor; say a number to drill into that
                                                   cell, "undo" to go back a level, "click" to click the middle of the
                                                   current cell. When a cell is small enough the next number clicks it.
  hide numbers / hide grid / cancel                clears the overlay

Badges are drawn with the existing overlay renderer (the "draw" event: shell/Annotation.qml on Linux, windows/overlay.qml
on Windows), marked "passthrough" so the drawings never swallow the click. If the accessibility tree has nothing to
number (a game, a canvas, an app without AT-SPI/UIA support) "show numbers" falls back to the grid.

The maths (numbering, reading order, grid cells, drill-down) is plain functions and small classes with no OS calls, so
it is tested without a desktop. The OS adapters (monitors(), collect_elements(), click_at()) are the only parts that
touch AT-SPI / UI Automation / hyprctl / SendInput; macOS has none and says so.
"""
from __future__ import annotations

import itertools
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"

MAX_BADGES = 150          # past this a screen of numbers is noise: the first 150 in reading order are kept
SHOW_SECONDS = 120        # the overlay (and the number mode) lapses by itself after this long
GRID_COLS = GRID_ROWS = 3
GRID_MIN = 80             # a cell no bigger than this in both directions is clicked instead of divided again
ROW_BAND = 30             # elements within this many pixels of height read as one row
BADGE_W, BADGE_H = 30, 24  # approximate size of a badge, used to keep neighbours from covering each other
MIN_SIDE = 6              # elements thinner than this are not clickable targets

BADGE_COLOR = "#83e4fa"      # the bloom's cyan: a dark disc edged in it, the number in white (shell/draw/DrawText.qml "badge")
GRID_COLOR = "#7bdfff"


# ================================================================ geometry and numbering (pure)

@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def contains(self, px: float, py: float) -> bool:
        return self.x <= px < self.x + self.w and self.y <= py < self.y + self.h

    def intersects(self, o: "Rect") -> bool:
        return self.x < o.x + o.w and o.x < self.x + self.w and self.y < o.y + o.h and o.y < self.y + self.h


@dataclass(frozen=True)
class Monitor:
    name: str
    rect: Rect


@dataclass
class Element:
    name: str
    role: str
    rect: Rect
    n: int = 0
    monitor: str = ""


_ONES = {"zero": 0, "oh": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19, "to": 2, "too": 2, "for": 4, "won": 1}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def parse_number(text: str) -> int | None:
    """"12", "twelve", "twenty one", "one hundred five" -> int (0-999), else None. Speech engines hear "two" as "to"
    and "four" as "for", so those count as numbers (callers only ask while an overlay is up)."""
    t = re.sub(r"[-,]", " ", text.strip().lower())
    t = re.sub(r"\b(?:number|no|num)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    if re.fullmatch(r"\d{1,3}", t):
        return int(t)
    words = [w for w in t.split(" ") if w and w != "and"]
    if not words or len(words) > 5:
        return None
    total, i = 0, 0
    if len(words) >= 2 and words[1] == "hundred" and words[0] in _ONES and _ONES[words[0]] < 10:
        total, i = _ONES[words[0]] * 100, 2
    elif words[0] == "hundred":
        total, i = 100, 1
    rest = words[i:]
    if not rest:
        return total if i else None
    if len(rest) == 1 and rest[0] in _ONES:
        return total + _ONES[rest[0]]
    if len(rest) == 1 and rest[0] in _TENS:
        return total + _TENS[rest[0]]
    if len(rest) == 2 and rest[0] in _TENS and rest[1] in _ONES and 0 < _ONES[rest[1]] < 10:
        return total + _TENS[rest[0]] + _ONES[rest[1]]
    return None


def _close(a: Rect, b: Rect, tol: int = 3) -> bool:
    return abs(a.x - b.x) <= tol and abs(a.y - b.y) <= tol and abs(a.w - b.w) <= tol and abs(a.h - b.h) <= tol


def monitor_of(monitors: list[Monitor], x: float, y: float) -> Monitor | None:
    for m in monitors:
        if m.rect.contains(x, y):
            return m
    return None


def number_elements(raw: list[Element], monitors: list[Monitor], limit: int = MAX_BADGES) -> list[Element]:
    """Elements that can be clicked on one of the monitors, in reading order (rows top to bottom, left to right),
    numbered from 1. Drops what is too thin, what is a duplicate of an element already kept (a list item and the link
    that fills it), and what is off every screen. Each element's rect is clipped to its monitor."""
    kept: list[Element] = []
    for e in raw:
        r = e.rect
        if r.w < MIN_SIDE or r.h < MIN_SIDE:
            continue
        m = monitor_of(monitors, *r.center)
        if m is None:
            continue
        x0, y0 = max(r.x, m.rect.x), max(r.y, m.rect.y)
        x1, y1 = min(r.x + r.w, m.rect.x + m.rect.w), min(r.y + r.h, m.rect.y + m.rect.h)
        clipped = Rect(x0, y0, x1 - x0, y1 - y0)
        if clipped.w < MIN_SIDE or clipped.h < MIN_SIDE or any(_close(clipped, k.rect) for k in kept):
            continue
        kept.append(Element(e.name, e.role, clipped, 0, m.name))
    # reading order: by monitor (left to right as the monitors sit), then row band, then x
    order = {m.name: i for i, m in enumerate(sorted(monitors, key=lambda m: (m.rect.x, m.rect.y)))}
    kept.sort(key=lambda e: (order.get(e.monitor, 99), e.rect.y // ROW_BAND, e.rect.x, e.rect.y))
    kept = kept[:limit]
    for i, e in enumerate(kept, 1):
        e.n = i
    return kept


def badge_positions(elements: list[Element]) -> dict[int, tuple[int, int]]:
    """Where each badge's centre goes: just inside its element's top-left corner, nudged down (then right) so it does
    not sit on a neighbour's badge. Returns {n: (cx, cy)}."""
    placed: list[Rect] = []
    out: dict[int, tuple[int, int]] = {}
    for e in elements:
        r = e.rect
        bw, bh = min(BADGE_W, r.w), min(BADGE_H, r.h)
        x, y = r.x, r.y
        for step in range(8):
            cand = Rect(x, y, bw, bh)
            if not any(cand.intersects(p) for p in placed):
                break
            if step % 2 == 0:
                y = min(y + bh, r.y + r.h - bh)
            else:
                x = min(x + bw, r.x + r.w - bw)
        placed.append(Rect(x, y, bw, bh))
        out[e.n] = (x + bw // 2, y + bh // 2)
    return out


# ================================================================ the grid (pure)

def split(rect: Rect, cols: int = GRID_COLS, rows: int = GRID_ROWS) -> list[Rect]:
    """rect cut into cols x rows cells, row by row (cell 1 top-left). The edges are rounded so the cells tile the rect
    exactly, with no gaps and no overlaps."""
    xs = [rect.x + round(i * rect.w / cols) for i in range(cols + 1)]
    ys = [rect.y + round(j * rect.h / rows) for j in range(rows + 1)]
    return [Rect(xs[i], ys[j], xs[i + 1] - xs[i], ys[j + 1] - ys[j]) for j in range(rows) for i in range(cols)]


@dataclass
class Cell:
    n: int
    rect: Rect
    monitor: str


@dataclass
class GridStep:
    kind: str                    # "drill": a smaller grid is showing now; "click": click `point`; "bad": no such number
    point: tuple[int, int] | None = None


class GridState:
    """The mouse grid. Level 0 is every monitor cut in cols x rows, numbered 1.. across the monitors from left to right
    (monitor 1 has 1-9, monitor 2 has 10-18 ...). Each number drills into that cell, which is then cut again and
    numbered 1-9 over just that cell, until it is no bigger than GRID_MIN, when the next number clicks its middle."""

    def __init__(self, monitors: list[Monitor], cols: int = GRID_COLS, rows: int = GRID_ROWS, min_size: int = GRID_MIN):
        self.monitors = sorted(monitors, key=lambda m: (m.rect.x, m.rect.y))
        self.cols, self.rows, self.min_size = cols, rows, min_size
        self.stack: list[Cell] = []          # the cells drilled into so far, outermost first

    @property
    def depth(self) -> int:
        return len(self.stack)

    @property
    def region(self) -> Rect | None:
        return self.stack[-1].rect if self.stack else None

    def cells(self) -> list[Cell]:
        if self.stack:
            top = self.stack[-1]
            return [Cell(i, r, top.monitor) for i, r in enumerate(split(top.rect, self.cols, self.rows), 1)]
        out, n = [], 0
        for m in self.monitors:
            for r in split(m.rect, self.cols, self.rows):
                n += 1
                out.append(Cell(n, r, m.name))
        return out

    def choose(self, n: int) -> GridStep:
        cell = next((c for c in self.cells() if c.n == n), None)
        if cell is None:
            return GridStep("bad")
        if cell.rect.w <= self.min_size and cell.rect.h <= self.min_size:
            return GridStep("click", cell.rect.center)
        self.stack.append(cell)
        return GridStep("drill")

    def undo(self) -> bool:
        if not self.stack:
            return False
        self.stack.pop()
        return True

    def center(self) -> tuple[int, int] | None:
        """The middle of the current cell, or None before anything is chosen (there is no one middle of a desktop)."""
        return self.stack[-1].rect.center if self.stack else None


# ================================================================ drawings (pure)

_IDS = itertools.count(1)


def _draw(shape: str, at: tuple[int, int], mon: Monitor, rel: bool, **kw) -> dict:
    """One "draw" event for the overlay. Linux's bar draws in points relative to its monitor (and says which monitor, so
    the others' drawings are not drawn on the wrong screen); Windows' overlay takes desktop pixels and picks the
    monitor itself."""
    x, y = (at[0] - mon.rect.x, at[1] - mon.rect.y) if rel else at
    d = {"shape": shape, "at": [x, y], "seconds": SHOW_SECONDS, "passthrough": True, "id": f"vc{next(_IDS)}"}
    d.update(kw)
    if rel:
        d["monitor"] = mon.name
    return d


def badge_draws(elements: list[Element], monitors: list[Monitor], rel: bool) -> list[dict]:
    pos = badge_positions(elements)
    by = {m.name: m for m in monitors}
    out = []
    for e in elements:
        out.append(_draw("text", pos[e.n], by[e.monitor], rel, text=str(e.n), size=17, box=True, badge=True, color=BADGE_COLOR,
                         align="center"))
    return out


def grid_draws(state: GridState, rel: bool) -> list[dict]:
    mons = {m.name: m for m in state.monitors}
    out = []
    for c in state.cells():
        m = mons[c.monitor]
        out.append(_draw("box", (c.rect.x, c.rect.y), m, rel, size2=[c.rect.w, c.rect.h], color=GRID_COLOR, width=2))
        out.append(_draw("text", c.rect.center, m, rel, text=str(c.n), size=max(14, min(72, c.rect.h // 3)),
                         box=True, badge=True, color=BADGE_COLOR, align="center"))
    return out


# ================================================================ OS adapters (not pure: patched in tests)

def monitors() -> list[Monitor]:
    """The monitors in the same coordinates the pointer is moved in (layout points on Linux, physical pixels on
    Windows)."""
    import desktop
    if WIN:
        return [Monitor(n, Rect(x, y, w, h)) for n, x, y, w, h, _p in desktop._win_monitors()]
    if desktop.SESSION == "hyprland":
        return [Monitor(m["name"], Rect(m["x"], m["y"], round(m["width"] / m.get("scale", 1)),
                                         round(m["height"] / m.get("scale", 1))))
                for m in desktop.hypr("monitors")]
    if desktop.SESSION == "sway":
        import json
        outs = json.loads(subprocess.run(["swaymsg", "-t", "get_outputs"], capture_output=True, text=True,
                                         timeout=4, encoding="utf-8", errors="replace").stdout or "[]")
        return [Monitor(o["name"], Rect(o["rect"]["x"], o["rect"]["y"], o["rect"]["width"], o["rect"]["height"]))
                for o in outs if o.get("active", True)]
    out = subprocess.run(["xrandr", "--query"], capture_output=True, text=True, timeout=4, encoding="utf-8", errors="replace").stdout
    return [Monitor(m.group(1), Rect(int(m.group(4)), int(m.group(5)), int(m.group(2)), int(m.group(3))))
            for m in re.finditer(r"^(\S+) connected (?:primary )?(\d+)x(\d+)\+(\d+)\+(\d+)", out, re.M)]


# Roles worth a number: things a person would click, press, tick, type into or pick from.
ATSPI_ROLES = {"push button", "toggle button", "check box", "radio button", "menu item", "check menu item",
               "radio menu item", "link", "page tab", "list item", "tree item", "combo box", "entry", "text",
               "spin button", "slider", "icon", "table cell", "tool bar button", "menu", "document web"}
UIA_TYPES = {"ButtonControl", "CheckBoxControl", "RadioButtonControl", "HyperlinkControl", "MenuItemControl",
             "TabItemControl", "ListItemControl", "TreeItemControl", "ComboBoxControl", "EditControl",
             "SplitButtonControl", "SliderControl", "SpinnerControl", "HeaderItemControl", "DataItemControl"}


def walk_tree(root, children, info, max_nodes: int = 4000, budget: float = 2.0) -> list[Element]:
    """Depth-first walk of an accessibility tree, any toolkit: children(node) -> iterable of nodes, info(node) ->
    None to skip the node *and its subtree* (hidden), or (role, name, Rect | None, clickable). A bounded walk (node
    count and time), because some apps expose tens of thousands of nodes."""
    out: list[Element] = []
    t0, seen = time.time(), 0
    stack = [root]
    while stack and seen < max_nodes and time.time() - t0 < budget:
        node = stack.pop()
        seen += 1
        try:
            got = info(node)
            if got is None:
                continue
            role, name, rect, clickable = got
            if clickable and rect is not None:
                out.append(Element(name or "", role, rect))
            kids = list(children(node))
        except Exception:  # noqa: BLE001  an app's tree can change under us; skip that node
            continue
        stack.extend(reversed(kids))
    return out


def _atspi_elements(scope: str) -> list[Element]:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    import desktop
    win = desktop.active_window() or {}
    wat = tuple(win.get("at") or (0, 0))
    S = Atspi.StateType
    out: list[Element] = []

    def frames(app):
        for i in range(app.get_child_count()):
            try:
                yield app.get_child_at_index(i)
            except Exception:  # noqa: BLE001
                continue

    def active(fr) -> bool:
        try:
            return fr.get_state_set().contains(S.ACTIVE)
        except Exception:  # noqa: BLE001
            return False

    reg = Atspi.get_desktop(0)
    chosen = []   # frames (top-level windows) to read
    for i in range(reg.get_child_count()):
        app = reg.get_child_at_index(i)
        if app is None:
            continue
        frs = [f for f in frames(app) if f is not None]
        if scope == "screen" or (scope == "app" and any(active(f) for f in frs)):
            chosen += [(app, f) for f in frs]
        elif scope == "window":
            chosen += [(app, f) for f in frs if active(f)]
    for _app, fr in chosen:
        ext = fr.get_component_iface().get_extents(Atspi.CoordType.SCREEN) if fr.get_component_iface() else None
        # Native Wayland clients report window-relative positions (origin 0,0): add the window's own position
        rel = bool(ext and (ext.x, ext.y) == (0, 0) and wat != (0, 0) and active(fr))
        coord = Atspi.CoordType.WINDOW if rel else Atspi.CoordType.SCREEN

        def info(node, coord=coord, rel=rel):
            st = node.get_state_set()
            if not (st.contains(S.SHOWING) and st.contains(S.VISIBLE)):
                return None
            role = node.get_role_name()
            comp = node.get_component_iface()
            rect = None
            if comp is not None:
                e = comp.get_extents(coord)
                rect = Rect(e.x + (wat[0] if rel else 0), e.y + (wat[1] if rel else 0), e.width, e.height)
            return role, node.get_name() or "", rect, role in ATSPI_ROLES and st.contains(S.ENABLED)

        def kids(node):
            for i in range(node.get_child_count()):
                c = node.get_child_at_index(i)
                if c is not None:
                    yield c
        out += walk_tree(fr, kids, info)
    return out


def _uia_elements(scope: str) -> list[Element]:
    import uiautomation as auto
    fg = auto.GetForegroundControl()
    top = fg.GetTopLevelControl() if fg else None
    roots = []
    if scope == "screen":
        roots = list(auto.GetRootControl().GetChildren())
    elif scope == "app" and top is not None:
        roots = [w for w in auto.GetRootControl().GetChildren() if w.ProcessId == top.ProcessId]
    elif top is not None:
        roots = [top]

    def info(c):
        if c.IsOffscreen:
            return None
        r = c.BoundingRectangle
        rect = Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)
        return c.ControlTypeName, c.Name or "", rect, c.ControlTypeName in UIA_TYPES and c.IsEnabled

    out: list[Element] = []
    for w in roots:
        out += walk_tree(w, lambda c: c.GetChildren(), info)
    return out


def collect_elements(scope: str) -> list[Element]:
    """Clickable elements from this OS's accessibility tree for scope "window" (the focused window, "here"), "app" (every
    window of the focused app) or "screen". Raises RuntimeError with a plain reason when there is no tree to read."""
    if MAC:
        raise RuntimeError("Numbers need the accessibility tree, which Nimbus does not read on macOS yet. Try the grid.")
    try:
        return _uia_elements(scope) if WIN else _atspi_elements(scope)
    except ImportError as e:
        raise RuntimeError(("pip install uiautomation" if WIN else "install python3-gi and gir1.2-atspi-2.0")
                           + f" to read the accessibility tree ({e.name})") from e


def click_at(x: int, y: int, button: str = "left", count: int = 1, hover: bool = False) -> None:
    import desktop
    hands = desktop.Hands(dry=False)
    hands.move(x, y)
    if not hover:
        hands.click(button, count)


def _emit_draws(emit, draws: list[dict]) -> None:
    for d in draws:
        emit("draw", d)


# ================================================================ the mode and the commands

@dataclass
class Mode:
    kind: str = ""                                 # "", "numbers", "grid"
    elements: dict[int, Element] = field(default_factory=dict)
    grid: GridState | None = None
    until: float = 0.0
    monitors: list[Monitor] = field(default_factory=list)

    def live(self) -> bool:
        return bool(self.kind) and time.time() < self.until


MODE = Mode()
LOCK = threading.RLock()


def active() -> bool:
    return MODE.live()


def _reset(emit=None) -> None:
    MODE.kind, MODE.elements, MODE.grid, MODE.until = "", {}, None, 0.0
    if emit:
        emit("draw", {"clear": True})


def _rel() -> bool:
    return not WIN


def show_numbers(scope: str, emit) -> str:
    with LOCK:
        mons = monitors()
        try:
            raw = collect_elements(scope)
            err = ""
        except RuntimeError as e:
            raw, err = [], str(e)
        els = number_elements(raw, mons)
        if not els:
            if MAC:
                return err
            msg = (err + " Showing the grid instead.") if err else "Nothing clickable in the accessibility tree. Showing the grid instead."
            return msg.strip() + " " + show_grid(emit, mons)
        emit("draw", {"clear": True})
        MODE.kind, MODE.until, MODE.monitors = "numbers", time.time() + SHOW_SECONDS, mons
        MODE.elements, MODE.grid = {e.n: e for e in els}, None
        _emit_draws(emit, badge_draws(els, mons, _rel()))
        more = f" (first {MAX_BADGES} of more)" if len(raw) > len(els) and len(els) >= MAX_BADGES else ""
        return f"{len(els)} numbers{more}. Say click, double or right with a number."


def show_grid(emit, mons: list[Monitor] | None = None) -> str:
    with LOCK:
        mons = mons or monitors()
        if not mons:
            return "I could not find the screen."
        emit("draw", {"clear": True})
        MODE.kind, MODE.until, MODE.monitors = "grid", time.time() + SHOW_SECONDS, mons
        MODE.elements, MODE.grid = {}, GridState(mons)
        _emit_draws(emit, grid_draws(MODE.grid, _rel()))
        return "Grid up. Say a number to zoom in, undo to go back, click to click."


def _act(point: tuple[int, int], how: str) -> None:
    button, count, hover = {"click": ("left", 1, False), "double": ("left", 2, False), "right": ("right", 1, False),
                            "middle": ("middle", 1, False), "hover": ("left", 1, True)}[how]
    time.sleep(0.12)  # the overlay is cleared first; give the compositor a frame so the click lands on the app
    click_at(point[0], point[1], button, count, hover)


def select(n: int, how: str, emit) -> str:
    """A number was spoken in whichever mode is up."""
    with LOCK:
        if not MODE.live():
            _reset()
            return "Nothing is numbered. Say show numbers or show grid."
        if MODE.kind == "numbers":
            e = MODE.elements.get(n)
            if e is None:
                return f"No number {n}."
            _reset(emit)
            _act(e.rect.center, how)
            return {"click": "Clicked", "double": "Double-clicked", "right": "Right-clicked", "middle": "Middle-clicked",
                    "hover": "Pointing at"}[how] + f" {n}" + (f", {e.name}" if e.name else "")
        g = MODE.grid
        step = g.choose(n)
        if step.kind == "bad":
            return f"No cell {n}."
        if step.kind == "drill" and how == "click":
            emit("draw", {"clear": True})
            _emit_draws(emit, grid_draws(g, _rel()))
            MODE.until = time.time() + SHOW_SECONDS
            return "Zoomed in. Say a number, click, or undo."
        point = step.point or g.center()   # an explicit double/right/middle/hover on a cell acts on its middle
        _reset(emit)
        _act(point, how)
        return {"click": "Clicked", "double": "Double-clicked", "right": "Right-clicked", "middle": "Middle-clicked",
                "hover": "Pointing"}[how]


def click_here(how: str, emit) -> str:
    """"click" (or "double click"...) with the grid zoomed in: the middle of the current cell."""
    with LOCK:
        if MODE.kind != "grid" or not MODE.live() or MODE.grid.center() is None:
            return "Pick a grid cell first."
        point = MODE.grid.center()
        _reset(emit)
        _act(point, how)
        return {"click": "Clicked", "double": "Double-clicked", "right": "Right-clicked", "middle": "Middle-clicked",
                "hover": "Pointing"}[how]


def undo(emit) -> str:
    with LOCK:
        if MODE.kind != "grid" or not MODE.live():
            return "Nothing to undo."
        if not MODE.grid.undo():
            return "Already at the whole screen."
        emit("draw", {"clear": True})
        _emit_draws(emit, grid_draws(MODE.grid, _rel()))
        return "Back one level."


def hide(emit) -> str:
    with LOCK:
        was = MODE.kind
        _reset(emit)
        return "Cleared." if was else "Nothing was showing."


def run(a: dict, emit) -> str:
    what = a["what"]
    if what == "numbers":
        return show_numbers(a.get("scope", "window"), emit)
    if what == "grid":
        return show_grid(emit)
    if what == "select":
        return select(a["n"], a.get("how", "click"), emit)
    if what == "click":
        return click_here(a.get("how", "click"), emit)
    if what == "undo":
        return undo(emit)
    if what == "hide":
        return hide(emit)
    raise ValueError(f"unknown voice click command {what!r}")


# ---------------------------------------------------------------- phrases (registered into quick.RULES)

_HOW = {"click": "click", "double": "double", "double click": "double", "double-click": "double", "right": "right",
        "right click": "right", "right-click": "right", "middle": "middle", "middle click": "middle",
        "hover": "hover", "point": "hover", "hover over": "hover", "point at": "hover", "press": "click",
        "select": "click", "open": "double", "go to": "click", "choose": "click", "pick": "click"}
_SCOPES = {"here": "window", "in this window": "window", "this window": "window", "on this window": "window",
           "in this app": "app", "this app": "app", "for this app": "app", "on this app": "app", "in the app": "app",
           "on screen": "screen", "on the screen": "screen", "everywhere": "screen", "on all windows": "screen",
           "everything": "screen"}

RULES: list[tuple[str, callable]] = []


def _rule(pattern: str):
    def deco(fn):
        RULES.append((pattern, fn))
        return fn
    return deco


@_rule(r"^(?:show|display|put up|turn on|give me|bring up)\s+(?:the\s+)?(?:click\s+)?(?:numbers?|numbered (?:labels|badges)|labels)"
       r"(?:\s+(here|(?:in|on|for)\s+(?:this\s+|the\s+)?(?:window|app|screen)|everywhere|everything|on all windows))?$|^number\s+(?:this|the)\s+(window|app|screen)$")
def _numbers(m):
    s = (m.group(1) or m.group(2) or "here").lower()
    scope = "app" if "app" in s else "screen" if re.search(r"screen|everywhere|everything|all windows", s) else "window"
    return {"do": "voice_click", "what": "numbers", "scope": scope}


@_rule(r"^(?:show|display|put up|turn on|bring up|open)\s+(?:the\s+)?(?:mouse\s+)?grid$|^(?:mouse\s+)?grid$")
def _grid(m):
    return {"do": "voice_click", "what": "grid"}


@_rule(r"^(?:hide|clear|remove|close|turn off|stop showing|get rid of)\s+(?:the\s+)?(?:click\s+)?(?:numbers?|grid|labels|badges|"
       r"mouse grid|number overlay)$|^(?:numbers?|grid) off$|^(?:cancel|escape)$")
def _hide(m):
    return {"do": "voice_click", "what": "hide"} if active() else None


@_rule(r"^(?:(click|double[- ]click|double|right[- ]click|right|middle[- ]click|middle|hover over|hover|point at|point|"
       r"press|select|open|go to|choose|pick)\s+)?(?:(?:number|no\.?)\s+)?([a-z0-9][a-z0-9 -]{0,30})$")
def _pick(m):
    if not active():
        return None
    n = parse_number(m.group(2))
    verb = (m.group(1) or "click").lower()
    if n is None:
        # "click" / "double click" / "right click" with no number: the middle of the zoomed-in grid cell
        bare = (m.group(1) or "") + (" " + m.group(2) if m.group(2) else "")
        how = _HOW.get(re.sub(r"\s+", " ", bare.strip().lower()))
        if how and MODE.kind == "grid" and MODE.grid.center() is not None:
            return {"do": "voice_click", "what": "click", "how": how}
        if m.group(2).lower() in ("click", "double click", "right click") and MODE.kind == "grid":
            return {"do": "voice_click", "what": "click", "how": _HOW[m.group(2).lower()]}
        return None
    return {"do": "voice_click", "what": "select", "n": n, "how": _HOW.get(verb, "click")}


@_rule(r"^(?:undo|go back|back|zoom out|back one|step back|previous)$")
def _undo(m):
    return {"do": "voice_click", "what": "undo"} if active() and MODE.kind == "grid" else None
