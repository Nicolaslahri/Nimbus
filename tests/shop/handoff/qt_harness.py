# SPDX-License-Identifier: MIT
"""Offscreen QML harness: loads one shell/wallet_*.qml or shell/shop_*.qml file the way the bar loads it, with a fake
`ui` theme object and a recording secret `sink`, and lets tests read the drawn text, click buttons and type."""
import json
import os
import pathlib
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")

SHELL = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "shell"))
SHOTS = os.environ.get("NIMBUS_SHOT_DIR")

try:
    from PySide6.QtCore import QCoreApplication, QObject, QTimer, QUrl, QMetaObject, Q_ARG, QEventLoop
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    AVAILABLE = True
except Exception:  # noqa: BLE001
    AVAILABLE = False

WRAP = r'''
import QtQuick
import QtQuick.Layouts
Item {
    id: root
    width: %(width)d
    height: col.implicitHeight + 20
    property var calls: []
    property var emitted: []
    property bool accept: true
    property var card: loader.item
    QtObject {
        id: ui
        property color ink: "#f5f5ff"
        property color dim: "#b0b4ce"
        property color cyan: "#83e4fa"
        property color violet: "#bdaaff"
        property color danger: "#ff899c"
        property color hairline: "#24ffffff"
        property string sans: "Rubik"
        property bool expanded: true
    }
    QtObject {
        id: sink
        function submit(kind, task, text) {
            root.calls = root.calls.concat([[kind, task, text.length]])
            root.lastText = text
            return root.accept
        }
    }
    property string lastText: ""
    Rectangle { anchors.fill: parent; color: "#0e1020" }
    ColumnLayout {
        id: col
        x: 10; y: 10; width: parent.width - 20
        Loader {
            id: loader
            Layout.fillWidth: true
            Component.onCompleted: setSource("%(source)s", { ui: ui })
            onLoaded: {
                try { item.sink = sink } catch (e) {}
                const props = JSON.parse(propsJson)
                for (const k in props) item[k] = props[k]
                for (const sg of ["decided", "action", "submitted", "cancelled"]) {
                    if (item[sg] && item[sg].connect) {
                        const name = sg
                        item[sg].connect(function () { root.emitted = root.emitted.concat([[name].concat(Array.prototype.slice.call(arguments))]) })
                    }
                }
            }
        }
    }
    function texts(it, out) {
        if (!it || !it.visible) return out
        if (it.text !== undefined && it.lineCount !== undefined && it.text !== "") out.push(String(it.text))
        for (let i = 0; i < it.children.length; i++) texts(it.children[i], out)
        return out
    }
    function nonPlain(it, out) {
        if (!it || !it.visible) return out
        if (it.text !== undefined && it.text !== "" && it.lineCount !== undefined && it.textFormat !== Text.PlainText && it.font.family !== "Material Symbols Rounded") out.push(String(it.text))
        for (let i = 0; i < it.children.length; i++) nonPlain(it.children[i], out)
        return out
    }
    function notPlain() { return nonPlain(root, []) }
    function focusNamed(name) { const xs = find(name); if (!xs.length) return false; xs[0].forceActiveFocus(); return true }
    function prop(name, p) { const xs = find(name); return xs.length ? xs[0][p] : null }
    function allTexts() { return texts(root, []) }
    function named(it, name, out) {
        if (!it) return out
        if (it.objectName === name) out.push(it)
        for (let i = 0; i < it.children.length; i++) named(it.children[i], name, out)
        return out
    }
    function find(name) { return named(root, name, []) }
    function countVisible(name) { return visibleNamed(name).length }
    function visibleNamed(name) { return find(name).filter(x => x.visible) }
    function click(name, idx) {
        const xs = visibleNamed(name)
        const x = xs[idx || 0]
        if (!x) return "missing"
        if (!x.enabled) return "disabled"
        x.click()
        return "ok"
    }
    function textOf(name, idx) { const xs = find(name); return xs.length > (idx || 0) ? String(xs[idx || 0].text) : null }
    function enabledOf(name) { const xs = find(name); return xs.length ? xs[0].enabled : null }
    function call(fn, a, b) { return card[fn](a, b) }
    function setField(name, value) { const xs = find(name); xs[0].text = value }
}
'''


