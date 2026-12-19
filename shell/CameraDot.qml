// The camera pill: shown only while a camera feature is reading frames. A pulsing dot says it is on (danger pink-red
// while frames stay on this computer, amber while they go to a cloud model), the label names the feature. Click opens
// the Camera card with its "Camera off" button. The daemon repeats its state once a second; if that goes quiet for 3 s
// the pill hides itself, so a dead daemon can never leave a dot on (or off) that is wrong.
import QtQuick

Rectangle {
    id: pill
    required property var ui          // the shell root: ui.camera (last "camera" event), ui.cameraSeen (ms), ui.cameraTitle(id)
    property int pillHeight: 48       // the Island strip is 44 high, the Windows bar column 48
    property bool open: false
    signal activated()

    readonly property var cam: ui.camera || ({})
    readonly property bool cloud: cam.level === "cloud"
    // Amber is otherwise reserved for Drive. The camera pill is the one allowed exception: "frames are leaving this
    // computer" has to look different from "the camera is on" at a glance.
    readonly property color tone: cloud ? "#ffca89" : ui.danger
    property real now: Date.now()
    readonly property bool live: cam.active === true && now - ui.cameraSeen < 3000
    readonly property var feats: cam.features || []
    readonly property string title: feats.length === 1 ? ui.cameraTitle(feats[0]) : feats.length + " features"

    Timer { running: pill.cam.active === true; interval: 500; repeat: true; onTriggered: pill.now = Date.now() }

    visible: live
    height: pillHeight; radius: 18
    width: row.implicitWidth + 28
    color: Qt.tint("#161827", Qt.alpha(tone, open ? 0.18 : hover.hovered ? 0.13 : 0.06))
    border.color: open ? Qt.alpha(tone, 0.74) : ui.hairline
    Behavior on color { ColorAnimation { duration: 160 } }
    Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
    HoverHandler { id: hover }
    Accessible.role: Accessible.Button
    Accessible.name: "Camera on for " + title + (cloud ? ", frames go to a cloud model" : ", frames stay on this computer")

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 9
        Rectangle {
            id: dot
            width: 8; height: 8; radius: 4; color: pill.tone
            anchors.verticalCenter: parent.verticalCenter
            SequentialAnimation on opacity {
                running: pill.visible; loops: Animation.Infinite
                NumberAnimation { from: 1; to: 0.35; duration: 600; easing.type: Easing.OutCubic }
                NumberAnimation { from: 0.35; to: 1; duration: 600; easing.type: Easing.OutCubic }
            }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "videocam"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: pill.tone
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: "Camera"
            font.family: pill.ui.sans; font.pixelSize: 13; color: pill.cloud ? pill.tone : pill.ui.dim
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: pill.title
            width: Math.min(implicitWidth, 190); elide: Text.ElideRight
            font.family: pill.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold
            color: pill.cloud ? pill.tone : pill.ui.ink
        }
    }
    MouseArea {
        anchors.fill: parent; cursorShape: Qt.PointingHandCursor
        onClicked: pill.activated()
    }
}
