// Gestures on screen: the cyan "Gestures armed" pill, the progress ring that fills while a sign is held (so the user can
// lower their hand to bail), and a short caption after something fires ("Thumbs up: confirmed"), in the same style as the
// pointer caption (CursorGuide). Driven by the daemon's "gesture" events; it keeps no history and hides itself, so a
// quiet daemon can never leave it on screen: the ring after 0.5 s without progress, the pill when its 8 s are up.
import QtQuick
import QtQuick.Shapes

Row {
    id: hud
    required property var ui          // the shell root: ui.gesture (last "gesture" event; a new object each time)
    property int pillHeight: 44       // the Island strip is 44 high, the Windows bar column 48
    spacing: 8

    property real now: Date.now()
    property real armedUntil: 0
    property real ringSeen: 0
    property real ringProgress: 0
    property string ringGesture: ""
    property bool ringArming: false
    property string caption: ""
    property string tone: "ok"
    property real captionUntil: 0

    readonly property bool armed: armedUntil > now
    readonly property bool ringLive: ringProgress > 0 && now - ringSeen < 500
    readonly property bool captionLive: caption !== "" && captionUntil > now
    readonly property color cyan: ui.cyan
    readonly property var icons: ({ thumbs_up: "thumb_up", thumbs_down: "thumb_down", open_palm: "front_hand",
                                    fist: "volume_off", point_up: "skip_next", peace: "skip_previous" })

    visible: armed || ringLive || captionLive
    height: pillHeight

    Connections {
        target: hud.ui
        function onGestureChanged() {
            const g = hud.ui.gesture || ({})
            hud.now = Date.now()
            if (g.state === "armed") hud.armedUntil = hud.now + (g.armed_ms || 8000)
            else if (g.state === "disarmed") { hud.armedUntil = 0; hud.ringProgress = 0 }
            else if (g.state === "off") { hud.armedUntil = 0; hud.ringProgress = 0; hud.captionUntil = 0 }
            else if (g.state === "progress") {
                hud.ringProgress = g.progress || 0; hud.ringGesture = g.gesture || ""; hud.ringArming = g.arming === true
                hud.ringSeen = hud.now
            } else if (g.state === "cancel") hud.ringProgress = 0
            else if (g.state === "flash") {
                hud.caption = g.caption || ""; hud.tone = g.tone || "ok"; hud.captionUntil = hud.now + 2400; hud.ringProgress = 0
            }
        }
    }
    Timer { running: hud.visible; interval: 100; repeat: true; onTriggered: hud.now = Date.now() }

    Rectangle {
        id: pill
        visible: hud.armed || hud.ringLive
        height: hud.pillHeight; radius: 18
        width: row.implicitWidth + 28
        color: Qt.tint("#161827", Qt.alpha(hud.cyan, 0.08))
        border.color: hud.armed ? Qt.alpha(hud.cyan, 0.55) : hud.ui.hairline
        Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
        Accessible.role: Accessible.StaticText
        Accessible.name: hud.armed ? "Gestures armed" : "Hold to arm gestures"

        Row {
            id: row
            anchors.centerIn: parent
            spacing: 9
            Item {
                id: ring
                width: 26; height: 26
                anchors.verticalCenter: parent.verticalCenter
                Shape {
                    anchors.fill: parent
                    ShapePath {
                        strokeColor: hud.ui.hairline; strokeWidth: 2.5; fillColor: "transparent"
                        PathAngleArc { centerX: 13; centerY: 13; radiusX: 11.5; radiusY: 11.5; startAngle: 0; sweepAngle: 360 }
                    }
                    ShapePath {
                        strokeColor: hud.cyan; strokeWidth: 2.5; fillColor: "transparent"; capStyle: ShapePath.RoundCap
                        PathAngleArc {
                            centerX: 13; centerY: 13; radiusX: 11.5; radiusY: 11.5; startAngle: -90
                            sweepAngle: hud.ringLive ? Math.min(1, hud.ringProgress) * 359.9 : 0
                        }
                    }
                }
                Text {
                    anchors.centerIn: parent
                    text: hud.ringLive && !hud.ringArming ? (hud.icons[hud.ringGesture] || "waving_hand") : "waving_hand"
                    font.family: "Material Symbols Rounded"; font.pixelSize: 15; color: hud.cyan
                }
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: "Gestures"; font.family: hud.ui.sans; font.pixelSize: 13; color: hud.ui.dim
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: hud.armed ? "armed" : "hold to arm"
                font.family: hud.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: hud.ui.ink
            }
        }
    }

    Rectangle {
        id: flash
        visible: hud.captionLive
        anchors.verticalCenter: parent.verticalCenter
        width: Math.min(text.implicitWidth + 43, 380); height: 34; radius: 13
        color: "#f215182a"; border.color: "#897ecefa"
        Behavior on width { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
        Rectangle {
            x: 12; y: 14; width: 6; height: 6; radius: 3
            color: hud.tone === "danger" ? hud.ui.danger : hud.tone === "dim" ? hud.ui.dim : "#83e4fa"
        }
        Text {
            id: text
            x: 26; width: Math.max(0, parent.width - 38); anchors.verticalCenter: parent.verticalCenter
            text: hud.caption; textFormat: Text.PlainText; elide: Text.ElideRight
            font.family: hud.ui.sans; font.pixelSize: 13; font.weight: Font.Medium; color: "#f5f5ff"
        }
    }
}
