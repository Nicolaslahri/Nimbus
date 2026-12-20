// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// Lock-on reticle for the click scene: four corner brackets around the pointer that turn and close
// in while the bead rings acquire the target (0.6 s), snap tight at lock, pulse on every re-ping.
// Reads the engine's click state (click.js scratch) every frame so it stays in step with the beads.
import QtQuick

Item {
    id: root
    property var arc: null
    anchors.fill: parent
    enabled: false

    readonly property color ink: arc ? arc.accent : "#83e4fa"
    readonly property real sc: arc ? Math.min(arc.width, arc.height) / 360 : 1
    readonly property real mid: arc ? Math.min(arc.width, arc.height) / 2 : 180

    property real cx: 0
    property real cy: 0
    property real acquire: 1
    property real glow: 0
    property bool locked: true
    property real shown: 0                // 0..1 fade-in once the scene has started

    // box half-size in 360-space: wide while acquiring, tight when locked, bumps with glow
    readonly property real half: (47 + 40 * (1 - acquire) + 5 * glow) * sc
    readonly property real arm: Math.max(2.5, (8 + 3 * glow) * sc)
    readonly property real thick: Math.max(1, 1.6 * sc)

    function sync() {
        var e = arc ? arc._eng : null
        if (!e || e.S.sceneId !== "click") return false
        var st = e.ctx.st
        if (st.acquire === undefined) return false
        cx = e.S.px; cy = e.S.py
        acquire = st.acquire; glow = st.glow; locked = st.locked
        shown = Math.min(1, e.S.tl / 0.15)
        return true
    }

    FrameAnimation { running: root.visible && root.arc && !root.arc.reducedMotion; onTriggered: root.sync() }
    // reduced motion: the engine is frozen, so one read after it settles is enough
    Timer { interval: 120; repeat: true; running: root.visible && root.arc && root.arc.reducedMotion; onTriggered: if (root.sync()) stop() }
    Component.onCompleted: sync()

    Item {
        x: root.mid + root.cx * root.sc
        y: root.mid + root.cy * root.sc
        rotation: (1 - root.acquire) * 90
        opacity: root.shown * (0.35 + 0.5 * root.acquire + 0.4 * root.glow)

        Repeater {
            model: 4
            Item {
                required property int index
                rotation: index * 90
                Rectangle {   // horizontal arm of the corner bracket
                    x: -root.half; y: -root.half
                    width: root.arm; height: root.thick
                    color: root.ink; antialiasing: true
                }
                Rectangle {   // vertical arm
                    x: -root.half; y: -root.half
                    width: root.thick; height: root.arm
                    color: root.ink; antialiasing: true
                }
            }
        }
    }
}
