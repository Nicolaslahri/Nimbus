"""Windows: the per-monitor drawing window and its click mask.

The v1 overlay window is transparent for input (nothing can be clicked). v2 drawings need clicks on their own
strokes only, so each monitor gets a SEPARATE view (shell/draw/DrawShape.qml via windows/draw_overlay.qml) that is
*not* transparent for input but is masked with QWindow.setMask to the union of the drawings' hit rects: Windows
turns the mask into a window region, and clicks outside it fall through to the app below.

Two routes, chosen by the spike flag NIMBUS_DRAW_HITS (default "mask"):
  mask     setMask on a layered, frameless, transparent Qt window must be honoured for hit testing AND must not clip the
           painted pixels of the shapes (they live inside the hit rects, except the spotlight dim, which has NO hit
           region and so needs the window transparent-for-input while only a dim is showing).
  windows  the fallback if setMask is not honoured (agents/win-overlay-drawing): the render view is ALWAYS
           transparent-for-input and every hit rect gets its own tiny topmost alpha-1 window (QRasterWindow filled with
           alpha 1/255, which Windows still hit-tests) that forwards clicks / hover. Cap 64, pooled and reused.
Either way a click outside every hit rect reaches the app below. Never confirmed on a real Windows box: flip the flag
(NIMBUS_DRAW_HITS=windows) if clicks on a stroke do nothing, or clicks beside it are swallowed.

mask_rects(), hit_route() and the rect diff are pure and tested on any OS; DrawScreen / HitWindowPool need PySide6.
"""
from __future__ import annotations

MAX_RECTS = 64
ROUTES = ("mask", "windows")


def hit_route(env: dict | None = None) -> str:
    """The spike flag: NIMBUS_DRAW_HITS=mask|windows (anything else = mask)."""
    import os
    v = ((env if env is not None else os.environ).get("NIMBUS_DRAW_HITS") or "mask").strip().lower()
    return v if v in ROUTES else "mask"


