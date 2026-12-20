// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// Overlay for the "shortcut" scene: a key-chord pulse. Two soft key-cap outlines sit where the
// bead groups are, the second (the struck key) presses in on the tap and a ring ripples outward
// when the chord fires. Timing follows scenes/shortcut.js (cycle 1.9 s, tap window .26 to .78, fire at .34).
// Props: size (px, square), t (seconds since the scene started), progress (0..1, optional).
import QtQuick

Item {
    id: root
    property var arc: null
    property real size: arc ? Math.min(arc.width, arc.height) : 360
    property real t: {
        if (!arc || !arc._eng) return 0
        arc._frameNo; arc.frameMs; arc.lineCount
        return arc._eng.S.tl
    }
    property real progress: 0
    property int keys: arc ? arc.keyCount : 2
    property color ink: "#f5f5ff"
    property color cyan: "#83e4fa"
    property color violet: "#bdaaff"
    property bool reduced: arc ? arc.reducedMotion : false

    readonly property real cycle: 1.9
    readonly property real ph: reduced ? 0.5 : (t % cycle) / cycle
    readonly property real k: size / 360
    function sstep(a, b, x) { var q = Math.max(0, Math.min(1, (x - a) / (b - a))); return q * q * (3 - 2 * q) }
    readonly property real mod: sstep(0, 0.16, ph) - sstep(0.74, 0.9, ph)
    readonly property real tap: sstep(0.26, 0.34, ph) - sstep(0.6, 0.78, ph)
    // seconds since the chord fired in this cycle (fire at ph .34), -1 before it
    readonly property real since: ph >= 0.34 ? (ph - 0.34) * cycle : -1

    function capX(g) {
        var K = keys === 3 ? 3 : 2, key = g === K - 1
        if (K === 2) return (g ? 1 : -1) * (68 - (key ? 16 * tap : 0))
        var a = [Math.PI * 7 / 6, Math.PI * 11 / 6, Math.PI / 2][g]
        return Math.cos(a) * (70 - (key ? 16 * tap : 0))
    }
    function capY(g) {
        var K = keys === 3 ? 3 : 2, key = g === K - 1
        if (K === 2) return 0
        var a = [Math.PI * 7 / 6, Math.PI * 11 / 6, Math.PI / 2][g]
        return Math.sin(a) * (70 - (key ? 16 * tap : 0)) + 2
    }

    Repeater {
        model: root.keys === 3 ? 3 : 2
        Item {
            id: cap
            readonly property bool key: index === (root.keys === 3 ? 2 : 1)
            readonly property real pr: key ? root.tap : root.mod
            readonly property real s: 62 * root.k * (1 - 0.1 * pr)
            x: root.width / 2 + root.capX(index) * root.k
            y: root.height / 2 + root.capY(index) * root.k
            Rectangle {
                anchors.centerIn: parent
                width: cap.s * 1.7; height: width
                radius: width * 0.22
                color: "transparent"
                border.width: Math.max(1, 1.4 * root.k)
                border.color: cap.key ? root.violet : root.cyan
                opacity: 0.12 + 0.4 * cap.pr
                scale: 1 - 0.08 * cap.pr
            }
        }
    }

    // ripple when the chord fires
    Rectangle {
        readonly property real q: root.since < 0 ? 1 : Math.min(1, root.since / 0.55)
        visible: root.since >= 0 && q < 1 && !root.reduced
        anchors.centerIn: parent
        width: (40 + 250 * (1 - Math.pow(1 - q, 3))) * root.k; height: width
        radius: width / 2
        color: "transparent"
        border.width: Math.max(1, 2 * root.k)
        border.color: root.ink
        opacity: 0.45 * Math.pow(1 - q, 1.5)
    }
}
