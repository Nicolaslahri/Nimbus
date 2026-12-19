// The Presence pill: shown while Nimbus watches for you stepping away. It sits beside the red camera pill (which is the
// one that says the camera is on); this one says what the watch is for. Click opens the Presence card. The daemon repeats
// its state once a second; after 3 s of silence the pill hides itself, so a dead daemon can never leave it showing.
import QtQuick

Rectangle {
    id: pill
    required property var ui          // the shell root: ui.presence (last "presence" event), ui.presenceSeen (ms)
    property int pillHeight: 44
    property bool open: false
    signal activated()

    readonly property var pres: ui.presence || ({})
    readonly property color tone: ui.cyan
    property real now: Date.now()
    readonly property bool live: pres.active === true && now - ui.presenceSeen < 3000
    readonly property string stateText: pres.state === "paused" ? "Paused" : pres.state === "away" ? "Away" : pres.state === "call" ? "On a call" : "Watching"

    Timer { running: pill.pres.active === true; interval: 500; repeat: true; onTriggered: pill.now = Date.now() }

    visible: live
    height: pillHeight; radius: 18
    width: row.implicitWidth + 28
    color: Qt.tint("#161827", Qt.alpha(tone, open ? 0.18 : hover.hovered ? 0.13 : 0.06))
    border.color: open ? Qt.alpha(tone, 0.74) : Qt.alpha(tone, hover.hovered ? 0.55 : 0.25)
    Behavior on color { ColorAnimation { duration: 160 } }
    Behavior on border.color { ColorAnimation { duration: 180 } }
    Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
    HoverHandler { id: hover }
    Accessible.role: Accessible.Button
    Accessible.name: "Presence, " + stateText + ". " + (pres.caption || "Pauses when you step away")

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 9
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "person"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: pill.tone
        }
        Column {
            anchors.verticalCenter: parent.verticalCenter
            spacing: 0
            Text {
                text: "Presence"
                font.family: pill.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: pill.ui.ink
            }
            Text {
                text: pill.pres.caption || "Pauses when you step away"
                font.family: pill.ui.sans; font.pixelSize: 12; color: pill.ui.dim
            }
        }
    }
    MouseArea {
        anchors.fill: parent; cursorShape: Qt.PointingHandCursor
        onClicked: pill.activated()
    }
}
