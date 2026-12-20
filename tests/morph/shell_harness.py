"""Loads the real shell/shell.qml offscreen with stand-ins for Quickshell (tests/morph/stub), so the bloom look can be
driven and rendered end to end without a compositor. Used by test_shell_morph.py and render_morph.py.

The shell is copied to a temp dir and rewritten there: `anchors { ... }` on windows becomes aTop/aBottom/full,
`WlrLayershell.keyboardFocus` becomes `kbFocus`, the other WlrLayershell lines go, DrawOverlay and Island are blank
stubs, and every HeroOrb gets forceImage (software canvas). Nothing in the repo is touched.
Always offscreen: QT_QPA_PLATFORM is forced here.
"""
import os, pathlib, re, shutil, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SHELL = os.path.join(REPO, "shell")
STUB = os.path.join(HERE, "stub")

BACKDROPS = {"dark": ("#0e1018", "#1b1d30"), "mid": ("#5b6b86", "#8b7fa6"), "bright": ("#e9edf5", "#c7d6ee")}


def rewrite(src):
    src = re.sub(r"anchors \{ top: true; bottom: true; left: true; right: true \}", "full: true", src)
    src = re.sub(r"anchors \{ bottom: !below; top: below; left: true \}", "aBottom: !below; aTop: below", src)       # extraWin: above the orb, or below it
    src = re.sub(r"margins \{ left: (.+?); bottom: (.+?); top: (.+?) \}\n", r"mLeft: \1; mBottom: \2; mTop: \3\n", src)
    src = re.sub(r"anchors \{ bottom: true; left: true \}", "aBottom: true", src)
    src = re.sub(r"margins \{ left: (.+?); bottom: (.+?) \}", r"mLeft: \1; mBottom: \2", src)
    src = re.sub(r"anchors \{ top: true; left: true \}", "aTop: true", src)
    src = re.sub(r"margins \{ top: (\d+); left: (\d+) \}", r"mTop: \1; mLeft: \2", src)
    # QQuickItem already has a FINAL `top`; the real PanelWindow does not
    src = src.replace("readonly property bool top:", "readonly property bool isTop:").replace("barWin.top", "barWin.isTop")
    src = src.replace("winY: top ? margins.top", "winY: isTop ? margins.top")
    src = re.sub(r"WlrLayershell\.keyboardFocus:", "kbFocus:", src)
    src = re.sub(r"^\s*WlrLayershell\.(layer|namespace):.*\n", "", src, flags=re.M)
    src = re.sub(r"(\n\s*idleFps: 30\n)", r"\1            offscreen: true\n", src)    # BloomStage: software canvases
    return src


def put(path, text):
    with open(path, "w") as f:
        f.write(text)


def build(tmp):
    dst = os.path.join(tmp, "shell")
    shutil.copytree(SHELL, dst)
    p = os.path.join(dst, "shell.qml")
    with open(p) as f:
        txt = rewrite(f.read())
    with open(p, "w") as f:
        f.write(txt)
    put(os.path.join(dst, "draw", "DrawOverlay.qml"), "import QtQuick\nItem { property string family; signal toDaemon(var msg); function handle(d) {} }\n")
    put(os.path.join(dst, "Island.qml"), "import QtQuick\nItem { property var ui; property var items; property var bg }\n")
    put(os.path.join(dst, "SettingsApp.qml"), "import QtQuick\nItem { property var ui; property string section: 'general'; visible: false; function open(id) {} function openSection(id, key) {} }\n")
    put(os.path.join(dst, "VoiceClickOverlay.qml"), "import QtQuick\nItem { property string family; function handle(d) {} function drop(id) {} }\n")
    put(os.path.join(dst, "WidgetLayer.qml"), "import QtQuick\nItem { property var ui; property var list: []; function onEvent(ev, d) {} }\n")
    main = os.path.join(tmp, "main.qml")
    put(main, """
import QtQuick
Item {
    id: top
    width: 1920; height: 1080
    property string c0: "#0e1018"
    property string c1: "#1b1d30"
    property int ldStatus: ld.status
    property string wallpaper: ""
    Rectangle { anchors.fill: parent; gradient: Gradient { GradientStop { position: 0; color: top.c0 } GradientStop { position: 1; color: top.c1 } } }
    Image { anchors.fill: parent; source: top.wallpaper; fillMode: Image.PreserveAspectCrop; visible: top.wallpaper !== "" }
    Loader { id: ld; objectName: "ld"; anchors.fill: parent; source: "%s" }
    function run(src) { return (new Function("root", "return (" + src + ")"))(ld.item) }
    function exec(src) { (new Function("root", src))(ld.item) }
}
""" % pathlib.Path(p).as_uri())
    return main


