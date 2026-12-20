import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// The banner that stays up while a phone is watching this screen. It cannot be dismissed, only ended with Stop.
// The host shows it whenever `ui.phoneIndicator.active` is true, in its own always-on-top window (Linux) or window
// (Windows), and hides it the moment the daemon says the stream ended or the daemon itself goes away (fail closed).
//
// Driven by the daemon's `phone_indicator` event, kept by the host in `ui.phoneIndicator`:
//   { active, device: "Pixel 8", since_ms (epoch ms), fps }
// Stop sends ui.phoneCmd("stop_screen", {}).
Rectangle {
    id: pill
    required property var ui
    readonly property var d: ui.phoneIndicator || ({})
    readonly property bool active: d.active === true
    property real now: Date.now()
    readonly property real elapsed: d.since_ms ? Math.max(0, (now - d.since_ms) / 1000) : 0
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property string who: d.device ? String(d.device) : "A phone"

    implicitWidth: row.implicitWidth + 28
    implicitHeight: 44
    radius: height / 2
    color: Qt.tint("#161827", Qt.alpha(ui.cyan, 0.12))
    border.color: Qt.alpha(ui.cyan, 0.62)
    Accessible.role: Accessible.StatusBar
    Accessible.name: who + " is viewing your screen"

    function clockText(s) {
        const t = Math.floor(s)
        const h = Math.floor(t / 3600), m = Math.floor(t % 3600 / 60), x = t % 60
        return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (x < 10 ? "0" : "") + x
    }

    Timer { running: pill.active; interval: 1000; repeat: true; triggeredOnStart: true; onTriggered: pill.now = Date.now() }

    RowLayout {
        id: row
        anchors.verticalCenter: parent.verticalCenter; x: 16
        spacing: 10
        Item {
            implicitWidth: 14; implicitHeight: 14
            Rectangle {
                id: halo
                anchors.centerIn: parent; width: 14; height: 14; radius: 7
                color: Qt.alpha(pill.ui.cyan, 0.3)
                SequentialAnimation on opacity {
                    running: pill.active && !pill.ui.reduceMotion; loops: Animation.Infinite
                    NumberAnimation { from: 0.25; to: 1; duration: 900; easing.type: Easing.OutCubic }
                    NumberAnimation { from: 1; to: 0.25; duration: 900; easing.type: Easing.InCubic }
                }
            }
            Rectangle { anchors.centerIn: parent; width: 8; height: 8; radius: 4; color: pill.ui.cyan }
        }
        Text {
            visible: pill.icons
            font.family: "Material Symbols Rounded"; font.pixelSize: 18; color: pill.ui.cyan
            text: "screen_share"
        }
        Text {
            objectName: "whoText"
            Layout.maximumWidth: 260; elide: Text.ElideRight; textFormat: Text.PlainText
            font.family: pill.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: pill.ui.ink
            text: pill.who + " can see your screen"
        }
        Text {
            objectName: "elapsedText"
            font.family: pill.ui.sans; font.pixelSize: 13; color: pill.ui.dim
            font.features: { "tnum": 1 }
            text: pill.clockText(pill.elapsed)
        }
        NimbusButton {
            objectName: "stopButton"
            ui: pill.ui; selected: true; accent: pill.ui.danger; implicitHeight: 30
            symbol: "stop_circle"; fallback: "■"; iconSize: 16
            text: "Stop"
            hint: "Stop sharing your screen now"
            onClicked: pill.ui.phoneCmd("stop_screen", {})
        }
    }
}
