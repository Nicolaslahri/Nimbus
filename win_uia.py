"""Windows UI Automation (UIA): the focused window's controls as a short numbered list for the model.

Screenshots alone make the model guess where a button is. UIA gives the real thing: each control's role, name and
bounds, and a way to press it without moving the mouse. The model gets a note like

    12 button "Save" (412,88)      14 edit "File name" = "report.docx" (300,140) focused

and answers {"do":"ui_click","n":12} or {"do":"ui_type","n":14,"text":"..."}.

Design points:
  * One cached FindAll per window (a single COM round trip carrying every property), never a per-control walk.
  * All COM work runs on one worker thread (multithreaded apartment) with a deadline, so a slow app (Electron, a
    huge tree) can never stall a turn; an app that blew the deadline is skipped for a while.
  * Only controls a person can act on are listed, on screen, with a size, capped, in reading order.
  * Passwords are never read. Invoke can block while a dialog is open, so it runs on its own short thread.
  * Nothing here imports comtypes or ctypes.windll on Linux; `available()` is False there.

Not exercised on a real Windows machine yet; tests drive the pure parts and a fake backend.
"""
from __future__ import annotations

import queue
import sys
import threading
import time
from dataclasses import dataclass, field

WIN = sys.platform == "win32"

# UIA control type ids -> a word the model understands. Only these are listed.
ROLES = {
    50000: "button", 50002: "checkbox", 50003: "combobox", 50004: "edit", 50005: "link", 50007: "item",
    50011: "menuitem", 50013: "radio", 50015: "slider", 50016: "spinner", 50019: "tab", 50024: "treeitem",
    50029: "item", 50031: "splitbutton", 50030: "document", 50035: "header",
}
TEXTY = {50004, 50003, 50030}                      # have a value worth showing and typing into
NAMELESS_OK = {50002, 50003, 50004, 50013, 50015, 50016, 50030}  # listed even when they carry no name
# Property ids (UIA_*PropertyId).
P_BOUNDS, P_CTYPE, P_FOCUS, P_NAME, P_ENABLED, P_OFFSCREEN, P_AUTOID, P_PASSWORD = 30001, 30003, 30008, 30005, 30010, 30022, 30011, 30019
P_VALUE, P_TOGGLE, P_SELECTED, P_EXPANDED = 30045, 30086, 30079, 30070
# Pattern ids.
PAT_INVOKE, PAT_VALUE, PAT_TOGGLE, PAT_SELITEM, PAT_EXPAND = 10000, 10002, 10015, 10010, 10005

MAX_NODES = 60
DEADLINE = 0.9          # seconds a snapshot may take before the turn goes on without it
SLOW_SKIP = 120.0       # seconds to leave a window alone after it blew the deadline
TTL = 0.4               # a second ask for the same window this soon reuses the answer
NAME_CAP, VALUE_CAP = 60, 40


@dataclass
class Elem:
    n: int
    role: str
    name: str
    box: tuple[int, int, int, int]            # x, y, w, h in screen pixels
    ctype: int = 0
    enabled: bool = True
    focused: bool = False
    state: str = ""                           # "on" / "off" / "selected" / "expanded" / "collapsed"
    value: str = ""
    auto_id: str = ""
    raw: object = field(default=None, repr=False)   # the COM element, held so a click needs no second search

    @property
    def center(self) -> tuple[int, int]:
        return self.box[0] + self.box[2] // 2, self.box[1] + self.box[3] // 2


@dataclass
class Snapshot:
    hwnd: int
    title: str
    elems: list[Elem]
    ms: int = 0
    at: float = field(default_factory=time.time)
    total: int = 0                            # how many candidates there were before the cap

    def get(self, n) -> Elem | None:
        try:
            n = int(n)
        except (TypeError, ValueError):
            return None
        return next((e for e in self.elems if e.n == n), None)

    def find(self, name: str, role: str = "") -> Elem | None:
        """By name, case-insensitive: exact first, then a substring, then the other way round."""
        q = str(name or "").strip().lower()
        if not q:
            return None
        pool = [e for e in self.elems if not role or e.role == role]
        for test in (lambda s: s == q, lambda s: q in s, lambda s: len(s) > 2 and s in q):
            hit = [e for e in pool if e.name and test(e.name.lower())]
            if hit:
                return next((e for e in hit if e.enabled), hit[0])
        return None


# ---------------------------------------------------------------- pure parts (tested on Linux)

def clean(s, cap: int) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= cap else s[:cap - 1] + "…"


