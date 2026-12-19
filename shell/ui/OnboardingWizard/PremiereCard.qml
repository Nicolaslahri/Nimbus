import QtQuick
import QtQuick.Layouts
import "."

// Premiere half of the Connect step. StepConnect shows it ONLY when detection says Premiere exists: `detected`
// drives visible and enabled, so an absent Premiere takes no room and no focus.
//
// phase: install | installing | restart | connected | error
Rectangle {
    id: root
    objectName: "premiereCard"
    property bool detected: false
    property string phase: "install"
    property var error: null              // {code, detail}
    property bool primaryAction: true     // one primary per screen: StepConnect says whether this card owns it
    signal install()
    signal recheck()
    signal fix(string command)

    readonly property bool done: phase === "connected"

    visible: detected
    enabled: detected
    implicitWidth: Look.cardWidth - 2 * Look.pad
    implicitHeight: detected ? col.implicitHeight + 32 : 0
    radius: Look.rTile
    color: Look.tile
    border.width: 1
    border.color: done ? Qt.alpha(Look.cyan, 0.4) : Look.tileLine
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Premiere Pro")
    Accessible.description: done ? qsTr("Connected") : qsTr("Not connected")

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 16 }
        spacing: 12
        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Rectangle {
                Layout.alignment: Qt.AlignTop
                implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                color: root.done ? Qt.alpha(Look.cyan, 0.16) : Look.tile
                Glyph { anchors.centerIn: parent; name: root.done ? "check" : "movie_edit"; size: 20; color: root.done ? Look.cyan : Look.ink }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Txt { Layout.fillWidth: true; role: "step"
                      text: root.done ? qsTr("Premiere panel connected.") : qsTr("Add Nimbus to Premiere Pro.") }
                Txt { Layout.fillWidth: true; role: "detail"
                      text: root.done ? qsTr("Try “add a marker” inside Premiere.")
                          : root.phase === "restart" ? qsTr("Restart Premiere if it was open.")
                          : root.phase === "installing" ? qsTr("Installing the panel.")
                          : qsTr("Lets Nimbus edit your timeline by voice.") }
            }
        }
        ErrorPanel {
            visible: root.phase === "error" && root.error !== null
            Layout.fillWidth: true
            code: root.error ? root.error.code : "premiere_install_failed"
            detail: root.error ? (root.error.detail || "") : ""
            primaryFix: root.primaryAction
            onFix: (command) => root.fix(command)
        }
        Btn {
            visible: root.phase === "install" || root.phase === "installing"
            primary: root.primaryAction
            selected: !root.primaryAction
            text: qsTr("Install panel")
            iconName: "download"
            busy: root.phase === "installing"
            onClicked: if (root.phase !== "installing") root.install()
        }
        Btn { visible: root.phase === "restart"; text: qsTr("Check again"); iconName: "refresh"; onClicked: root.recheck() }
    }

    opacity: 0
    scale: Look.arriveScale
    Component.onCompleted: arrive.start()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: root; property: "opacity"; to: 1; duration: Look.arrive }
        NumberAnimation { target: root; property: "scale"; to: 1; duration: Look.pop; easing.type: Easing.OutCubic }
    }
}
