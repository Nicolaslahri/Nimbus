"""ArcController state machine: daemon state -> scene, with hold times (offscreen, wall clock).

Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md.
Run: python3 tests/arc/test_controller.py
"""
import os, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
ARC = os.path.join(ROOT, "shell", "arc")

QML = """
import QtQuick
import "file:%s" as Arc
Item {
    id: mock
    property bool busy: false
    property bool listening: false
    property bool hearing: false
    property bool transcribing: false
    property real level: 0
    property var confirm: null
    property bool askConsent: false
    property string errorText: ""
    property string sayText: ""
    property string status: ""
    property bool bridgeUp: false
    property bool quiet: false
    property bool idleHidden: false
    property bool reconnecting: false
    property alias stepsModel: steps
    ListModel { id: steps }
    Arc.ArcController { id: ctl; objectName: "ctl"; ui: mock }
    Arc.ArcFullView { id: fv; objectName: "fv"; controller: ctl; forceImage: true; x: 0; y: 0 }
    property string scene: ctl.scene
    property int seq: ctl.seq
    function addStep(icon, label) { steps.append({ cid: "s" + steps.count, label: label, icon: icon, st: "running", detail: "" }) }
    function endStep(ok) { steps.setProperty(steps.count - 1, "st", ok ? "ok" : "fail") }
    function shot() { ctl.noteScreenshot() }
    function done() { busy = false; status = "Done" }
}
"""


def main():
    from PySide6.QtCore import QUrl, QEventLoop, QTimer, QMetaObject, Qt, Q_ARG
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    app = QGuiApplication(sys.argv)
    d = tempfile.mkdtemp(prefix="arcctl_")
    open(os.path.join(d, "M.qml"), "w").write(QML % ARC)
    v = QQuickView(); v.setSource(QUrl.fromLocalFile(os.path.join(d, "M.qml")))
    assert not v.errors(), v.errors()
    r = v.rootObject()
    v.resize(400, 400); v.show()

    def pump(ms):
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()

    def call(name, *args):
        QMetaObject.invokeMethod(r, name, Qt.DirectConnection, *[Q_ARG("QVariant", a) for a in args])

    def scene(): return r.property("scene")
    fails = []
    def check(label, want):
        got = scene()
        print(("ok   " if got == want else "FAIL ") + label + ": " + got + ("" if got == want else " (wanted %s)" % want))
        if got != want: fails.append(label)

    pump(50); check("idle", "ready")
    r.setProperty("bridgeUp", True); pump(20); check("bridge up -> tunnel hold", "tunnel")
    pump(1900); check("then paired", "paired")
    r.setProperty("listening", True); r.setProperty("level", 0.0); pump(20); check("listening", "listening")
    r.setProperty("level", 0.4); pump(20); check("hearing you", "userspeaking")
    r.setProperty("listening", False); r.setProperty("level", 0.0); pump(20)
    r.setProperty("busy", True); r.setProperty("status", "Thinking…"); pump(20); check("busy", "thinking")
    s0 = r.property("seq")
    for icon, want in [("ads_click", "click"), ("keyboard", "type"), ("keyboard_command_key", "shortcut"),
                       ("swap_vert", "scroll"), ("open_in_new", "applaunch"), ("terminal", "powershell"), ("bolt", "desktop")]:
        call("addStep", icon, "x"); pump(20); check("step " + icon, want); call("endStep", True); pump(20)
    assert r.property("seq") > s0, "seq must bump on each tool call"
    pump(900); check("tool hold expires", "thinking")
    call("addStep", "chat", "Learned: you prefer dark mode"); pump(20); check("Learned step -> learn", "learn"); pump(1700); check("learn hold over", "thinking")
    call("endStep", True); pump(20)
    call("shot"); pump(20); check("screenshot hint", "screenshot"); pump(1000); check("screenshot still held at 1 s", "screenshot")
    pump(600); check("screenshot hold over", "thinking")
    r.setProperty("confirm", {"id": 1}); pump(20); check("confirm -> waiting", "waiting"); r.setProperty("confirm", None); pump(20)
    call("done"); pump(30); check("done -> complete", "complete")
    r.setProperty("sayText", "All finished, the file is saved"); pump(30); check("say -> speaking", "speaking")
    r.setProperty("quiet", True); pump(5300); check("quiet after holds", "muted")
    r.setProperty("quiet", False)
    r.setProperty("errorText", "boom"); pump(20); check("error -> fault", "fault")
    r.setProperty("errorText", ""); pump(3700); check("fault hold over", "paired")
    r.setProperty("reconnecting", True); pump(20); check("reconnecting", "reconnecting")
    r.setProperty("reconnecting", False); r.setProperty("speaking", False); pump(300)
    img = v.grabWindow()
    lit = sum(1 for y in range(60, 340, 4) for x in range(60, 340, 4) if img.pixelColor(x, y).lightness() > 60)
    print(("ok   " if lit > 5 else "FAIL ") + "ArcFullView paints (%d bright samples)" % lit)
    if lit <= 5: fails.append("fullview")
    print("FAILED: %s" % fails if fails else "all good")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
