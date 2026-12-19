// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// Overlay for the "screenshot" scene: viewfinder corner brackets that tighten on the shutter,
// plus a soft frame flash that fades while the capture "develops". Timing follows
// scenes/screenshot.js (cycle 1.7 s, scan 78%, develop 22%).
// Props: size (px, square), t (seconds since the scene started), progress (0..1, optional).
import QtQuick

Item {
    id: root
    property var arc: null
    property real size: arc ? Math.min(arc.width, arc.height) : 360
    property real t: {
        if (!arc || !arc._eng) return 0
        arc._frameNo; arc.frameMs; arc.lineCount        // re-evaluate whenever a frame is drawn
        return arc._eng.S.tl
    }
    property real progress: 0
    property color ink: "#f5f5ff"
    property color cyan: "#83e4fa"
    property bool reduced: arc ? arc.reducedMotion : false

    readonly property real cycle: 1.7
    readonly property real sp: reduced ? 0.9 : (t % cycle) / cycle
    readonly property real k: size / 360
    readonly property bool shot: sp >= 0.78
    // 1 right at the shutter, easing to 0 over the develop phase
    readonly property real develop: shot ? 1 - (sp - 0.78) / 0.22 : 0
    readonly property real tighten: shot ? Math.sin(Math.min(1, (sp - 0.78) / 0.08) * Math.PI) : 0

    readonly property real hw: (124 + 8) * k * (1 - 0.06 * tighten)
    readonly property real hh: (75 + 8) * k * (1 - 0.06 * tighten)
    readonly property real arm: 20 * k
    readonly property real lw: Math.max(1, 2 * k)

    // frame flash
    Rectangle {
        x: root.width / 2 - 124 * root.k; y: root.height / 2 - 75 * root.k
        width: 248 * root.k; height: 150 * root.k
        radius: 4 * root.k
        color: root.ink
        opacity: root.develop * 0.2 * root.develop
    }

    Repeater {
        model: 4
        Item {
            id: corner
            readonly property int sx: (index & 1) ? 1 : -1
            readonly property int sy: (index & 2) ? 1 : -1
            x: root.width / 2 + sx * root.hw
            y: root.height / 2 + sy * root.hh
            opacity: root.shot ? 0.65 + 0.35 * root.develop : 0.55
            Rectangle {
                width: root.arm; height: root.lw
                x: corner.sx < 0 ? 0 : -width
                y: corner.sy < 0 ? 0 : -height
                radius: height / 2
                color: root.shot ? root.ink : root.cyan
            }
            Rectangle {
                width: root.lw; height: root.arm
                x: corner.sx < 0 ? 0 : -width
                y: corner.sy < 0 ? 0 : -height
                radius: width / 2
                color: root.shot ? root.ink : root.cyan
            }
        }
    }
}
