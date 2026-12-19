import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// "Couldn't load <thing>" with Retry. Also the loading skeleton (calm, no shimmer when motion is reduced).
ColumnLayout {
    id: root
    property string thing: ""
    property string detail: ""
    property bool loading: false
    signal retry()
    spacing: Theme.sp.md
    implicitWidth: 560
    Accessible.role: loading ? Accessible.Indicator : Accessible.AlertMessage
    Accessible.name: loading ? qsTr("Loading %1").arg(thing) : qsTr("Couldn't load %1").arg(thing)
    Accessible.description: detail

    RowLayout {
        visible: !root.loading
        Layout.fillWidth: true
        spacing: Theme.sp.md
        Icon { name: "cloud_off"; size: 24; color: Theme.textDim; Layout.alignment: Qt.AlignTop }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            Label { Layout.fillWidth: true; text: qsTr("Couldn't load %1").arg(root.thing); role: "bodyStrong" }
            Label { visible: root.detail !== ""; Layout.fillWidth: true; text: root.detail; role: "caption"; dim: true }
        }
        Button { text: qsTr("Retry"); iconName: "replay"; Layout.alignment: Qt.AlignVCenter; onClicked: root.retry() }
    }

    ColumnLayout {
        visible: root.loading
        Layout.fillWidth: true
        spacing: Theme.sp.sm
        RowLayout {
            spacing: Theme.sp.sm
            Spinner { size: 16 }
            Label { text: qsTr("Loading %1").arg(root.thing); role: "caption"; dim: true }
        }
        Repeater {
            model: [0.55, 0.9, 0.7]
            Rectangle {
                required property real modelData
                Layout.preferredWidth: parent.width * modelData
                implicitHeight: 12
                radius: 6
                color: Theme.surfaceRaised
                opacity: 1
                SequentialAnimation on opacity {
                    running: root.loading && root.visible && !Motion.reduced
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.5; duration: 900; easing.type: Easing.InOutSine }
                    NumberAnimation { to: 1.0; duration: 900; easing.type: Easing.InOutSine }
                }
            }
        }
    }
}