def keep_row(r: dict, win: tuple[int, int, int, int] | None = None) -> bool:
    """Is a raw row worth showing? r: ctype, name, box (l, t, r, b), offscreen."""
    ct = r.get("ctype")
    if ct not in ROLES or r.get("offscreen"):
        return False
    l, t, rr, b = r.get("box", (0, 0, 0, 0))
    if rr - l < 3 or b - t < 3:
        return False
    if not (r.get("name") or "").strip() and ct not in NAMELESS_OK:
        return False
    if win:  # entirely outside the window: scrolled away or a hidden pane
        if rr <= win[0] or l >= win[0] + win[2] or b <= win[1] or t >= win[1] + win[3]:
            return False
    return True


def build(rows: list[dict], win: tuple[int, int, int, int] | None = None, max_nodes: int = MAX_NODES) -> tuple[list[Elem], int]:
    """Raw rows -> numbered elements in reading order (top to bottom in rough lines, then left to right),
    keeping the focused control and the enabled ones first when there are too many. Returns (elements, candidates)."""
    cand = [r for r in rows if keep_row(r, win)]
    total = len(cand)
    if total > max_nodes:
        cand.sort(key=lambda r: (not r.get("focused"), not r.get("enabled", True)))
        cand = cand[:max_nodes]
    cand.sort(key=lambda r: (round(r["box"][1] / 24), r["box"][0]))
    out = []
    for i, r in enumerate(cand, 1):
        l, t, rr, b = r["box"]
        ct = r["ctype"]
        out.append(Elem(n=i, role=ROLES[ct], name=clean(r.get("name"), NAME_CAP), box=(l, t, rr - l, b - t), ctype=ct,
                        enabled=bool(r.get("enabled", True)), focused=bool(r.get("focused")), state=r.get("state", ""),
                        value="" if r.get("password") else clean(r.get("value"), VALUE_CAP),
                        auto_id=clean(r.get("auto_id"), 40), raw=r.get("raw")))
    return out, total


def describe(e: Elem, to_image=None) -> str:
    cx, cy = e.center
    if to_image:
        try:
            cx, cy = to_image(cx, cy)
        except Exception:  # noqa: BLE001
            pass
    s = f"{e.n} {e.role}"
    if e.name:
        s += f" “{e.name}”"
    elif e.auto_id:
        s += f" #{e.auto_id}"
    if e.value:
        s += f" = “{e.value}”"
    s += f" ({int(cx)},{int(cy)})"
    for flag, on in ((e.state, bool(e.state)), ("focused", e.focused), ("disabled", not e.enabled)):
        if on:
            s += f" {flag}"
    return s


def note(snap: Snapshot | None, to_image=None) -> dict | None:
    """What goes into the model's turn. None when there is nothing useful (the screenshot alone then has to do)."""
    if not snap or not snap.elems:
        return None
    out = {"window": snap.title, "controls": [describe(e, to_image) for e in snap.elems],
           "how": "Positions are screenshot pixels (centres). Prefer {\"do\":\"ui_click\",\"n\":N} and "
                  "{\"do\":\"ui_type\",\"n\":N,\"text\":\"...\"} over aiming at pixels: exact, no guessing. "
                  "Numbers are only valid this turn."}
    if snap.total > len(snap.elems):
        out["more"] = f"{snap.total - len(snap.elems)} more controls not listed; scroll or look at the screenshot"
    return out


# ---------------------------------------------------------------- COM backend (Windows only)

