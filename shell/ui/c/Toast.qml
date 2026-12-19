import QtQuick
import QtQuick.Layouts
import ".."

// Transient message with one optional action ("Undo", "Reveal file"). 8 s, hover pauses, Esc dismisses.
FocusScope {
    id: root
    property string text: ""
    property string icon: "info"
    property string tone: "neutral"         // neutral success warning danger
    property string actionText: ""
    property int timeout: 8000
    property bool assertive: false
    signal action()
    signal dismissed()
    implicitWidth: Math.min(480, Math.max(320, row.implicitWidth + 32))
    implicitHeight: Math.max(48, row.implicitHeight + 16)
    Accessible.role: assertive ? Accessible.AlertMessage : Accessible.Notification
    Accessible.name: text
    Keys.onEscapePressed: dismissed()
    Elevation { level: 2; radius: Theme.r.md }
    Rectangle {
        anchors.fill: parent; radius: Theme.r.md
        color: Theme.surfaceRaised
        border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong
    }
    RowLayout {
        id: row
        anchors.fill: parent; anchors.leftMargin: 16; anchors.rightMargin: 8
        spacing: 12
        Icon { name: root.icon; size: 20; color: Theme.tone(root.tone) }
        Label { Layout.fillWidth: true; text: root.text; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight }
        Button { visible: root.actionText !== ""; text: root.actionText; variant: "subtle"; onClicked: root.action() }
        IconButton { iconName: "close"; tip: qsTr("Dismiss"); onClicked: root.dismissed() }
    }
    HoverHandler { id: hv }
    Timer { interval: root.timeout; running: root.visible && !hv.hovered && !root.activeFocus && root.timeout > 0; onTriggered: root.dismissed() }
    opacity: 0
    Component.onCompleted: opacity = 1
    Behavior on opacity { NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }
    transform: Translate { y: root.opacity < 1 && !Motion.reduced ? Motion.rise * (1 - root.opacity) : 0 }
}
