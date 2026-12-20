// The camera-in-use bead: a small dot beside the orb, on whenever any camera feature holds the camera, hidden when nothing does.
// Pink-red while frames stay on this computer, amber while they go to a cloud model. Hover or click opens a small capsule that
// names the feature(s) and offers Stop (stops what holds the camera; the Camera off switch in Settings is a separate thing).
// Fed by the daemon's "camera" event through ui.camera / ui.cameraSeen (both hosts keep them); the daemon repeats the event once a
// second while the camera is held, so 3 s of silence means it is off (a dead daemon can never leave the dot wrong).
import QtQuick

Item {
    id: cb
    required property var ui
    property real cx: 0
    property real cy: 0
    property real r: 92
    property string family: "sans-serif"
    property bool hc: false
    property bool offscreen: false
    property real clock: 0
    signal stopRequested()

    readonly property var cam: ui.camera || ({})
    readonly property bool cloud: cam.level === "cloud"
    readonly property color tone: cloud ? "#ffca89" : "#ff6b81"
    property real now: Date.now()
    readonly property bool live: cam.active === true && cam.killed !== true && now - (ui.cameraSeen || 0) < 3000
    readonly property var feats: cam.features || []
    readonly property string title: feats.length === 1 ? ui.cameraTitle(feats[0]) : feats.length + " features"
    readonly property string where: cloud ? "frames go to a cloud model" : "frames stay on this computer"
    property bool pinned: false                       // a click keeps the capsule open
    readonly property bool open: live && (pinned || beadHover.hovered || capHover.hovered)
    Timer { running: cb.cam.active === true; interval: 500; repeat: true; onTriggered: cb.now = Date.now() }
    onLiveChanged: if (!live) pinned = false

    readonly property real ang: 52 * Math.PI / 180        // low right of the orb: the toast sits above, the satellites to the left
    readonly property real bx: cx + Math.cos(ang) * (r + 18)
    readonly property real by: cy + Math.sin(ang) * (r + 18)
    readonly property bool toRight: bx + 24 + cap.width < (parent ? parent.width : 1e9)

    // where clicks land (the host's click-through mask): the bead, and the capsule while it is open
    property alias hitBox: hitBoxItem
    Item {
        id: hitBoxItem
        readonly property real x0: cb.open ? Math.min(hit.x, cap.x) : hit.x
        readonly property real x1: cb.open ? Math.max(hit.x + hit.width, cap.x + cap.width) : hit.x + hit.width
        x: x0; y: cb.open ? Math.min(hit.y, cap.y) : hit.y
        width: cb.live ? x1 - x0 : 0
        height: cb.live ? (cb.open ? Math.max(hit.y + hit.height, cap.y + cap.height) - y : hit.height) : 0
    }
    visible: live

    Rectangle {
        id: hit
        x: cb.bx - 13; y: cb.by - 13; width: 26; height: 26; radius: 13
        color: "transparent"
        Accessible.role: Accessible.Button
        Accessible.name: "Camera in use by " + cb.title + ", " + cb.where + ". Click for Stop."
        Accessible.onPressAction: cb.pinned = !cb.pinned
        HoverHandler { id: beadHover; cursorShape: Qt.PointingHandCursor }
        TapHandler { onTapped: cb.pinned = !cb.pinned }
        Rectangle {
            id: dot
            objectName: "cameraBeadDot"
            anchors.centerIn: parent; width: 11; height: 11; radius: 5.5; color: cb.tone
            border.width: cb.hc ? 2 : 0; border.color: "#ffffff"
            SequentialAnimation on opacity {
                running: cb.visible && !cb.offscreen; loops: Animation.Infinite
                NumberAnimation { from: 1; to: 0.4; duration: 700; easing.type: Easing.OutCubic }
                NumberAnimation { from: 0.4; to: 1; duration: 700; easing.type: Easing.OutCubic }
            }
        }
        Rectangle { anchors.centerIn: parent; width: 19; height: 19; radius: 9.5; color: "transparent"; border.width: 1; border.color: Qt.alpha(cb.tone, 0.5) }
    }

    Rectangle {
        id: cap
        objectName: "cameraBeadCapsule"
        visible: cb.open
        height: 36; radius: 18; width: row.implicitWidth + 26
        x: cb.toRight ? cb.bx + 22 : cb.bx - 22 - width
        y: cb.by - height / 2
        color: cb.hc ? "#000000" : "#eb0a0b10"; border.width: cb.hc ? 2 : 1; border.color: cb.hc ? "#ffffff" : Qt.alpha(cb.tone, 0.4)
        HoverHandler { id: capHover }
        Row {
            id: row
            anchors.centerIn: parent; spacing: 9
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Camera on  ·  " + cb.title
                color: "#ffffff"; font.family: cb.family; font.pixelSize: 14
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: cb.where
                color: cb.cloud ? cb.tone : (cb.hc ? "#ffffff" : "#8b91a8"); font.family: cb.family; font.pixelSize: 12
            }
            Rectangle {
                objectName: "cameraBeadStop"
                anchors.verticalCenter: parent.verticalCenter
                width: st.implicitWidth + 20; height: 26; radius: 13
                color: cb.hc ? "#ffffff" : stopHover.containsMouse ? Qt.alpha(cb.tone, 0.32) : Qt.alpha(cb.tone, 0.18)
                Accessible.role: Accessible.Button
                Accessible.name: "Stop the camera"
                Accessible.onPressAction: cb.stopRequested()
                Text { id: st; anchors.centerIn: parent; text: "Stop"; color: cb.hc ? "#000000" : Qt.lighter(cb.tone, 1.3); font.family: cb.family; font.pixelSize: 13; font.weight: Font.Medium }
                MouseArea { id: stopHover; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: { cb.stopRequested(); cb.pinned = false } }
            }
        }
    }
}