class _Backend:
    """comtypes plumbing. Only ever used on the worker thread."""

    def __init__(self) -> None:
        import comtypes
        import comtypes.client
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:  # already initialised on this thread with another model
            pass
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as UIA
        self.UIA = UIA
        self.ui = comtypes.CoCreateInstance(UIA.CUIAutomation._reg_clsid_, interface=UIA.IUIAutomation,
                                            clsctx=comtypes.CLSCTX_INPROC_SERVER)
        cr = self.ui.CreateCacheRequest()
        for pid in (P_BOUNDS, P_CTYPE, P_FOCUS, P_NAME, P_ENABLED, P_OFFSCREEN, P_AUTOID, P_PASSWORD,
                    P_VALUE, P_TOGGLE, P_SELECTED, P_EXPANDED):
            cr.AddProperty(pid)
        cr.TreeScope = UIA.TreeScope_Element
        self.cr = cr
        cond = None   # on screen, and one of the roles we list: the filtering happens inside UIA, not after marshalling
        types = None
        for ct in ROLES:
            c = self.ui.CreatePropertyCondition(P_CTYPE, ct)
            types = c if types is None else self.ui.CreateOrCondition(types, c)
        cond = self.ui.CreateAndCondition(types, self.ui.CreatePropertyCondition(P_OFFSCREEN, False))
        self.cond = cond

    def rows(self, hwnd: int) -> tuple[str, tuple[int, int, int, int] | None, list[dict]]:
        root = self.ui.ElementFromHandle(hwnd)
        title = root.CurrentName or ""
        r = root.CurrentBoundingRectangle
        win = (r.left, r.top, r.right - r.left, r.bottom - r.top)
        arr = root.FindAllBuildCache(self.UIA.TreeScope_Descendants, self.cond, self.cr)
        out = []
        for i in range(arr.Length):
            el = arr.GetElement(i)
            try:
                b = el.CachedBoundingRectangle
                ct = int(el.CachedControlType)
                row = {"ctype": ct, "name": el.CachedName or "", "box": (b.left, b.top, b.right, b.bottom),
                       "offscreen": bool(el.CachedIsOffscreen), "enabled": bool(el.CachedIsEnabled),
                       "focused": bool(el.CachedHasKeyboardFocus), "auto_id": el.CachedAutomationId or "", "raw": el}
                row["password"] = bool(el.GetCachedPropertyValue(P_PASSWORD) is True)
                row["state"] = self._state(el)
                if ct in TEXTY and not row["password"]:
                    v = el.GetCachedPropertyValue(P_VALUE)
                    row["value"] = v if isinstance(v, str) else ""
            except Exception:  # noqa: BLE001  (an element that vanished mid-read)
                continue
            out.append(row)
        return title, win, out

    @staticmethod
    def _state(el) -> str:
        t = el.GetCachedPropertyValue(P_TOGGLE)
        if isinstance(t, int) and not isinstance(t, bool):
            return {0: "off", 1: "on"}.get(t, "")
        s = el.GetCachedPropertyValue(P_SELECTED)
        if s is True:
            return "selected"
        x = el.GetCachedPropertyValue(P_EXPANDED)
        if isinstance(x, int) and not isinstance(x, bool):
            return {0: "collapsed", 1: "expanded"}.get(x, "")
        return ""

    @staticmethod
    def thread_init() -> None:
        """COM must be initialised on every thread that touches a UIA object."""
        import comtypes
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:
            pass

    def pattern(self, el, pid: int, iface):
        return el.GetCurrentPattern(pid).QueryInterface(iface)

    def act(self, el, what: str, text: str = "") -> str:
        """Do `what` ('press' | 'type' | 'focus') on one element, preferring a pattern over the mouse. Returns a status
        word: 'invoked', 'toggled', 'selected', 'expanded', 'set', 'focused', or 'point' when only the mouse will do."""
        U = self.UIA
        if what == "type":
            try:
                if not el.GetCurrentPropertyValue(P_PASSWORD) is True:
                    vp = self.pattern(el, PAT_VALUE, U.IUIAutomationValuePattern)
                    if not vp.CurrentIsReadOnly:
                        vp.SetValue(text)
                        return "set"
            except Exception:  # noqa: BLE001
                pass
            try:
                el.SetFocus()
                return "focused"
            except Exception:  # noqa: BLE001
                return "point"
        if what == "focus":
            try:
                el.SetFocus()
                return "focused"
            except Exception:  # noqa: BLE001
                return "point"
        for pid, iface, call, word in (
                (PAT_INVOKE, U.IUIAutomationInvokePattern, "Invoke", "invoked"),
                (PAT_TOGGLE, U.IUIAutomationTogglePattern, "Toggle", "toggled"),
                (PAT_SELITEM, U.IUIAutomationSelectionItemPattern, "Select", "selected"),
                (PAT_EXPAND, U.IUIAutomationExpandCollapsePattern, "Expand", "expanded")):
            try:
                getattr(self.pattern(el, pid, iface), call)()
                return word
            except Exception:  # noqa: BLE001
                continue
        return "point"


# ---------------------------------------------------------------- worker thread, deadline, caches

