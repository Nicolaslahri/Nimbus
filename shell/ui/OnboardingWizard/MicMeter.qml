import QtQuick

// Live microphone level for the setup step: flat single-colour cyan bars in the Waveform styling (taller in the
// middle, 3 px wide, rounded), driven by `level` (0..1) and `peak` (0..1). Nothing here is decorative: a silent
// room shows a flat row of faint bars, speech makes the middle rise.
//
// Reduced motion: no wobble and no smoothing animation, the bars are a static envelope that follows the level.
// Runs its 30 fps timer only while it is visible and the meter is `active`.
Rectangle {
    id: root
    property real level: 0
    property real peak: 0
    property bool active: true                 // false: the daemon sends no levels (meter off, no device)
    property int bars: Math.max(16, Math.min(96, Math.floor((width - 32) / (barWidth + 5))))
    property real barWidth: 3
    property bool reduced: Look.reducedMotion
    readonly property real shown: eased       // what the bars actually draw
    readonly property string band: !active ? "off" : shown < 0.03 ? "silent" : shown < 0.12 ? "quiet" : shown <= 0.85 ? "good" : "loud"
    readonly property string bandText: band === "off" ? qsTr("No level yet") : band === "silent" ? qsTr("Silent")
        : band === "quiet" ? qsTr("A bit quiet") : band === "good" ? qsTr("Sounds good") : qsTr("Too loud")

    property real eased: 0
    property real phase: 0

    implicitWidth: Look.cardWidth - 2 * Look.pad
    implicitHeight: 64
    radius: Look.rInput
    color: Look.input
    border.width: 1
    border.color: Look.hairline
    Accessible.role: Accessible.Indicator
    Accessible.name: qsTr("Microphone level")
    Accessible.description: bandText

    // Attack fast, release slower, so a word reads as a swell and not a flicker.
    onLevelChanged: ease(level)
    onPeakChanged: ease(level)
    function ease(l) {
        var target = active ? Math.max(l, peak * 0.5) : 0
        target = Math.max(0, Math.min(1, target))
        if (reduced) eased = target
        else eased = target > eased ? eased + (target - eased) * 0.7 : eased + (target - eased) * 0.22
    }
    onActiveChanged: ease(level)
    Timer {   // keeps the release going when no new level line arrives
        interval: 33; repeat: true
        running: root.visible && !root.reduced && root.active && (root.eased > 0.005 || root.level > 0.005)
        onTriggered: { root.phase += 0.22; root.ease(root.level) }
    }

    function amp(i) {
        var n = bars, c = (i - (n - 1) / 2) / (n / 2)       // -1..1
        var env = 1 - c * c * 0.75                          // taller in the middle
        var wob = reduced ? 1 : 0.6 + 0.4 * Math.sin(phase + i * 0.7)
        return Math.min(1, shown * env * wob * 1.7)
    }

    Row {
        anchors.centerIn: parent
        spacing: 5
        Repeater {
            model: root.bars
            Rectangle {
                required property int index
                readonly property real a: root.amp(index)
                width: root.barWidth
                height: Math.max(3, (root.height - 14) * a)
                anchors.verticalCenter: parent ? parent.verticalCenter : undefined
                radius: width / 2
                color: a > 0.02 ? Look.cyan : Look.alpha(Look.ink, 0.2)
            }
        }
    }
}
