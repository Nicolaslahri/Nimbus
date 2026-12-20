import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One optional part of Nimbus: name, what it gives, what is missing, and its state with an Install button.
// state: ok | missing | installing | failed. Glyph and text carry the state, colour only reinforces.
Item {
    id: root
    property string partId: ""
    property string title: ""
    property string detail: ""
    property string hint: ""                 // what only the user can do (package manager command), shown under the detail
    property string error: ""                // why the last install failed
    property var missing: []                 // names of what is not installed
    property string state: "ok"
    property bool canInstall: false
    property bool last: false
    signal installRequested()

    readonly property bool busy: state === "installing"
    implicitWidth: 320
    implicitHeight: Math.max(Theme.rowH + 8, row.implicitHeight + Theme.sp.md * 2)
    Accessible.role: Accessible.ListItem
    Accessible.name: title + ": " + stateText
    Accessible.description: detail

    readonly property string stateText: state === "ok" ? qsTr("Installed") : state === "installing" ? qsTr("Installing")
        : state === "failed" ? qsTr("Install failed") : qsTr("Not installed")

    RowLayout {
        id: row
        anchors.fill: parent
        anchors.leftMargin: Theme.sp.lg; anchors.rightMargin: Theme.sp.lg
        spacing: Theme.sp.md
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 2
            Label { Layout.fillWidth: true; text: root.title; Accessible.ignored: true }
            Label { visible: root.detail !== ""; Layout.fillWidth: true; text: root.detail; role: "caption"; dim: true; wrapMode: Text.WordWrap; Accessible.ignored: true }
            Label {
                objectName: "partMissing_" + root.partId
                visible: root.state !== "ok" && root.missing.length > 0
                Layout.fillWidth: true; role: "caption"; dim: true; wrapMode: Text.WordWrap
                text: qsTr("Missing: %1").arg(root.missing.join(", ")); Accessible.ignored: true
            }
            Label { objectName: "partHint_" + root.partId; visible: root.hint !== ""; Layout.fillWidth: true; text: root.hint; role: "caption"; dim: true; wrapMode: Text.WordWrap; Accessible.ignored: true }
            Label { objectName: "partError_" + root.partId; visible: root.state === "failed" && root.error !== ""; Layout.fillWidth: true; text: root.error; role: "caption"; wrapMode: Text.WordWrap; Accessible.ignored: true }
        }
        Button {
            objectName: "partInstall_" + root.partId
            visible: root.state !== "ok" && (root.canInstall || root.busy)
            text: root.busy ? qsTr("Installing") : root.state === "failed" ? qsTr("Try again") : qsTr("Install")
            iconName: "download"
            variant: "secondary"
            busy: root.busy
            enabled: root.canInstall && !root.busy
            onClicked: root.installRequested()
        }
        Badge {
            visible: root.state === "ok" || !root.canInstall && !root.busy
            text: root.stateText
            icon: root.state === "ok" ? "check_circle" : root.state === "failed" ? "error" : "info"
            tone: root.state === "ok" ? "success" : root.state === "failed" ? "danger" : "neutral"
        }
    }
    Rectangle {
        visible: !root.last
        anchors.bottom: parent.bottom
        x: Theme.sp.lg; width: parent.width - Theme.sp.lg * 2; height: 1
        color: Theme.hc ? Theme.text : Theme.stroke
    }
}
