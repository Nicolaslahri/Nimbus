"""Desktop widgets for the Windows bar (and any Qt host): one frameless window per visible widget.

widgets.py in the daemon owns the list, the data and the saved positions; this class only turns the daemon's
"widget_*" lines into windows and sends move / resize / action / answer commands back. A "bottom" widget sits on
the desktop (StaysOnBottom, no taskbar button, never takes focus from the app you are using); an "overlay" widget
floats above windows. Positions are in logical pixels relative to the top-left of the screen the widget is on, the
same meaning as on Linux. Windows APIs are only reached through `cursor_pos` / `button_down`, which tests replace.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, QUrl
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtQuick import QQuickView

WIN = sys.platform == "win32"


def _cursor_pos() -> tuple[int, int]:
    p = QCursor.pos()
    return p.x(), p.y()


def _button_down() -> bool:
    if WIN:
        import ctypes
        return bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
    from PySide6.QtWidgets import QApplication
    return bool(QApplication.mouseButtons() & Qt.LeftButton)


class WidgetWindow(QObject):
    def __init__(self, mgr: "WidgetManager", info: dict) -> None:
        super().__init__()
        self.mgr, self.id, self.info = mgr, info["id"], info
        self.view = QQuickView()
        self.view.setColor(Qt.transparent)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        try:   # winfix-r5: no Python Qt log handler while QML loads (GIL deadlock), see qt_quiet.py
            from qt_quiet import quiet_load
        except ImportError:
            from contextlib import nullcontext as quiet_load
        with quiet_load():
            self.view.setSource(QUrl.fromLocalFile(str(mgr.host_qml)))
        self.root = self.view.rootObject()
        self.mode = ""
        self.timer = QTimer(self)
        self.timer.setInterval(10)
        self.timer.timeout.connect(self._follow)
        self.anchor: tuple = ()
        if self.root is None:
            for e in self.view.errors():
                print("widget:", e.toString(), file=sys.stderr)
            return
        r = self.root
        r.act.connect(lambda n, a: mgr.send({"cmd": "widget_action", "id": self.id, "action": n,
                                              "args": a if isinstance(a, dict) else {}}))
        r.answer.connect(lambda t, ok: mgr.send({"cmd": "widget_answer", "token": t, "ok": bool(ok)}))
        r.hideRequested.connect(lambda: mgr.send({"cmd": "widget_hide", "id": self.id}))
        r.moveBegin.connect(lambda: self._begin("move"))
        r.moveEnd.connect(self._end)
        r.resizeBegin.connect(lambda: self._begin("size"))
        r.resizeEnd.connect(self._end)
        self.update_info(info)

    # ---- flags and geometry
    def _flags(self) -> Qt.WindowType:
        f = Qt.FramelessWindowHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus
        return f | (Qt.WindowStaysOnTopHint if self.info.get("layer") == "overlay" else Qt.WindowStaysOnBottomHint)

    def screen_for(self, name: str):
        for sc in QGuiApplication.screens():
            if sc.name() == name:
                return sc
        return QGuiApplication.primaryScreen()

    def update_info(self, info: dict) -> None:
        layer_changed = info.get("layer") != self.info.get("layer")
        self.info = info
        if self.mode:
            return
        if layer_changed or not self.view.flags() & Qt.FramelessWindowHint:
            self.view.setFlags(self._flags())
        sc = self.screen_for(info.get("screen", ""))
        g = sc.geometry()
        self.view.setScreen(sc)
        self.view.resize(max(info.get("min_w", 100), int(info["w"])), max(info.get("min_h", 60), int(info["h"])))
        x = min(max(g.x(), g.x() + int(info["x"])), g.x() + g.width() - 40)
        y = min(max(g.y(), g.y() + int(info["y"])), g.y() + g.height() - 40)
        self.view.setPosition(x, y)
        r = self.root
        r.setProperty("widgetId", self.id)
        r.setProperty("title", info.get("name", ""))
        r.setProperty("draggable", info.get("draggable", True))
        r.setProperty("resizable", info.get("resizable", True))
        if not self.view.isVisible():
            self.view.show()

    # ---- dragging: follow the cursor until the button is let go (same approach as the bar's startMove)
    def _begin(self, mode: str) -> None:
        self.mode = mode
        self.anchor = (self.mgr.cursor_pos(), self.view.position(), self.view.size())
        self.timer.start()

    def _follow(self) -> None:
        (cx, cy), pos, size = self.anchor
        px, py = self.mgr.cursor_pos()
        if self.mode == "move":
            self.view.setPosition(pos.x() + px - cx, pos.y() + py - cy)
        elif self.mode == "size":
            self.view.resize(max(self.info.get("min_w", 100), size.width() + px - cx),
                             max(self.info.get("min_h", 60), size.height() + py - cy))
        if not self.mgr.button_down():
            self._end()

    def _end(self) -> None:
        if not self.mode:
            return
        mode, self.mode = self.mode, ""
        self.timer.stop()
        if mode == "move":
            sc = QGuiApplication.screenAt(QPoint(self.view.x() + self.view.width() // 2, self.view.y() + self.view.height() // 2)) \
                or QGuiApplication.primaryScreen()
            g = sc.geometry()
            self.mgr.send({"cmd": "widget_move", "id": self.id, "x": self.view.x() - g.x(), "y": self.view.y() - g.y(),
                           "screen": sc.name()})
        else:
            self.mgr.send({"cmd": "widget_resize", "id": self.id, "w": self.view.width(), "h": self.view.height()})
        if self.info.get("layer") != "overlay":
            self.view.lower()        # a click must not leave a desktop widget above your windows

    def close(self) -> None:
        self.timer.stop()
        self.view.close()
        self.view.deleteLater()


class WidgetManager(QObject):
    """Feed it every line the daemon prints (`on_line`); it keeps the widget windows in step."""

    def __init__(self, send, qml_dir: Path, cursor_pos=_cursor_pos, button_down=_button_down) -> None:
        super().__init__()
        self.send_line = send               # send(str): one JSON line to nimbusd
        self.host_qml = Path(qml_dir) / "widget_host.qml"
        self.cursor_pos, self.button_down = cursor_pos, button_down
        self.windows: dict[str, WidgetWindow] = {}
        self.confirm: dict | None = None
        self.layer_visible = True           # the Widgets page's "show on desktop" switch: off closes every widget window
        self.items: list[dict] = []         # the daemon's last list, so the switch can bring the windows back at once

    def set_layer_visible(self, on: bool) -> None:
        self.layer_visible = bool(on)
        self._sync(self.items)

    def send(self, o: dict) -> None:
        self.send_line(json.dumps(o))

    def request_list(self) -> None:
        self.send({"cmd": "widget_list"})

    def on_line(self, line: str) -> None:
        if '"widget' not in line and '"ev": "ready"' not in line and '"ev":"ready"' not in line:
            return
        try:
            o = json.loads(line)
        except ValueError:
            return
        ev, d = o.get("ev"), o.get("data")
        if ev == "ready":
            self.request_list()
        elif ev == "widgets" and isinstance(d, dict):
            self._sync(d.get("widgets", []))
        elif ev == "widget_frame":
            w = self.windows.get(d.get("id"))
            if w and w.root:
                w.root.setProperty("frame", d.get("frame"))
        elif ev == "widget_qml":
            w = self.windows.get(d.get("id"))
            if w and w.root:
                w.root.setProperty("qmlStyle", d.get("style") or {})
                w.root.setProperty("qmlSource", d.get("source", ""))
        elif ev == "widget_data":
            w = self.windows.get(d.get("id"))
            if w and w.root:
                w.root.setProperty("qmlData", {"data": d.get("data", {}), "vars": d.get("vars", {})})
        elif ev == "widget_confirm":
            self.confirm = None if d.get("kind") == "closed" else d
            for w in self.windows.values():
                if w.root:
                    w.root.setProperty("confirm", self.confirm)

    def _sync(self, items: list[dict]) -> None:
        self.items = list(items)
        want = {i["id"]: i for i in items if i.get("visible")} if self.layer_visible else {}
        for wid in [w for w in self.windows if w not in want]:
            self.windows.pop(wid).close()
        for wid, info in want.items():
            if wid in self.windows:
                self.windows[wid].update_info(info)
            else:
                w = self.windows[wid] = WidgetWindow(self, info)
                if w.root:
                    w.root.setProperty("confirm", self.confirm)

    def close(self) -> None:
        for w in self.windows.values():
            w.close()
        self.windows.clear()
