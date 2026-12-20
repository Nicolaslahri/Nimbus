// The Windows side of the bloom stage (shell/bloom/BloomHost.qml, API v1): what the stage asks of its host.
// bar.py gives the bar window the monitor's work area, so the stage's whole coordinate space is that window:
//   geometry   <- bridge.screenInfo() (work area, scaling), bridge.orbHome() (where the orb was left), bridge.pointer()
//   the mask   -> bridge.setMask(hitRects): only the orb, the pill and the panels take clicks, the rest is click-through
//   keyboard   -> bridge.setKeys(on, exclusive): the window can take keys only while a text field or a prompt needs them
//   the orb    -> bridge.saveOrb(cx, cy) after a drop
//   intents    -> ui.onStageIntent (bar.qml), which makes the same calls the old bar made
// Every bridge call is guarded: the host tests run with a small mock bridge.
import QtQuick
import "bloom"

BloomHost {
    id: host
    property var ui: null
    property point origin: Qt.point(0, 0)      // the window's top-left on the desktop (logical px), for windows of their own

    // ---- geometry and environment, read from bar.py
    function reload() {
        try {
            const i = JSON.parse(bridge.screenInfo())
            if (i.screenW > 0 && i.screenH > 0) { host.screenW = i.screenW; host.screenH = i.screenH }
            if (i.workArea && i.workArea.length === 4) host.workArea = Qt.rect(i.workArea[0], i.workArea[1], i.workArea[2], i.workArea[3])
            host.dpr = i.dpr > 0 ? i.dpr : 1
            host.origin = Qt.point(i.x || 0, i.y || 0)
        } catch (e) {}
        try {
            const h = JSON.parse(bridge.orbHome())
            host.orbHome = Qt.point(h[0], h[1])
        } catch (e) {}
        host.screenChanged()
    }
    Component.onCompleted: if (typeof bridge.screenInfo === "function") reload()

    // ---- the eyes follow the pointer: one cheap poll, only while the stage is painting
    property bool pointerWanted: visible && !screenLocked
    readonly property Timer pointerPoll: Timer {   // (a QtObject has no default property to hold it)
        interval: 250; repeat: true; running: host.pointerWanted && typeof bridge.pointer === "function"
        onTriggered: {
            try { const p = JSON.parse(bridge.pointer()); host.pointer = Qt.point(p[0], p[1]) } catch (e) {}
        }
    }

    // ---- the click-through mask
    onHitRectsChanged: if (typeof bridge.setMask === "function") bridge.setMask(hitRects)

    // ---- the keyboard
    onKeyboardWantedChanged: if (typeof bridge.setKeys === "function") bridge.setKeys(keyboardWanted, keyboardExclusive)
    onKeyboardExclusiveChanged: if (keyboardWanted && typeof bridge.setKeys === "function") bridge.setKeys(true, keyboardExclusive)

    // ---- stage -> host
    function orbMoved(cx, cy) { if (typeof bridge.saveOrb === "function") bridge.saveOrb(cx, cy) }
    function openSettings(section) { if (ui) ui.openFullSettings(section || "") }
    function intent(kind, data) { if (!ui) return; ui.hostSaw = kind; ui.onStageIntent(kind, data); Qt.callLater(() => { if (ui) ui.hostSaw = "" }) }
    function copyText(text) { if (ui) ui.copyText(text) }
    function openUrl(url) { if (/^https?:\/\//i.test(String(url || ""))) Qt.openUrlExternally(url) }
    function openPath(path) {
        const p = String(path || "").replace(/\\/g, "/")
        if (p !== "") Qt.openUrlExternally("file:///" + encodeURI(p.replace(/^\/+/, "")))
    }
}
