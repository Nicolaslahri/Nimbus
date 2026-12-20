// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// Keystroke ticks for the type scene: each simulated key adds a short radial tick on the bezel,
// fanned around the pointer's bearing, that flares and fades in about half a second. Follows the
// keystroke counter of type.js, so the ticks land together with the glyph beads.
import QtQuick

Item {
    id: root
    property var arc: null
    anchors.fill: parent
    enabled: false

    readonly property color ink: arc ? arc.accent : "#83e4fa"
    readonly property real sc: arc ? Math.min(arc.width, arc.height) / 360 : 1
    readonly property real mid: arc ? Math.min(arc.width, arc.height) / 2 : 180
    readonly property int slots: 10
    readonly property real life: 0.55

    property real bearing: 0
    property real now: 0
    property int lastKey: -1
    property var born: [-9, -9, -9, -9, -9, -9, -9, -9, -9, -9]
    property var spread: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0]
    property bool alive: false

    function sync() {
        var e = arc ? arc._eng : null
        if (!e || e.S.sceneId !== "type") return false
        var st = e.ctx.st
        if (st.keystroke === undefined) return false
        now = e.S.t
        bearing = Math.atan2(e.S.py, e.S.px)
        if (lastKey < 0 || st.keystroke < lastKey) lastKey = st.keystroke      // scene restarted
        if (st.keystroke !== lastKey) {
            var b = born.slice(), s = spread.slice(), k = st.keystroke % slots
            b[k] = now
            s[k] = ((st.keystroke * 7) % 9 - 4) * 0.062                        // fan across about 0.5 rad
            born = b; spread = s
            lastKey = st.keystroke
        }
        alive = (now - born[(lastKey + slots) % slots]) < life * 2
        return true
    }

    FrameAnimation { running: root.visible && root.arc && !root.arc.reducedMotion; onTriggered: root.sync() }
    Component.onCompleted: sync()

    Repeater {
        model: root.slots
        Item {
            required property int index
            readonly property real q: Math.max(0, 1 - (root.now - root.born[index]) / root.life)
            visible: q > 0.01
            x: root.mid; y: root.mid
            rotation: (root.bearing + root.spread[index]) * 180 / Math.PI
            Rectangle {
                x: (170 + 2.5 * (1 - parent.q)) * root.sc
                y: -root.sc * 0.8
                width: (3 + 7 * parent.q) * root.sc
                height: Math.max(1, 1.6 * root.sc)
                radius: height / 2
                color: root.ink
                opacity: parent.q * parent.q
                antialiasing: true
            }
        }
    }
}
