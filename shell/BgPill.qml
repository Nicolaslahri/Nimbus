pragma ComponentBehavior: Bound
// One island pill for something running in the background: a job (ring + percent), a loop (repeat icon + how often),
// a schedule (clock icon + next run) or any of them failed (danger tint, `Failed  ·  22:01`). Same pill as Island.qml
// draws for timers: 44 px, radius 18, tint-washed #161827, tint border, 9 px gap, 13 dim label, 15 DemiBold tnum value.
// The data is one entry of the daemon's `bg` event: {id, kind, label, state, percent, next_at, every_s, last}.
import QtQuick
import "BgFormat.js" as Fmt

Rectangle {
    id: pill
    required property var host        // the Island: palette, `now`, which pill is open
    required property string key
    required property string kind
    required property string json
    signal activated()
    readonly property var d: JSON.parse(json)
    readonly property bool isOpen: host.open === key
    readonly property bool failed: d.state === "failed"
    readonly property bool paused: d.state === "paused"
    readonly property real remain: d.next_at ? Fmt.secs(d.next_at) - host.now : 1e9
    // amber only under a minute to the next run (the same rule as the timer pill)
    readonly property bool soon: kind === "schedule" && !failed && !paused && remain < 60
    readonly property color tint: failed ? host.ui.danger : soon ? "#ffca89" : kind === "loop" ? host.ui.violet : host.ui.cyan
    readonly property string value: Fmt.pillValue(d, host.now)

    height: 44; radius: 18
    width: content.implicitWidth + 28
    color: Qt.tint("#161827", Qt.alpha(tint, isOpen ? 0.18 : pillHover.hovered ? 0.13 : 0.06))
    HoverHandler { id: pillHover }
    Behavior on color { ColorAnimation { duration: 160 } }
    border.color: Qt.alpha(tint, isOpen ? 0.74 : pillHover.hovered ? 0.55 : 0.25)
    Behavior on border.color { ColorAnimation { duration: 180 } }
    Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
    // the pill grows out of nothing when it arrives
    scale: 0.8; opacity: 0
    Component.onCompleted: { opacity = 1; scale = Qt.binding(() => tap.pressed ? 0.96 : 1) }
    Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutBack } }
    Behavior on opacity { NumberAnimation { duration: 200 } }

    Row {
        id: content
        anchors.centerIn: parent
        spacing: 9

        // a job: the small progress ring
        Canvas {
            visible: pill.kind === "job" && !pill.failed
            width: 22; height: 22; anchors.verticalCenter: parent.verticalCenter
            property real frac: (pill.d.percent || 0) / 100
            property color tint: pill.tint
            onFracChanged: requestPaint()
            onTintChanged: requestPaint()
            onPaint: {
                const c = getContext("2d"); c.reset(); c.lineWidth = 3; c.lineCap = "round"
                c.strokeStyle = "rgba(255,255,255,0.15)"; c.beginPath(); c.arc(11, 11, 8.5, 0, Math.PI * 2); c.stroke()
                c.strokeStyle = String(pill.tint); c.beginPath()
                c.arc(11, 11, 8.5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); c.stroke()
            }
        }
        // a loop, a schedule, or anything that failed: one glyph
        Text {
            id: glyph
            visible: !(pill.kind === "job" && !pill.failed)
            anchors.verticalCenter: parent.verticalCenter
            text: pill.failed ? "error" : pill.kind === "loop" ? "repeat" : "schedule"
            font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: pill.tint
            // a loop that is mid-cycle breathes (ambient, only while it runs)
            SequentialAnimation on opacity {
                running: pill.kind === "loop" && pill.d.state === "running" && pill.visible; loops: Animation.Infinite
                NumberAnimation { to: 0.55; duration: 900; easing.type: Easing.InOutSine }
                NumberAnimation { to: 1; duration: 900; easing.type: Easing.InOutSine }
                onRunningChanged: if (!running) glyph.opacity = 1
            }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: pill.d.label || (pill.kind === "loop" ? "Loop" : pill.kind === "schedule" ? "Scheduled" : "Job")
            width: Math.min(implicitWidth, 130); elide: Text.ElideRight; textFormat: Text.PlainText
            font.family: pill.host.ui.sans; font.pixelSize: 13; color: pill.host.ui.dim
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: pill.value; textFormat: Text.PlainText
            font.family: pill.host.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; font.features: { "tnum": 1 }
            color: pill.soon ? "#ffb86b" : pill.host.ui.ink
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            font.family: "Material Symbols Rounded"; font.pixelSize: 16
            text: "expand_more"; color: pill.tint
            rotation: pill.isOpen !== pill.host.atBottom ? 180 : 0
            Behavior on rotation { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
        }
    }
    MouseArea {
        id: tap
        anchors.fill: parent; cursorShape: Qt.PointingHandCursor; hoverEnabled: true
        onClicked: pill.activated()
    }
}
