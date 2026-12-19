import QtQuick
import QtQuick.Layouts
import ".."

// Surface card. state: normal|working|error|done (property: status). urgency: low|normal|high (high = 3 px start bar,
// never auto-fades). Optional auto-fade pauses while hovered or focused.
FocusScope {
    id: root
    property string title: ""
    property string subtitle: ""
    property string icon: ""
    property string status: "normal"
    property string urgency: "normal"
    property string summary: ""            // spoken description
    property bool autoFade: false
    property int fadeMs: 6000
    property bool paused: hover.hovered || root.activeFocus
    default property alias body: bodyCol.data
    property alias actions: actionRow.data
    property alias trailing: trailRow.data
    signal faded()
    implicitWidth: Theme.stackW
    implicitHeight: col.implicitHeight + Theme.cardPad * 2
    Accessible.role: urgency === "high" ? Accessible.AlertMessage : Accessible.Grouping
    Accessible.name: title
    Accessible.description: summary

    readonly property color statusColor: status === "error" ? Theme.danger : status === "done" ? Theme.success
        : status === "working" ? Theme.accentText : Theme.textDim
    readonly property string statusIcon: status === "error" ? "error" : status === "done" ? "check_circle" : icon

    Elevation { level: 1; radius: Theme.r.md; visible: false }
    Rectangle {
        id: face
        anchors.fill: parent
        radius: Theme.r.md
        color: Theme.surface
        border.width: 1
        border.color: root.status === "error" ? Theme.tint(Theme.danger, 0.6) : Theme.hc ? Theme.text : Theme.stroke
        clip: true
        Rectangle {
            visible: root.urgency === "high"
            width: 3; height: parent.height
            x: LayoutMirroring.enabled ? parent.width - 3 : 0
            color: root.status === "error" ? Theme.danger : Theme.warning
        }
    }
    ColumnLayout {
        id: col
        anchors.fill: parent
        anchors.margins: Theme.cardPad
        spacing: 12
        RowLayout {
            visible: root.title !== "" || root.icon !== ""
            Layout.fillWidth: true
            spacing: 12
            Icon { visible: root.statusIcon !== ""; name: root.statusIcon; size: 20; color: root.statusColor; Layout.alignment: Qt.AlignTop }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                Label { Layout.fillWidth: true; text: root.title; role: "bodyStrong" }
                Label { visible: root.subtitle !== ""; Layout.fillWidth: true; text: root.subtitle; role: "caption"; dim: true }
            }
            Row { id: trailRow; spacing: 4; Layout.alignment: Qt.AlignTop }
        }
        ColumnLayout { id: bodyCol; Layout.fillWidth: true; spacing: 8 }
        RowLayout { id: actionRow; visible: children.length > 0; Layout.fillWidth: true; spacing: 8 }
    }
    HoverHandler { id: hover }
    Timer {
        id: fade
        interval: root.fadeMs
        running: root.autoFade && root.urgency !== "high" && !root.paused && root.visible
        repeat: false
        onTriggered: root.faded()
    }
    onPausedChanged: if (paused) fade.stop()
}
