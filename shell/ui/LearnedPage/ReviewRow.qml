import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "../c"
import ".."

// One item waiting for a decision. Enter approves, Delete rejects, E edits. Text wraps in full:
// the user is deciding on exactly this wording.
T.Control {
    id: root
    property var item: ({})
    property int pos: 0
    property int count: 0
    readonly property var kindInfo: Meta.kind(item.kind)
    readonly property var statusInfo: Meta.status(item.status)
    signal approve()
    signal reject()
    signal edit()

    implicitWidth: 520
    implicitHeight: col.implicitHeight + 2 * Theme.cardPad
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.ListItem
    Accessible.name: item.text || ""
    Accessible.description: qsTr("%1, %2. %3 of %4. Press Enter to approve, Delete to reject.")
        .arg(kindInfo.label).arg(statusInfo.label).arg(pos + 1).arg(count)
    Keys.onReturnPressed: approve()
    Keys.onEnterPressed: approve()
    Keys.onDeletePressed: reject()
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_E && !e.modifiers) { edit(); e.accepted = true }
        else if (e.key === Qt.Key_Backspace) { reject(); e.accepted = true }
    }

    background: Rectangle {
        radius: Theme.r.md
        color: root.activeFocus ? Theme.surfaceRaised : Theme.surface
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
        Behavior on color { ColorAnimation { duration: Motion.fast } }
    }
    FocusRing { target: root; radius: Theme.r.md; gap: 0 }
    TapHandler { onTapped: root.forceActiveFocus() }

    ColumnLayout {
        id: col
        anchors.fill: parent
        anchors.margins: Theme.cardPad
        spacing: Theme.sp.md

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Icon { name: root.kindInfo.icon; size: 20; color: Theme.textDim }
            Label { text: root.kindInfo.label; role: "bodyStrong"; wrapMode: Text.NoWrap }
            Badge { text: root.statusInfo.label; icon: root.statusInfo.icon; tone: root.statusInfo.tone }
            Item { Layout.fillWidth: true }
            Meter { label: qsTr("Confidence"); percent: Meta.pct(root.item.confidence); visible: root.width > 460 }
        }
        Label { Layout.fillWidth: true; text: root.item.text || ""; role: "bodyLg"; maximumLineCount: 6; elide: Text.ElideRight }
        Label {
            visible: !!root.item.source
            Layout.fillWidth: true
            text: qsTr("From: %1").arg(root.item.source || "")
            role: "caption"; dim: true; maximumLineCount: 2; elide: Text.ElideRight
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Button { text: qsTr("Approve"); variant: "primary"; iconName: "check"; onClicked: root.approve()
                Accessible.description: qsTr("Keep this and start using it") }
            Button { text: qsTr("Reject"); variant: "secondary"; iconName: "close"; onClicked: root.reject()
                Accessible.description: qsTr("Discard this without using it") }
            Button { text: qsTr("Edit"); variant: "subtle"; iconName: "edit"; onClicked: root.edit() }
            Item { Layout.fillWidth: true }
            Row {
                spacing: Theme.sp.xs
                visible: root.activeFocus && root.width > 480
                Label { text: qsTr("Approve"); role: "caption"; dim: true; anchors.verticalCenter: parent.verticalCenter }
                KeyCap { keys: ["Enter"]; dim: true }
                Label { text: qsTr("Reject"); role: "caption"; dim: true; anchors.verticalCenter: parent.verticalCenter; leftPadding: Theme.sp.sm }
                KeyCap { keys: ["Del"]; dim: true }
            }
        }
    }
}
