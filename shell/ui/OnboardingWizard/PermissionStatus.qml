import QtQuick
import QtQuick.Layouts

// PermissionStatus: one small status row for a permission. Reused by Settings > Setup.
// Icon tile, title, one-line detail, a word plus glyph for the state (never colour alone), and one button.
//
// Colour, size and radius come from Look; icons from Glyph, text from Txt, the button from Btn.
Item {
    id: root
    property string permId: "mic"
    property string status: "unknown"      // granted | denied | unknown
    property string title: ""
    property string detail: ""
    property bool optional: false
    property bool divider: true
    signal fix()                           // Fix (denied) or Check (unknown)

    readonly property var icons: ({
        "mic": "mic", "input_control": "ads_click", "screen_capture": "screenshot_monitor", "notifications": "notifications"
    })
    readonly property var names: ({
        "mic": qsTr("Microphone"), "input_control": qsTr("Click and type"),
        "screen_capture": qsTr("Screen capture"), "notifications": qsTr("Notifications")
    })
    readonly property color tone: status === "granted" ? Look.cyan : status === "denied" ? Look.amber : Look.dim
    readonly property string word: status === "granted" ? qsTr("Allowed")
        : status === "denied" ? (optional ? qsTr("Off") : qsTr("Needs attention")) : qsTr("Not checked")
    readonly property string wordGlyph: status === "granted" ? "check" : status === "denied" ? "warning" : "remove"
    readonly property string iconName: icons[permId] ? icons[permId] : "info"
    readonly property string label: title !== "" ? title : (names[permId] ? names[permId] : permId)

    implicitWidth: 400
    implicitHeight: row.implicitHeight + 24
    Accessible.role: Accessible.Grouping
    Accessible.name: label + ": " + word
    Accessible.description: detail

    RowLayout {
        id: row
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
        spacing: 12
        Rectangle {
            implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
            color: root.status === "granted" ? Qt.alpha(Look.cyan, 0.16) : root.status === "denied" ? Qt.alpha(Look.amber, 0.14) : Look.tile
            border.width: 1
            border.color: root.status === "granted" ? Qt.alpha(Look.cyan, 0.28) : root.status === "denied" ? Qt.alpha(Look.amber, 0.28) : Look.tileLine
            Glyph {
                anchors.centerIn: parent
                name: root.iconName
                size: 20
                color: root.status === "unknown" ? Look.ink : root.tone
            }
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 1
            Txt { Layout.fillWidth: true; role: "step"; text: root.label }
            Txt { visible: root.detail !== ""; Layout.fillWidth: true; role: "detail"; text: root.detail }
        }
        RowLayout {
            spacing: 5
            Layout.alignment: Qt.AlignVCenter
            Glyph { name: root.wordGlyph; size: 16; color: root.tone }
            Txt {
                role: "detail"
                color: root.tone
                wrapMode: Text.NoWrap
                text: root.word
                Accessible.ignored: true
            }
        }
        Btn {
            visible: root.status !== "granted"
            selected: true
            accent: root.status === "denied" ? Look.amber : Look.ink
            implicitHeight: 32
            text: root.status === "denied" ? qsTr("Fix") : qsTr("Check")
            Accessible.name: text + " " + root.label
            Layout.alignment: Qt.AlignVCenter
            onClicked: root.fix()
        }
    }
    Rectangle {
        visible: root.divider
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 1; color: Look.hairline
    }
}
