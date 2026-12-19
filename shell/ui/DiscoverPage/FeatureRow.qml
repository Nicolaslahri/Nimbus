import QtQuick
import QtQuick.Layouts
import "../OnboardingWizard"

// One feature in Settings > Discover: icon tile, title, one sentence, "Try it" (runs a real example) and a
// per-feature "Off" switch that stops the tips for it.
//
//   item  {id, title, body, icon, action: {label, cmd, payload}, off, tried}
//   Out   tryIt(item)    host sends item.action.cmd with item.action.payload
//         setOff(id, bool)
// Look names used: tile, tileLine, cyan, ink, dim, hairline, rTileSmall, tileSize, gap, gapSmall.
FocusScope {
    id: root
    property var item: ({})
    property bool divider: true
    readonly property bool off: !!item.off
    readonly property bool narrow: width > 0 && width < 480

    signal tryIt(var item)
    signal setOff(string id, bool off)

    implicitWidth: 600
    implicitHeight: grid.implicitHeight + 28
    Accessible.role: Accessible.ListItem
    Accessible.name: item.title || ""
    Accessible.description: (item.body || "") + (off ? " " + qsTr("Tips are off.") : "")

    GridLayout {
        id: grid
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 0; topMargin: 14 }
        columns: root.narrow ? 2 : 3
        columnSpacing: Look.gap
        rowSpacing: Look.gapSmall

        Rectangle {
            Layout.row: 0; Layout.column: 0
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: Look.tileSize; Layout.preferredHeight: Look.tileSize
            radius: Look.rTileSmall
            color: Look.tile
            border.width: 1; border.color: Look.tileLine
            Glyph {
                anchors.centerIn: parent
                name: root.item.icon || "bolt"
                size: 18
                color: root.off ? Look.dim : Look.cyan
            }
        }

        ColumnLayout {
            Layout.row: 0; Layout.column: 1
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: 2
            RowLayout {
                spacing: 8
                Txt {
                    Layout.fillWidth: true
                    role: "step"
                    text: root.item.title || ""
                    opacity: root.off ? 0.6 : 1
                }
                Glyph {
                    visible: !!root.item.tried
                    name: "check"
                    size: 16
                    color: Look.cyan
                    Accessible.ignored: false
                    Accessible.name: qsTr("Tried")
                }
            }
            Txt {
                Layout.fillWidth: true
                role: "detail"
                text: root.item.body || ""
                opacity: root.off ? 0.6 : 1
            }
            Txt {
                visible: root.off
                role: "fine"
                text: qsTr("Tips for this are off.")
            }
        }

        RowLayout {
            Layout.row: root.narrow ? 1 : 0
            Layout.column: root.narrow ? 1 : 2
            Layout.alignment: Qt.AlignTop | Qt.AlignRight
            spacing: 4
            Btn {
                id: tryBtn
                selected: true
                enabled: !root.off && !!root.item.action
                opacity: enabled ? 1 : 0.4
                text: qsTr("Try it")
                focus: true
                onClicked: root.tryIt(root.item)
            }
            Btn {
                id: offBtn
                text: qsTr("Off")
                selected: root.off
                hint: root.off ? qsTr("Turn tips back on for %1").arg(root.item.title || "") : qsTr("Turn tips off for %1").arg(root.item.title || "")
                accent: Look.dim
                Accessible.checkable: true
                Accessible.checked: root.off
                onClicked: root.setOff(root.item.id, !root.off)
            }
        }
    }

    Rectangle {
        visible: root.divider
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 1
        color: Look.tileLine
    }
}
