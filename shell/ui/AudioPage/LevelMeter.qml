import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Live input level: Progress bar with two threshold ticks (quiet / loud) and zone captions.
// `level` 0..1. `band` is one of silent, quiet, good, loud. The page announces band changes only.
ColumnLayout {
    id: root
    property real level: 0
    property real quietAt: 0.15
    property real loudAt: 0.85
    property real silentAt: 0.03
    property bool active: true            // false = no live signal (paused / loading)
    readonly property string band: level < silentAt ? "silent" : level < quietAt ? "quiet" : level <= loudAt ? "good" : "loud"
    readonly property string bandText: !active ? qsTr("Meter paused")
        : band === "silent" ? qsTr("Waiting for sound") : band === "quiet" ? qsTr("Too quiet")
        : band === "good" ? qsTr("Good level") : qsTr("Too loud")
    readonly property string bandTone: !active || band === "silent" ? "neutral" : band === "quiet" ? "warning"
        : band === "good" ? "success" : "danger"
    readonly property string bandIcon: !active || band === "silent" ? "mic" : band === "good" ? "check_circle" : "warning"
    spacing: Theme.sp.xs
    implicitWidth: 320
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Microphone level")
    Accessible.description: bandText

    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.sp.sm
        Icon { name: root.bandIcon; size: 20; color: Theme.tone(root.bandTone) }
        Label { text: root.bandText; role: "bodyStrong"; Layout.fillWidth: true; wrapMode: Text.NoWrap; elide: Text.ElideRight }
    }
    Item {
        id: bar
        Layout.fillWidth: true
        Layout.topMargin: Theme.sp.xs
        implicitHeight: 12
        Progress {
            id: prog
            anchors.left: parent.left; anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            value: root.active ? root.level : 0
            tone: root.bandTone === "neutral" ? "accent" : root.bandTone
            label: ""
            Accessible.name: qsTr("Microphone level")
        }
        Repeater {
            model: [root.quietAt, root.loudAt]
            Rectangle {
                required property real modelData
                x: Math.round(bar.width * modelData) - 1
                anchors.verticalCenter: parent.verticalCenter
                width: 2; height: 12; radius: 1
                color: Theme.hc ? Theme.text : Theme.strokeStrong
            }
        }
    }
    Item {
        Layout.fillWidth: true
        implicitHeight: zoneQuiet.implicitHeight
        Label { id: zoneQuiet; x: 0; width: parent.width * root.quietAt; text: qsTr("Quiet"); role: "caption"; faint: true; wrapMode: Text.NoWrap; elide: Text.ElideRight }
        Label { x: parent.width * root.quietAt; width: parent.width * (root.loudAt - root.quietAt); text: qsTr("Good"); role: "caption"; faint: true
            horizontalAlignment: Text.AlignHCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight }
        Label { x: parent.width * root.loudAt; width: parent.width * (1 - root.loudAt); text: qsTr("Loud"); role: "caption"; faint: true
            horizontalAlignment: Text.AlignRight; wrapMode: Text.NoWrap; elide: Text.ElideRight }
    }
}
