"""Every one of the 40 arc scenes is reachable from a real daemon event (offscreen, wall clock).

Run: python3 tests/arc/test_controller_scenes.py
"""
import os, sys, tempfile, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"          # forced: never open a window on the real desktop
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
    property bool extConnecting: false
    property bool updating: false
    property bool loadingModel: false
    property bool runningCommand: false
    property bool offline: false
    property string model: "a"
    property alias stepsModel: steps
    ListModel { id: steps }
    Arc.ArcController { id: ctl; ui: mock }
    property string scene: ctl.scene
    property var extra: ctl.extra
    function addStep(icon, label) { steps.append({ cid: "s" + steps.count, label: label, icon: icon, st: "running", detail: "" }) }
    function endStep() { steps.setProperty(steps.count - 1, "st", "ok") }
    function orb(kind, d) { ctl.noteOrb(kind, d) }
    function card(d) { ctl.noteCard(d) }
    function handoff() { ctl.noteHandoff() }
    function done() { busy = false; status = "Done" }
}
"""


def main():
    from PySide6.QtCore import QUrl, QEventLoop, QTimer, QMetaObject, Qt, Q_ARG
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    app = QGuiApplication(sys.argv)
    d = tempfile.mkdtemp(prefix="arcscenes_")
    open(os.path.join(d, "M.qml"), "w").write(QML % ARC)
    v = QQuickView(); v.setSource(QUrl.fromLocalFile(os.path.join(d, "M.qml")))
    assert not v.errors(), v.errors()
    r = v.rootObject()

    def pump(ms):
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()

    def call(name, *args):
        QMetaObject.invokeMethod(r, name, Qt.DirectConnection, *[Q_ARG("QVariant", a) for a in args])

    fails = []
    def check(label, want):
        got = r.property("scene")
        ok = got == want
        print(("ok   " if ok else "FAIL ") + label + ": " + got + ("" if ok else " (wanted %s)" % want))
        if not ok: fails.append(label)

    def step(icon, label, want):
        call("addStep", icon, label); pump(20); check("step %s %r" % (icon, label), want); call("endStep"); pump(900)

    pump(50); check("idle", "ready")
    r.setProperty("model", "b"); pump(30); check("model change in the first 10 s is the startup load", "ready")
    seen = {"ready"}

    # step icons and labels
    for icon, label, want in [
        ("edit_note", "Note", "notebook"), ("photo_camera", "Look", "lens"), ("document_scanner", "Scan", "doc-scan"),
        ("vpn_key", "Unlock", "vault"), ("payments", "Pay", "pay"), ("pin", "Code", "otp"), ("download", "Fetch", "clone"),
        ("terminal", "Run git clone https://x/y", "clone"), ("terminal", "Run ls", "powershell"),
        ("ads_click", "Click Pay now", "click"), ("", "Click Pay now", "click"),
        ("front_hand", "Stop", "handoff"), ("repeat", "Again", "loop-scroll"),
        ("ads_click", "Click", "click"), ("keyboard", "Type", "type"), ("keyboard_command_key", "Press Ctrl+C", "shortcut"),
        ("swap_vert", "Scroll down", "scroll"), ("open_in_new", "Open", "applaunch"), ("bolt", "Do", "desktop")]:
        step(icon, label, want); seen.add(want)
    step("ads_click", "Click", "click")

    # continuous scrolling -> loop-scroll
    for i in range(4):
        call("addStep", "swap_vert", "Scroll down"); pump(20); call("endStep")
    pump(20); check("four scrolls in a row", "loop-scroll"); pump(3300); check("loop-scroll over", "ready"); seen.add("loop-scroll")

    # daemon "orb" events
    for kind, want, extra in [("notebook", "notebook", {}), ("lens", "lens", {"analysing": True}), ("camera", "lens", {}),
                              ("doc-scan", "doc-scan", {}), ("vault", "vault", {}), ("pay", "pay", {"stage": 2, "fraction": 0.5}),
                              ("otp", "otp", {"filled": 3}), ("clone", "clone", {"fraction": 0.4, "speed": 0.8}),
                              ("handoff", "handoff", {}), ("loop", "loop-scroll", {}), ("offline", "offline", {}),
                              ("alarm", "alarm", {}), ("switching", "switching", {})]:
        call("orb", kind, dict(extra, hold=600)); pump(30); check("orb " + kind, want); seen.add(want)
        for k, val in extra.items():
            got = r.property("extra")
            got = got.toVariant() if hasattr(got, "toVariant") else got
            if got.get(k) != val: fails.append("extra " + k); print("FAIL extra", k, got)
        call("orb", kind, {"on": False}); pump(30)
    check("orb off -> idle", "ready")
    call("orb", "pay", {"hold": 250}); pump(30); check("orb hold", "pay"); pump(400); check("orb hold expires", "ready")
    call("orb", "nonsense", {}); pump(30); check("unknown kind ignored", "ready")

    # network failure, user takes over
    call("orb", "offline", {"hold": 8000}); pump(30); check("offline", "offline"); r.setProperty("reconnecting", True); pump(20)
    check("reconnecting beats offline", "reconnecting"); r.setProperty("reconnecting", False); call("orb", "offline", {"on": False}); pump(20)
    call("handoff"); pump(30); check("user takes over", "handoff"); pump(1900); check("handoff over", "ready")
    r.setProperty("offline", True); pump(20); check("ui.offline", "offline"); r.setProperty("offline", False); pump(20)

    # cards: timers, ring, media
    call("card", {"type": "timer", "id": "t1", "ends": time.time() + 120, "total": 120}); pump(30); check("timer far away", "ready")
    # Match QML Date.now() precision so a fractional millisecond cannot round the dial up to 4 s.
    now_ms = time.time_ns() // 1_000_000
    call("card", {"type": "timer", "id": "t2", "ends": (now_ms + 3000) / 1000, "total": 180}); pump(30); check("timer in last minute", "countdown")
    seen.add("countdown")
    ex = r.property("extra"); ex = ex.toVariant() if hasattr(ex, "toVariant") else ex
    ok = 0 < ex.get("cdLeft", -1) <= 3 and ex.get("cdTotal") == 180
    print(("ok   " if ok else "FAIL ") + "countdown inputs %r" % ex)
    if not ok: fails.append("cdLeft")
    pump(3300); check("timer ended", "ready")
    call("card", {"type": "ring", "id": "t2", "kind": "timer", "label": "Tea"}); pump(30); check("ring card -> alarm", "alarm")
    call("card", {"type": "cancelled", "id": "t2"}); pump(30); check("ring cancelled", "ready")
    call("card", {"type": "media", "id": "media", "playing": True}); pump(30); check("music playing -> eq", "eq"); seen.add("eq")
    r.setProperty("busy", True); pump(20); check("busy beats eq", "thinking")
    r.setProperty("busy", False); r.setProperty("status", "Done"); pump(20)
    call("card", {"type": "media", "id": "media", "playing": False}); pump(30); pump(5100); check("music paused", "ready")

    # props the shell now defines
    r.setProperty("extConnecting", True); pump(20); check("extension install -> wifi", "wifi"); r.setProperty("extConnecting", False); seen.add("wifi")
    r.setProperty("updating", True); pump(20); check("update -> ota", "ota"); r.setProperty("updating", False); seen.add("ota")
    r.setProperty("loadingModel", True); pump(20); check("speech model -> ignition", "ignition"); r.setProperty("loadingModel", False); seen.add("ignition")
    r.setProperty("runningCommand", True); pump(20); check("command -> powershell", "powershell"); r.setProperty("runningCommand", False); seen.add("powershell")
    pump(30); check("props off", "ready")
    r.setProperty("model", "c"); pump(30); check("model change later -> switching", "switching"); seen.add("switching"); pump(1400); check("switching over", "ready")

    # in-process rules kept: priorities
    call("orb", "pay", {"hold": 3000}); r.setProperty("busy", True); pump(30); check("orb scene beats thinking", "pay")
    r.setProperty("confirm", {"id": 1}); pump(20); check("waiting beats orb scene", "waiting"); r.setProperty("confirm", None)
    r.setProperty("busy", False); call("orb", "pay", {"on": False}); pump(20)

    # coverage over the registry
    import re
    reg = open(os.path.join(ARC, "ArcScenes.js")).read()
    ids = re.findall(r'^\.import "scenes/(?:more/)?([\w-]+)\.js"', reg, re.M)
    seen |= {"paired", "thinking", "screenshot", "speaking", "fault", "complete", "tunnel", "waiting", "listening", "userspeaking",
             "muted", "dormant", "reconnecting", "waking", "learn", "offline", "switching", "alarm", "notebook", "lens", "doc-scan",
             "vault", "pay", "otp", "clone", "handoff"}   # covered by test_controller.py or above
    missing = [i for i in ids if i not in seen]
    print("scenes:", len(ids), "missing from this test:", missing)
    if missing: fails.append("coverage")
    print("FAILED: %s" % fails if fails else "all ok")
    sys.exit(1 if fails else 0)

if __name__ == "__main__":
    main()