def _py(v):
    from PySide6.QtQml import QJSValue
    if isinstance(v, QJSValue):
        v = v.toVariant()
    return v or []


def app():
    a = QGuiApplication.instance()
    return a or QGuiApplication([])


def spin(ms=50):
    app()
    QTest.qWait(ms)


class Harness:
    def __init__(self, qml, props=None, width=480, accept=True):
        app()
        self.dir = tempfile.mkdtemp(prefix="nimbus-qml-")
        src = pathlib.Path(os.path.join(SHELL, qml)).as_uri()
        path = os.path.join(self.dir, "harness.qml")
        with open(path, "w") as f:
            f.write(WRAP % {"width": width, "source": src})
        self.view = QQuickView()
        self.view.setResizeMode(QQuickView.SizeViewToRootObject)
        self.view.rootContext().setContextProperty("propsJson", json.dumps(props or {}))
        self.view.setSource(QUrl.fromLocalFile(path))
        errs = [e.toString() for e in self.view.errors()]
        if errs:
            raise RuntimeError("QML errors: " + "\n".join(errs))
        self.root = self.view.rootObject()
        self.root.setProperty("accept", accept)
        self.view.show()
        spin(60)
        if self.card is None:
            raise RuntimeError("card did not load: " + qml)

    @property
    def card(self):
        return self.root.property("card")

    def js(self, name, *args):
        return QMetaObject.invokeMethod(self.root, name, *[Q_ARG("QVariant", a) for a in args]) if False else self._call(name, *args)

    def _call(self, name, *args):
        from PySide6.QtCore import Q_RETURN_ARG
        ret = QMetaObject.invokeMethod(self.root, name, Q_RETURN_ARG("QVariant"), *[Q_ARG("QVariant", a) for a in args])
        from PySide6.QtQml import QJSValue
        if isinstance(ret, QJSValue):
            ret = ret.toVariant()
        return ret

    def texts(self):
        spin(10)
        v = self._call("allTexts")
        return list(v) if v is not None else []

    def not_plain(self):
        v = self._call("notPlain")
        return list(v or [])

    def focus(self, name):
        return self._call("focusNamed", name)
        
    def prop_of(self, name, p):
        return self._call("prop", name, p)

    def get(self, name):
        from PySide6.QtQml import QJSValue
        v = self.card.property(name)
        return v.toVariant() if isinstance(v, QJSValue) else v

    def js_inr(self, n, cur=None):
        from PySide6.QtCore import Q_RETURN_ARG
        return QMetaObject.invokeMethod(self.card, "inr", Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", n), Q_ARG("QVariant", cur))

    def blob(self):
        return "\n".join(self.texts())

    def click(self, name, idx=0):
        r = self._call("click", name, idx)
        spin(30)
        return r

    def text_of(self, name, idx=0):
        return self._call("textOf", name, idx)

    def enabled(self, name):
        return self._call("enabledOf", name)

    def count(self, name):
        return int(self._call("countVisible", name) or 0)

    def set_prop(self, k, v):
        self.card.setProperty(k, v)
        spin(30)

    def emitted(self):
        return [list(x) for x in _py(self.root.property("emitted"))]

    def calls(self):
        return [list(x) for x in _py(self.root.property("calls"))]

    def type(self, text):
        for ch in text:
            QTest.keyClick(self.view, ch)
        spin(30)

    def key(self, k, mod=None):
        from PySide6.QtCore import Qt
        QTest.keyClick(self.view, k, mod or Qt.NoModifier)
        spin(30)

    def shot(self, name):
        img = self.view.grabWindow()
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            img.save(os.path.join(SHOTS, name + ".png"))
        return img

    def close(self):
        self.view.close()
        self.view.deleteLater()
        spin(5)
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)


def distinct_colors(img, step=3):
    seen = set()
    for y in range(0, img.height(), step):
        for x in range(0, img.width(), step):
            seen.add(img.pixel(x, y))
    return len(seen)
