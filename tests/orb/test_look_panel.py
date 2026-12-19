"""Settings, Look page of AssistantPanel: logic and a render, offscreen.

Run: python3 tests/orb/test_look_panel.py   (or python3 -m pytest tests/orb -s)
"""
import os, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SHELL = os.path.join(ROOT, "shell")

WRAP = """
import QtQuick
import "file:%(shell)s" as Shell
Rectangle {
    width: 700; height: 420; color: "#0e1018"
    QtObject {
        id: ui
        property int page: 4
        property bool showSettings: true
        property bool expanded: true
        property bool busy: false
        property bool askConsent: false
        property bool confirm: false
        property bool listening: false
        property bool transcribing: false
        property string sans: "sans-serif"
        property color hairline: "#24ffffff"
        property color cyan: "#83e4fa"
        property color violet: "#bdaaff"
        property color ink: "#f5f5ff"
        property color dim: "#b0b4ce"
        property var models: []
        property var reviewSettings: ({})
%(props)s
        property int saves: 0
        function saveSettings() { saves++ }
        function setReviewSettings(o) {}
    }
    TextInput { id: field }
    Shell.AssistantPanel { objectName: "panel"; x: 10; y: 10; width: 680; ui: ui; field: field }
    property alias stub: ui
}
"""


def load(props=""):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtCore import QUrl
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    d = tempfile.mkdtemp(prefix="look_test_")
    p = os.path.join(d, "W.qml")
    open(p, "w").write(WRAP % {"shell": SHELL, "props": props})
    v = QQuickView()
    v.setSource(QUrl.fromLocalFile(p))
    assert not v.errors(), v.errors()
    v.resize(700, 420)
    v.show()
    pump(250)
    return v


def pump(ms):
    from PySide6.QtCore import QEventLoop, QTimer
    l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()


def child(v, name):
    from PySide6.QtCore import QObject
    return v.rootObject().findChild(QObject, name)


def ev(v, expr):
    """Evaluate a JS expression in the panel's context."""
    from PySide6.QtQml import QQmlExpression
    panel = child(v, "panel")
    e = QQmlExpression(v.rootContext(), panel, expr)
    r = e.evaluate()
    r = r[0] if isinstance(r, tuple) else r
    assert not e.hasError(), e.error().toString()
    return r


def child_stub(v):
    return v.rootObject().property("stub")


def test_snap_and_clamp():
    v = load()
    cases = [(112, 112), (80, 80), (160, 160), (50, 80), (999, 160), (115, 112), (117, 120), (96.4, 96), ("104", 104), ("x", 112), (None, 112)]
    for given, want in cases:
        arg = "null" if given is None else repr(given) if isinstance(given, str) else str(given)
        assert ev(v, "snapOrbSize(%s)" % arg) == want, (given, want)


def test_defaults_when_ui_has_no_look_settings():
    v = load()
    assert ev(v, "heroOn") is True
    assert ev(v, "barAlways") is False
    assert ev(v, "orbLook") is True
    assert ev(v, "orbPx") == 112
    assert ev(v, "shadeOn") is True


def test_reads_persisted_values():
    v = load("property bool heroOrb: true\nproperty bool alwaysShowBar: true\nproperty int orbSize: 133\nproperty bool orbAdaptiveShade: false")
    assert ev(v, "orbPx") == 136
    assert ev(v, "shadeOn") is False
    assert ev(v, "barAlways") is True
    assert ev(v, "orbLook") is False           # bar always on: orb options dimmed


def test_setters_snap_store_and_save():
    v = load("property bool heroOrb: true\nproperty bool alwaysShowBar: false\nproperty int orbSize: 112\nproperty bool orbAdaptiveShade: true")
    s = child_stub(v)
    ev(v, 'setLook("orbSize", 203)')
    assert s.property("orbSize") == 160 and s.property("saves") == 1
    ev(v, 'setLook("orbSize", 91)')
    assert s.property("orbSize") == 88 and s.property("saves") == 2
    ev(v, 'setLook("heroOrb", false)')
    assert s.property("heroOrb") is False
    ev(v, 'setLook("alwaysShowBar", true)')
    assert s.property("alwaysShowBar") is True
    ev(v, 'setLook("orbAdaptiveShade", false)')
    assert s.property("orbAdaptiveShade") is False and s.property("saves") == 5


def test_page_has_toggles_and_slider():
    v = load("property bool heroOrb: true\nproperty bool alwaysShowBar: false\nproperty int orbSize: 112\nproperty bool orbAdaptiveShade: true")
    for name in ("lookHero", "lookBar", "lookShade", "orbSizeSlider", "orbSizeLabel"):
        assert child(v, name) is not None, name
    sl = child(v, "orbSizeSlider")
    assert sl.property("from") == 80 and sl.property("to") == 160 and sl.property("stepSize") == 8
    assert sl.property("value") == 112
    assert child(v, "orbSizeLabel").property("text") == "112 px"


def test_toggle_click_flips_setting():
    from PySide6.QtCore import QMetaObject, Qt
    v = load("property bool heroOrb: true\nproperty bool alwaysShowBar: false\nproperty int orbSize: 112\nproperty bool orbAdaptiveShade: true")
    s = child_stub(v)
    QMetaObject.invokeMethod(child(v, "lookShade"), "clicked")
    pump(50)
    assert s.property("orbAdaptiveShade") is False
    QMetaObject.invokeMethod(child(v, "lookBar"), "clicked")
    pump(50)
    assert s.property("alwaysShowBar") is True


def test_look_tab_exists_and_options_dim_with_bar_always():
    v = load("property bool heroOrb: true\nproperty bool alwaysShowBar: true\nproperty int orbSize: 112\nproperty bool orbAdaptiveShade: true")
    opts = child(v, "lookOptions")
    pump(300)
    assert opts.property("enabled") is False
    assert opts.property("opacity") < 0.5


def render(name, props):
    v = load(props)
    pump(300)
    out = os.path.join(tempfile.gettempdir(), name)
    v.grabWindow().save(out)
    return out


if __name__ == "__main__":
    fails = 0
    for n, f in sorted(globals().items()):
        if n.startswith("test_") and callable(f):
            try:
                f(); print("ok  ", n)
            except Exception as e:
                import traceback; traceback.print_exc(); print("FAIL", n, e); fails += 1
    sys.exit(1 if fails else 0)