def mask_items(hits: list[dict], limit: int = MAX_RECTS) -> list[tuple[tuple[int, int, int, int], str]]:
    """Window-local DIP rects (dicts x y w h [id]) -> [(integer rect, drawing id)], capped at `limit`.
    Over the cap, neighbours are merged pairwise (a merged rect keeps the first id and only covers its own area)."""
    out = []
    for h in hits:
        x0, y0 = int(h["x"] // 1), int(h["y"] // 1)
        x1, y1 = int(-(-(h["x"] + h["w"]) // 1)), int(-(-(h["y"] + h["h"]) // 1))
        if x1 > x0 and y1 > y0:
            out.append(((x0, y0, x1 - x0, y1 - y0), str(h.get("id", ""))))
    while len(out) > limit:
        nxt = []
        for i in range(0, len(out), 2):
            if i + 1 < len(out):
                (a, ia), (b, _) = out[i], out[i + 1]
                x0, y0 = min(a[0], b[0]), min(a[1], b[1])
                nxt.append(((x0, y0, max(a[0] + a[2], b[0] + b[2]) - x0, max(a[1] + a[3], b[1] + b[3]) - y0), ia))
            else:
                nxt.append(out[i])
        out = nxt
    return out


def mask_rects(hits: list[dict], limit: int = MAX_RECTS) -> list[tuple[int, int, int, int]]:
    """The rects of mask_items(): integer (x, y, w, h), capped."""
    return [r for r, _ in mask_items(hits, limit)]


def input_wanted(hits: list[dict]) -> bool:
    """False when only click-free drawings (a spotlight dim) are showing: the window must stay input-transparent."""
    return bool(mask_rects(hits))


try:  # the Qt part
    from PySide6.QtCore import Property, QObject, QUrl, Qt, Signal, Slot
    from PySide6.QtGui import QColor, QRasterWindow, QRegion, QSurfaceFormat
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover - lets the pure part import without Qt
    QObject = object  # type: ignore
    QRasterWindow = object  # type: ignore
    HAVE_QT = False

_FLAGS = None if not HAVE_QT else (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)


class HitWindow(QRasterWindow):  # type: ignore[misc]
    """One tiny topmost window over a hit rect, filled with alpha 1/255: invisible, but Windows hit-tests it."""

    def __init__(self, on_click, on_hover) -> None:
        super().__init__()
        fmt = QSurfaceFormat()
        fmt.setAlphaBufferSize(8)
        self.setFormat(fmt)
        self.setFlags(_FLAGS)
        self.rect_id = ""
        self._click, self._hover = on_click, on_hover

    def paintEvent(self, ev) -> None:  # noqa: N802
        from PySide6.QtGui import QPainter
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(ev.rect(), QColor(0, 0, 0, 1))
        p.end()

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        b = ev.button()
        self._click(self.rect_id, "left" if b == Qt.LeftButton else "right" if b == Qt.RightButton else "middle",
                    ev.position().x())

    def enterEvent(self, ev) -> None:  # noqa: N802
        self._hover(self.rect_id, True, self.x() + self.width() / 2, self.y())

    def leaveEvent(self, ev) -> None:  # noqa: N802
        self._hover(self.rect_id, False, 0, 0)


class HitWindowPool:
    """Up to MAX_RECTS HitWindows, moved/resized in place when rects change, hidden when not needed."""

    def __init__(self, on_click, on_hover, limit: int = MAX_RECTS) -> None:
        self.on_click, self.on_hover, self.limit = on_click, on_hover, limit
        self.wins: list = []

    def apply(self, rects: list[tuple[int, int, int, int]], ids: list[str], origin: tuple[int, int]) -> int:
        """rects are window-local DIPs; origin is the screen's top-left in Qt global DIPs. Returns windows showing."""
        rects = rects[: self.limit]
        while len(self.wins) < len(rects):
            self.wins.append(HitWindow(self.on_click, self.on_hover))
        for i, w in enumerate(self.wins):
            if i < len(rects):
                x, y, rw, rh = rects[i]
                w.rect_id = ids[i] if i < len(ids) else ""
                w.setGeometry(origin[0] + x, origin[1] + y, rw, rh)
                if not w.isVisible():
                    w.show()
                w.raise_()
            elif w.isVisible():
                w.hide()
        return len(rects)

    def hide_all(self) -> None:
        for w in self.wins:
            if w.isVisible():
                w.hide()


class DrawScreen(QObject):  # type: ignore[misc]
    """One monitor's drawing window. `rect` is physical px (l, t, r, b) in the daemon's units.

    `provider` (optional) is a callable(screen) -> (rect, dpr), normally draw_dpi.screen_rect, used by refresh()."""

    monChanged = Signal() if HAVE_QT else None             # type: ignore[assignment]
    hoverChanged = Signal(str, bool, float, float) if HAVE_QT else None   # type: ignore[assignment]  id, on, x, y (window-local DIPs)
    chipClicked = Signal(str, float) if HAVE_QT else None   # type: ignore[assignment]  "id#chip", x inside the chip (DIPs)

    def __init__(self, screen, rect, name: str, qml_path, bridge, send, provider=None, route: str | None = None) -> None:
        super().__init__()
        self.screen, self.rect, self._name, self._send, self._provider = screen, rect, name, send, provider
        self.route = route or hit_route()
        self._dpr = screen.devicePixelRatio() or 1.0
        self._rects: list = []
        self._ids: list = []
        self._known: list = []
        self.pool = HitWindowPool(self._hit_click, self._hit_hover) if self.route == "windows" else None
        self.view = QQuickView()
        self.view.setFlags(_FLAGS | Qt.WindowTransparentForInput)
        self.view.setColor(Qt.transparent)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.setScreen(screen)
        self.view.setGeometry(screen.geometry())
        ctx = self.view.rootContext()
        ctx.setContextProperty("bridge", bridge)
        ctx.setContextProperty("ov", self)
        try:   # winfix-r5: no Python Qt log handler while QML loads (GIL deadlock), see qt_quiet.py
            from qt_quiet import quiet_load
        except ImportError:
            from contextlib import nullcontext as quiet_load
        with quiet_load():
            self.view.setSource(QUrl.fromLocalFile(str(qml_path)))
        for e in self.view.errors():
            print("draw overlay:", e.toString())
        self._shown = False

    # ---- monitor geometry
    def _mon(self):
        l, t, r, b = self.rect
        return {"name": self._name, "x": l, "y": t, "w": r - l, "h": b - t, "dpr": self._dpr}

    mon = Property("QVariantMap", lambda self: self._mon(), notify=monChanged)   # QML: ov.mon.x / .dpr
    routeName = Property(str, lambda self: self.route, constant=True)             # QML: ov.routeName

    @Slot(result="QVariantMap")
    def monitor(self) -> dict:
        return self._mon()

    def refresh(self) -> bool:
        """Re-read this screen's rect and DPR (scaling changed, screen moved/plugged). True when anything changed."""
        if self._provider:
            rect, dpr = self._provider(self.screen)
        else:
            rect, dpr = self.rect, self.screen.devicePixelRatio() or 1.0
        if tuple(rect) == tuple(self.rect) and abs(dpr - self._dpr) < 1e-6:
            if self._shown and self.view.geometry() != self.screen.geometry():
                self.view.setGeometry(self.screen.geometry())
            return False
        self.rect, self._dpr = tuple(rect), dpr
        self._rects = []     # the rects were in the old DIPs: QML resends them on monChanged
        if self._shown:
            self.view.setGeometry(self.screen.geometry())
        self.monChanged.emit()
        return True

    # ---- window lifetime
    @Slot(bool)
    def setActive(self, on: bool) -> None:
        if on:
            self.view.setGeometry(self.screen.geometry())
            if not self._shown:
                self.view.show()
                self._shown = True
        elif self._shown:
            self.view.hide()
            if self.pool:
                self.pool.hide_all()
            self._shown = False
            self._rects, self._ids = [], []

    # ---- hit areas
    @Slot("QVariantList")
    def setHits(self, hits) -> None:
        hits = [dict(h) for h in hits]
        items = mask_items(hits)
        rects, ids = [r for r, _ in items], [i for _, i in items]
        if rects == self._rects and ids == self._ids:
            return    # a drawing moved by less than a pixel: nothing to do (and no window churn)
        self._rects, self._ids = rects, ids
        if self.pool:   # route "windows": the render view never takes input
            self.view.setFlag(Qt.WindowTransparentForInput, True)
            g = self.screen.geometry()
            self.pool.apply(rects, ids, (g.x(), g.y()))
            return
        if not rects:   # no hit regions: the whole window is input-transparent
            self.view.setFlag(Qt.WindowTransparentForInput, True)
            self.view.setMask(QRegion())
            return
        self.view.setFlag(Qt.WindowTransparentForInput, False)
        reg = QRegion()
        for x, y, w, h in rects:
            reg = reg.united(QRegion(x, y, w, h))
        self.view.setMask(reg)

    def _hit_click(self, rid: str, button: str, x: float = 0.0) -> None:
        if rid.endswith("#chip"):   # the tutorial chip: QML works out Back / Next from where it was clicked
            self.chipClicked.emit(rid, x)
        else:
            self._send({"cmd": "draw_click", "id": rid, "button": button})

    def _hit_hover(self, rid: str, on: bool, x: float, y: float) -> None:
        g = self.screen.geometry()
        self.hoverChanged.emit(rid, on, x - g.x(), y - g.y())

    # ---- back-channel (same commands as the Linux shell: draw_click, draw_step, draw_expired, draw_cleared)
    @Slot("QVariantMap")
    def send(self, obj) -> None:
        self._send(dict(obj))

    @Slot("QVariantList")
    def known(self, ids) -> None:
        """QML tells us which drawing ids it shows, so a vanished screen can report them cleared."""
        self._known = [str(i) for i in ids]

    def screen_gone(self) -> None:
        """This monitor was unplugged: its drawings are gone with it (the daemon drops them on draw_cleared)."""
        for i in self._known:
            self._send({"cmd": "draw_cleared", "id": i})
        self._known = []
        self.setActive(False)

    # ---- pen mode is shared across screens (windows/ink_window.py): QML forwards the event, PenHost dedupes
    pen_host = None   # set by bar.py: draw_hits.DrawScreen.pen_host = ink_window.PenHost(app, send)

    @Slot(str, bool, str)
    def pen(self, op: str, on: bool, screen: str) -> None:
        if DrawScreen.pen_host is not None:
            DrawScreen.pen_host.handle(op, on, screen)