WARNINGS = []


def _handler(mode, ctx, msg):
    if "Unable to assign [undefined]" in msg or "TypeError" in msg or "ReferenceError" in msg or "is not a function" in msg or "Cannot " in msg or "Binding loop" in msg:
        WARNINGS.append(msg)


class Harness:
    def __init__(self, bg="dark", reduced=False, settings=None):
        from PySide6.QtCore import QUrl, QObject, QEventLoop, QTimer, qInstallMessageHandler
        qInstallMessageHandler(_handler)
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        self._QEventLoop, self._QTimer = QEventLoop, QTimer
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
        self.tmp = tempfile.mkdtemp(prefix="nimbus-morph-")
        main = build(self.tmp)
        self.view = QQuickView()
        eng = self.view.engine()
        eng.addImportPath(STUB)
        self.warnings = WARNINGS
        self.view.setSource(QUrl.fromLocalFile(main))
        self.view.resize(1920, 1080)
        self.view.show()
        errs = self.view.errors()
        if errs:
            raise RuntimeError("\n".join(e.toString() for e in errs))
        self.top = self.view.rootObject()
        if os.path.isfile(bg):
            self.top.setProperty("wallpaper", QUrl.fromLocalFile(bg).toString())
        else:
            c0, c1 = BACKDROPS.get(bg, (bg, bg))
            self.top.setProperty("c0", c0); self.top.setProperty("c1", c1)
        if reduced:
            self.exec("root.reducedMotionSetting = true")
        if settings:
            for k, v in settings.items():
                self.exec("root.%s = %s" % (k, js(v)))
        self.pump(400)
        r = self.run("root === null || root === undefined")
        if r is True:
            print("loader status", self.top.property("ldStatus"), file=sys.stderr)
        if r is True:
            raise RuntimeError("shell.qml did not load")

    # ---- driving
    def pump(self, ms):
        loop = self._QEventLoop(); self._QTimer.singleShot(ms, loop.quit); loop.exec()

    def run(self, expr):
        from PySide6.QtCore import QMetaObject, Q_RETURN_ARG, Q_ARG
        r = QMetaObject.invokeMethod(self.top, "run", Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", expr))
        return r.toVariant() if hasattr(r, "toVariant") else r

    def exec(self, code):
        from PySide6.QtCore import QMetaObject, Q_ARG
        QMetaObject.invokeMethod(self.top, "exec", Q_ARG("QVariant", code))

    def event(self, ev, data):
        import json
        self.exec("root.onClient(%s)" % js(json.dumps({"ev": ev, "data": data})))

    def set(self, expr_lhs, value):
        self.exec("root.%s = %s" % (expr_lhs, js(value)))

    # barWin, the orb, the client and the settings file are found by objectName in root.data
    def q(self, name, expr):
        """Evaluate `expr` with `o` bound to the shell object called `name` (barWin, heroOrb, client, settingsFile)."""
        return self.run("(function(o){ return %s })(%s)" % (expr, FIND % name))

    def mask_rects(self):
        return self.q("bloomWin", "o.mask.rects()")

    def hits(self, x, y):
        return bool(self.q("bloomWin", "o.mask.hits(%s, %s)" % (x, y)))

    def stage(self, expr):
        """Evaluate `expr` with `st` bound to the BloomStage."""
        return self.run("(function(st){ return %s })(root.bloomStageForTests())" % expr)

    def orb_centre(self):
        c = self.run("root.bloomStageForTests().orbCenter")
        return c.x(), c.y()

    def snap(self, path, rect=None):
        img = self.view.grabWindow()
        if rect:   # rect is in logical pixels; the grab is in device pixels (QT_SCALE_FACTOR)
            r = self.view.devicePixelRatio()
            img = img.copy(*[int(v * r) for v in rect])
        img.save(path)
        return img

    def close(self):
        self.view.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


def js(v):
    import json
    return json.dumps(v)


FIND = ("(function(){ const f = (n, name) => { const d = n.data; for (let i = 0; i < d.length; i++) { if (d[i].objectName === name) return d[i]; "
        "if (d[i].data !== undefined) { const r = f(d[i], name); if (r) return r } } return null }; return f(root, '%s') })()")
