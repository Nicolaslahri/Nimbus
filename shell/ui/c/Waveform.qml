import QtQuick
import ".."

// Flat single-colour bars driven by `level` (0..1). Replaces the gradient SignalWave.
// modes: idle (static flat) | listening | hearing | thinking (slow sweep) | speaking.
// Runs at <= 30 fps only while visible; reduced motion = static envelope.
Item {
    id: root
    property string mode: "idle"
    property real level: 0
    property int bars: 28
    property color color: Theme.accent
    property real barWidth: 3
    implicitWidth: bars * (barWidth + 3)
    implicitHeight: 32
    Accessible.ignored: true
    property real phase: 0
    readonly property bool animated: visible && !Motion.reduced && mode !== "idle" && opacity > 0
    Timer { interval: 33; repeat: true; running: root.animated; onTriggered: root.phase += 0.22 }

    function amp(i) {
        var n = bars, c = (i - (n - 1) / 2) / (n / 2)     // -1..1
        var env = 1 - c * c * 0.75                        // taller in the middle
        if (mode === "idle") return 0
        if (mode === "thinking") {
            var d = Math.abs(((i / n) - ((phase * 0.05) % 1.4 - 0.2)))
            return Math.max(0, 0.55 - d * 3) * env
        }
        var lv = mode === "listening" ? Math.max(level, 0.12) : level
        var wob = 0.55 + 0.45 * Math.sin(phase * (mode === "speaking" ? 1.3 : 1.0) + i * 0.7)
        return Math.min(1, lv * env * (Motion.reduced ? 0.8 : wob * 1.25))
    }
    Row {
        anchors.centerIn: parent
        spacing: root.barWidth > 0 ? 3 : 0
        Repeater {
            model: root.bars
            Rectangle {
                required property int index
                width: root.barWidth
                height: Math.max(3, root.height * root.amp(index))
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                radius: width / 2
                color: root.mode === "idle" ? Theme.strokeStrong : root.color
            }
        }
    }
}