class _Worker:
    """One thread owns the COM objects; callers wait on it with a deadline and move on if it is slow."""

    def __init__(self, factory) -> None:
        self.factory = factory
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.be = None
        self.err: str = ""
        threading.Thread(target=self._loop, daemon=True, name="uia").start()

    def _loop(self) -> None:
        try:
            self.be = self.factory()
        except Exception as e:  # noqa: BLE001  (comtypes missing, UIA unavailable)
            self.err = f"{type(e).__name__}: {e}"
        while True:
            fn, box, ev = self.q.get()
            self.busy = True
            try:
                box.append((True, fn(self.be)) if self.be else (False, self.err or "UI Automation unavailable"))
            except Exception as e:  # noqa: BLE001
                box.append((False, f"{type(e).__name__}: {e}"))
            finally:
                self.busy = False
                ev.set()

    def call(self, fn, timeout: float):
        if self.busy:  # still chewing on an earlier slow request: do not queue behind it
            return False, "busy"
        box: list = []
        ev = threading.Event()
        self.q.put((fn, box, ev))
        if not ev.wait(timeout):
            return False, "timeout"
        return box[0]


_lock = threading.Lock()
_worker: _Worker | None = None
_factory = _Backend            # tests replace this with a fake
_slow: dict[int, float] = {}   # hwnd -> when to try again
_last: Snapshot | None = None


def _get_worker() -> _Worker | None:
    global _worker
    with _lock:
        if _worker is None:
            _worker = _Worker(_factory)
        return _worker


def available() -> bool:
    if not WIN and _factory is _Backend:
        return False
    try:
        import comtypes  # noqa: F401
    except ImportError:
        return _factory is not _Backend
    return True


def _dpi() -> None:
    """Per-monitor DPI awareness before the first UIA read, or bounds come back scaled wrong. desktop does it once."""
    if WIN:
        try:
            import desktop
            desktop._win()
        except Exception:  # noqa: BLE001
            pass


def foreground() -> int:
    if not WIN:
        return 0
    import ctypes
    from ctypes import wintypes
    f = ctypes.windll.user32.GetForegroundWindow
    f.restype = wintypes.HWND   # the default int return would truncate a 64-bit handle
    f.argtypes = ()
    return int(f() or 0)


def snapshot(hwnd: int | None = None, max_nodes: int = MAX_NODES, deadline: float = DEADLINE) -> Snapshot | None:
    """The controls of a window (default: the one in front), or None when UIA is unavailable, slow or empty."""
    global _last
    if not available():
        return None
    hwnd = int(hwnd or foreground() or 0)
    if not hwnd:
        return None
    now = time.time()
    if _slow.get(hwnd, 0) > now:
        return None
    if _last and _last.hwnd == hwnd and now - _last.at < TTL:
        return _last
    w = _get_worker()
    if not w:
        return None
    _dpi()
    t0 = time.time()
    ok, res = w.call(lambda be: be.rows(hwnd), deadline)
    ms = round((time.time() - t0) * 1000)
    if not ok:
        if res == "timeout":
            _slow[hwnd] = time.time() + SLOW_SKIP
        return None
    title, win, rows = res
    elems, total = build(rows, win, max_nodes)
    snap = Snapshot(hwnd=hwnd, title=clean(title, 80), elems=elems, ms=ms, total=total)
    if ms > deadline * 700:  # close to the limit: next time skip it for a while rather than risk a stall
        _slow[hwnd] = time.time() + SLOW_SKIP / 4
    _last = snap
    return snap


def turn_note(to_image=None, hwnd: int | None = None) -> dict | None:
    """The `ui` entry for a turn's note about the front window, or None. Never raises."""
    try:
        return note(snapshot(hwnd), to_image)
    except Exception:  # noqa: BLE001
        return None


def last(max_age: float = 60.0) -> Snapshot | None:
    """The latest snapshot, or None when it is old: its numbers and COM elements may point at gone controls."""
    if _last and time.time() - _last.at > max_age:
        return None
    return _last


def act(el: Elem, what: str, text: str = "", timeout: float = 1.5) -> str:
    """Press / type into / focus an element through UIA. Returns 'invoked' | 'toggled' | 'selected' | 'expanded' |
    'set' | 'focused' | 'point' (use the mouse at el.center) | 'busy' (sent, the app is still handling it, e.g. a
    dialog). Runs on its own thread: Invoke can block until a dialog it opens is closed."""
    if el.raw is None:
        return "point"
    w = _get_worker()
    be = w.be if w else None
    if be is None:
        return "point"
    box: list = []

    def run() -> None:
        try:
            getattr(be, "thread_init", lambda: None)()
            box.append(be.act(el.raw, what, text))
        except Exception:  # noqa: BLE001
            box.append("point")
    t = threading.Thread(target=run, daemon=True, name="uia-act")
    t.start()
    t.join(timeout)
    return box[0] if box else "busy"
