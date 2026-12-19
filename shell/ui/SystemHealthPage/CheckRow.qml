import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One diagnose check: status glyph + message (+ fix hint) + Fix. Glyph shape differs for ok and failed, never colour alone.
// Focusable as a single stop; Enter or F runs the fix when there is one.
FocusScope {
    id: root
    property string checkId: ""
    property string message: ""
    property bool ok: true
    property string fix: ""
    property bool fixing: false
    property bool last: false
    property int pos: 0
    property int count: 0
    signal fixRequested()
    readonly property bool hasFix: !ok && fix !== ""
    readonly property bool fixIsSentence: /\s/.test(fix)
    implicitWidth: 320
    implicitHeight: Math.max(Theme.rowH + 8, row.implicitHeight + Theme.sp.md * 2)
    activeFocusOnTab: true
    Accessible.role: Accessible.ListItem
    Accessible.name: (ok ? qsTr("Passed. ") : qsTr("Failed. ")) + message
    Accessible.description: (fix !== "" && !ok ? qsTr("Fix available: %1. ").arg(fix) : "") + qsTr("%1 of %2").arg(pos + 1).arg(count)
    Accessible.onPressAction: if (hasFix && !fixing) fixRequested()
    Keys.onReturnPressed: if (hasFix && !fixing) fixRequested()
    Keys.onEnterPressed: if (hasFix && !fixing) fixRequested()

    Rectangle {
        anchors.fill: parent; anchors.margins: 2
        radius: Theme.r.sm
        color: Qt.alpha(Theme.text, hov.hovered ? 0.04 : 0)
    }
    HoverHandler { id: hov }
    property bool visualFocus: activeFocus
    FocusRing { target: root }

    RowLayout {
        id: row
        anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Theme.sp.lg; anchors.rightMargin: Theme.sp.lg
        spacing: Theme.sp.md
        Icon {
            Layout.alignment: Qt.AlignTop
            Layout.topMargin: 0
            name: root.ok ? "check_circle" : "error"
            size: 20
            color: root.ok ? Theme.success : Theme.danger
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: 2
            Label { Layout.fillWidth: true; text: root.message; Accessible.ignored: true }
            Label {
                id: hint
                visible: root.hasFix && root.fixIsSentence
                Layout.fillWidth: true
                text: root.fix; role: "caption"; dim: true; Accessible.ignored: true
            }
        }
        Button {
            visible: root.hasFix
            Layout.alignment: Qt.AlignVCenter
            text: root.fixing ? qsTr("Fixing") : qsTr("Fix")
            variant: "secondary"
            busy: root.fixing
            enabled: !root.fixing
            Accessible.name: qsTr("Fix: %1").arg(root.message)
            onClicked: root.fixRequested()
        }
    }
    Rectangle {
        visible: !root.last
        anchors.bottom: parent.bottom
        x: Theme.sp.lg; width: parent.width - Theme.sp.lg * 2; height: 1
        color: Theme.hc ? Theme.text : Theme.stroke
    }
}
