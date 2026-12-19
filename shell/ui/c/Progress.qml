import QtQuick
import QtQuick.Layouts
import ".."

// 4 px bar. Determinate only when `total` > 0; otherwise shows step text ("3 of 7") or a slow sweep.
// segments: [{state:"done|running|queued|failed", frac?}] draws the segmented job variant.
ColumnLayout {
    id: root
    property real value: 0                 // 0..1 when known
    property real total: 0                 // known amount; 0 = unknown
    property real done: 0
    property int step: 0
    property int steps: 0
    property var segments: []
    property string label: ""
    property string tone: "accent"
    readonly property bool known: total > 0 || (value > 0 && steps === 0 && segments.length === 0)
    readonly property real frac: total > 0 ? Math.max(0, Math.min(1, done / total)) : Math.max(0, Math.min(1, value))
    spacing: 4
    implicitWidth: 240
    Accessible.role: Accessible.ProgressBar
    Accessible.name: label
    Accessible.description: known ? Math.round(Math.floor(frac * 4) * 25) + "%" : stepText
    readonly property string stepText: steps > 0 ? qsTr("%1 of %2").arg(step).arg(steps) : ""
    RowLayout {
        visible: root.label !== "" || root.stepText !== ""
        Layout.fillWidth: true
        Label { Layout.fillWidth: true; text: root.label; role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight }
        Label { text: root.stepText; visible: text !== ""; role: "caption"; dim: true }
        Label { text: Math.round(root.frac * 100) + "%"; visible: root.known; role: "caption"; dim: true }
    }
    Item {
        Layout.fillWidth: true
        implicitHeight: 4
        // single bar
        Rectangle {
            visible: root.segments.length === 0
            anchors.fill: parent; radius: 2; color: Theme.surfaceRaised
            border.width: Theme.hc ? 1 : 0; border.color: Theme.text
            clip: true
            Rectangle { visible: root.known || root.steps > 0
                width: parent.width * (root.known ? root.frac : root.steps > 0 ? root.step / root.steps : 0)
                height: parent.height; radius: 2; color: Theme.tone(root.tone)
                Behavior on width { NumberAnimation { duration: Motion.slow; easing.type: Motion.enter } } }
            Rectangle {
                id: sweep
                visible: !root.known && root.steps === 0 && !Motion.reduced
                width: parent.width * 0.25; height: parent.height; radius: 2; color: Theme.tone(root.tone)
                SequentialAnimation on x {
                    running: sweep.visible && root.visible
                    loops: Animation.Infinite
                    NumberAnimation { from: -sweep.width; to: sweep.parent.width; duration: 1400; easing.type: Motion.idle }
                }
            }
        }
        // segmented
        Row {
            visible: root.segments.length > 0
            anchors.fill: parent
            spacing: 3
            Repeater {
                model: root.segments
                Rectangle {
                    required property var modelData
                    width: (parent.width - (root.segments.length - 1) * 3) / root.segments.length
                    height: 4; radius: 2
                    color: modelData.state === "done" ? Theme.success : modelData.state === "failed" ? Theme.danger
                         : modelData.state === "running" ? Theme.tint(Theme.accent, 0.35) : Theme.surfaceRaised
                    border.width: modelData.state === "queued" && Theme.hc ? 1 : 0; border.color: Theme.text
                    Rectangle { visible: modelData.state === "running"; width: parent.width * (modelData.frac || 0.4); height: 4; radius: 2; color: Theme.accent }
                }
            }
        }
    }
}
