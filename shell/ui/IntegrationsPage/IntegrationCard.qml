import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One integration (MCP server, REST connector, service). Header row is a button that expands the body.
// Keyboard: Tab to the header, Enter / Space expands, the trailing controls are their own tab stops.
Rectangle {
    id: root
    property string title: ""
    property string subtitle: ""
    property string icon: "extension"
    property string status: "idle"
    property string statusText: ""
    property string errorText: ""            // one plain sentence, shown under the header while collapsed too
    property bool expanded: false
    property int pos: -1
    property int count: 0
    default property alias body: bodyCol.data
    property alias trailing: trail.data
    property alias headerExtras: extras.data
    Row { id: extras; spacing: 8; parent: head.stacked ? extrasBelow : extrasBeside }
    signal toggleExpanded()
    implicitHeight: col.implicitHeight
    radius: Theme.r.md
    color: Theme.surface
    border.width: 1
    border.color: Theme.hc ? Theme.text : Theme.stroke
    Accessible.role: Accessible.Grouping
    Accessible.name: title

    ColumnLayout {
        id: col
        anchors.left: parent.left; anchors.right: parent.right
        spacing: 0

        T.Control {
            id: head
            Layout.fillWidth: true
            readonly property bool stacked: width < 700     // narrow window: badges go under the name so it is not cut
            implicitHeight: Math.max(60, Theme.rowH + 16, headRow.implicitHeight + 24)
            focusPolicy: Qt.StrongFocus
            hoverEnabled: true
            Accessible.role: Accessible.Button
            Accessible.name: root.title
            Accessible.description: (root.subtitle !== "" ? root.subtitle + ". " : "") + (root.statusText !== "" ? root.statusText : root.status)
                + ". " + (root.expanded ? qsTr("Expanded") : qsTr("Collapsed"))
                + (root.pos >= 0 && root.count > 0 ? ". " + qsTr("%1 of %2").arg(root.pos + 1).arg(root.count) : "")
            Accessible.onPressAction: root.toggleExpanded()
            Keys.onReturnPressed: root.toggleExpanded()
            Keys.onEnterPressed: root.toggleExpanded()
            Keys.onSpacePressed: root.toggleExpanded()
            Rectangle {
                anchors.fill: parent
                radius: Theme.r.md
                color: Qt.alpha(Theme.text, tap.pressed ? 0.07 : hov.hovered ? 0.04 : 0)
                Behavior on color { ColorAnimation { duration: Motion.fast } }
            }
            RowLayout {
                id: headRow
                anchors.fill: parent
                anchors.leftMargin: 16; anchors.rightMargin: 12
                spacing: 12
                Rectangle {
                    implicitWidth: 32; implicitHeight: 32; radius: Theme.r.sm
                    color: Theme.surfaceRaised
                    Icon { anchors.centerIn: parent; name: root.icon; size: 20; color: Theme.textDim }
                }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 0
                    Label { Layout.fillWidth: true; text: root.title; role: "bodyStrong"; wrapMode: Text.NoWrap; elide: Text.ElideRight }
                    Label { Layout.fillWidth: true; visible: root.subtitle !== ""; text: root.subtitle; role: "caption"; dim: true
                        wrapMode: Text.NoWrap; elide: Text.ElideRight }
                    Item { id: extrasBelow; visible: head.stacked && extras.children.length > 0; Layout.topMargin: 4
                        Layout.fillWidth: true; implicitHeight: extras.implicitHeight }
                }
                Item { id: extrasBeside; visible: !head.stacked; implicitWidth: extras.implicitWidth; implicitHeight: extras.implicitHeight
                    Layout.alignment: Qt.AlignVCenter }
                StatusMark { status: root.status; text: root.statusText; Layout.alignment: Qt.AlignVCenter; Layout.preferredWidth: 120 }
                Row { id: trail; spacing: 8; Layout.alignment: Qt.AlignVCenter }
                Icon {
                    name: "expand_more"; size: 20; color: Theme.textFaint
                    rotation: root.expanded ? 180 : 0
                    Behavior on rotation { NumberAnimation { duration: Motion.fast } }
                }
            }
            FocusRing { target: head; radius: Theme.r.md; gap: 0 }
            HoverHandler { id: hov; cursorShape: Qt.PointingHandCursor }
            TapHandler { id: tap; onTapped: { head.forceActiveFocus(Qt.MouseFocusReason); root.toggleExpanded() } }
        }

        // inline error: one sentence, visible without expanding
        RowLayout {
            visible: root.errorText !== ""
            Layout.fillWidth: true; Layout.leftMargin: 60; Layout.rightMargin: 16; Layout.bottomMargin: 10
            spacing: 6
            Icon { name: "error"; size: 16; color: Theme.danger; Layout.alignment: Qt.AlignTop; Layout.topMargin: 1 }
            Label { Layout.fillWidth: true; text: root.errorText; role: "caption"; color: Theme.danger }
        }

        Rectangle { visible: root.expanded; Layout.fillWidth: true; implicitHeight: 1; color: Theme.hc ? Theme.text : Theme.stroke }
        ColumnLayout {
            id: bodyCol
            visible: root.expanded
            Layout.fillWidth: true
            Layout.margins: 16
            spacing: 12
        }
    }
}
