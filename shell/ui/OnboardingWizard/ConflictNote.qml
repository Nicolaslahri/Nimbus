import QtQuick
import QtQuick.Layouts

// ConflictNote: "<Ctrl+Space> is used by <Windows>. Pick another." plus one free alternative as a chip. A conflict is never
// silent. Amber is for caution (a taken shortcut); a failed registration is danger red. Look tokens only.
//
//   ConflictNote { combo: r.combo; conflictWith: r.conflict_with; detail: r.detail; alternative: r.alternative
//                  code: r.code; osName: root.osName; onPick: (c) => ... }
Rectangle {
    id: root
    property string combo: ""
    property string conflictWith: ""
    property string detail: ""
    property string alternative: ""
    property string code: "hotkey_conflict"
    property string osName: "linux"
    signal pick(string chord)

    readonly property bool failed: code === "hotkey_register_failed"
    readonly property color tone: failed ? Look.danger : Look.amber
    readonly property string headline: conflictWith !== ""
        ? qsTr("%1 is used by %2. Pick another.").arg(display(combo)).arg(conflictWith)
        : detail !== "" ? display(detail) : qsTr("%1 cannot be used. Pick another.").arg(display(combo))
    readonly property bool showDetail: conflictWith !== "" && detail !== "" && detail !== headline

    function display(c) { return osName === "windows" ? c.replace(/Super/g, "Win") : c }

    implicitWidth: 560
    implicitHeight: col.implicitHeight + 28
    radius: Look.rTile
    color: Qt.alpha(tone, 0.07)
    border.width: 1
    border.color: Qt.alpha(tone, 0.38)
    Accessible.role: Accessible.AlertMessage
    Accessible.name: headline
    Accessible.description: alternative !== "" ? qsTr("Suggested instead: %1").arg(alternative) : ""

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
        spacing: 10

        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Rectangle {
                Layout.alignment: Qt.AlignTop
                implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                color: Qt.alpha(root.tone, 0.16)
                Glyph { anchors.centerIn: parent; name: "warning"; size: 20; color: root.tone }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Txt { Layout.fillWidth: true; role: "step"; text: root.headline; Accessible.ignored: true }
                Txt { Layout.fillWidth: true; visible: root.showDetail; role: "detail"; text: root.display(root.detail); Accessible.ignored: true }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: root.alternative !== ""
            spacing: 10
            Txt { role: "detail"; text: qsTr("Try this one instead"); Layout.alignment: Qt.AlignVCenter }
            // The Chip: 28 px pill, hairline outline; cyan on hover and focus.
            Rectangle {
                id: chip
                implicitHeight: 28
                implicitWidth: chipRow.implicitWidth + 24
                radius: height / 2
                color: chipMouse.containsMouse || chip.activeFocus ? Qt.alpha(Look.cyan, 0.13) : "transparent"
                border.width: 1
                border.color: chip.activeFocus ? Look.cyan : Qt.alpha(Look.cyan, 0.5)
                activeFocusOnTab: true
                Accessible.role: Accessible.Button
                Accessible.name: qsTr("Use %1").arg(root.display(root.alternative))
                Accessible.focusable: true
                Accessible.onPressAction: root.pick(root.alternative)
                Keys.onReturnPressed: function (e) { root.pick(root.alternative); e.accepted = true }
                Keys.onSpacePressed: function (e) { root.pick(root.alternative); e.accepted = true }
                Row {
                    id: chipRow
                    anchors.centerIn: parent
                    spacing: 6
                    Glyph { name: "keyboard"; size: 16; color: Look.cyan; anchors.verticalCenter: parent.verticalCenter }
                    Text {
                        text: root.display(root.alternative)
                        color: Look.cyan
                        font.family: Look.sans; font.pixelSize: Look.sizeDetail; font.weight: Font.Medium
                        renderType: Text.NativeRendering
                        anchors.verticalCenter: parent.verticalCenter
                        Accessible.ignored: true
                    }
                }
                MouseArea {
                    id: chipMouse
                    anchors.fill: parent
                    hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor
                    onClicked: { chip.forceActiveFocus(); root.pick(root.alternative) }
                }
            }
            Item { Layout.fillWidth: true }
        }
    }
}
