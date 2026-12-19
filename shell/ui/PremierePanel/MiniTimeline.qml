import QtQuick
import ".."
import "../c"
import "Timecode.js" as TC

// Whole-sequence strip. Each edit is a bar on the time axis: filled = applied, outlined = proposed,
// danger fill with a cross-bar = failed. Overlapping edits stack in lanes. Markers are ticks with a head.
// Decorative for screen readers: the edit list carries the same information.
Item {
    id: root
    property real dur: 0
    property real fps: 24
    property var ops: []
    property var markers: []
    property string selectedId: ""
    signal opClicked(string opId)

    readonly property real span: Math.max(1, dur)
    readonly property var packed: TC.lanes(ops, 3)
    readonly property int laneH: 10
    readonly property int laneGap: 3
    readonly property int trackH: packed.count * laneH + (packed.count - 1) * laneGap + 16
    implicitHeight: 14 + trackH + 6 + 14
    implicitWidth: 360

    Accessible.role: Accessible.Graphic
    Accessible.name: qsTr("Sequence overview")
    Accessible.description: qsTr("%1 edits over %2").arg(ops.length).arg(TC.words(dur))

    Rectangle {
        id: track
        y: 14
        width: parent.width
        height: root.trackH
        radius: Theme.r.sm
        color: Theme.surfaceInput
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
        clip: true

        // quarter ruler lines
        Repeater {
            model: 3
            Rectangle {
                required property int index
                x: Math.round(track.width * (index + 1) / 4)
                width: 1; height: track.height
                color: Theme.stroke
                opacity: 0.6
            }
        }

        Repeater {
            model: root.ops
            Rectangle {
                id: bar
                required property var modelData
                required property int index
                readonly property var rg: TC.rangeOf(modelData)
                readonly property bool sel: String(modelData.id) === root.selectedId
                readonly property string st: modelData.status || "proposed"
                readonly property color ink: st === "failed" ? Theme.danger : st === "applied" ? Theme.success : Theme.accent
                visible: rg.ok
                x: 8 + Math.max(0, (track.width - 16) * rg.a / root.span)
                y: 8 + (root.packed.lane[index] || 0) * (root.laneH + root.laneGap)
                width: Math.max(6, (track.width - 16) * (rg.b - rg.a) / root.span)
                height: root.laneH
                radius: 3
                color: st === "applied" ? ink : Theme.tint(ink, st === "failed" ? 0.35 : 0.22)
                border.width: sel ? 2 : (st === "applied" ? 0 : 1.5)
                border.color: sel ? Theme.text : ink
                // failed: a light cross-bar so state is not colour alone
                Rectangle {
                    visible: bar.st === "failed" && bar.width >= 10
                    anchors.centerIn: parent
                    width: Math.min(parent.width - 4, 8); height: 2; radius: 1
                    color: Theme.danger
                }
                Behavior on border.width { NumberAnimation { duration: Motion.fast } }
                TapHandler { onTapped: root.opClicked(String(bar.modelData.id)) }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
            }
        }
    }

    // markers sit on the track edge, drawn above the bars
    Repeater {
        model: root.markers
        Item {
            id: mk
            required property var modelData
            x: 8 + (track.width - 16) * Math.min(1, Math.max(0, TC.num(modelData.t) / root.span))
            y: 0
            Rectangle { x: -1; y: 10; width: 2; height: track.height + 4; color: Theme.textDim; opacity: 0.7 }
            Rectangle { x: -4; y: 4; width: 8; height: 8; radius: 4; color: Theme.warning
                border.width: Theme.hc ? 1 : 0; border.color: Theme.text }
        }
    }

    Row {
        anchors.top: track.bottom
        anchors.topMargin: 4
        width: parent.width
        Repeater {
            model: [0, 0.5, 1]
            Label {
                required property real modelData
                required property int index
                width: parent.width / 3
                text: TC.clock(root.span * modelData)
                role: "mono"
                faint: true
                wrapMode: Text.NoWrap
                horizontalAlignment: index === 0 ? Text.AlignLeft : index === 2 ? Text.AlignRight : Text.AlignHCenter
                Accessible.ignored: true
            }
        }
    }
}
