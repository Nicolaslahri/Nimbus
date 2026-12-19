import QtQuick
import QtQuick.Layouts

// Run controls: pause, take over, stop. Shown only while a run is live.
// Mounted by shell.qml as a row above the tray in the 640 px column.
//   live      bool    a run is in progress (defaults to ui.busy)
//   runState  string  "running" | "pausing" | "paused" | "takeover"  (from the daemon's `control` event)
// Sends {cmd:"pause", mode}, {cmd:"resume"}, {cmd:"takeover"} through ui.toClient; stop goes through ui.stop().
Item {
    id: controls
    required property var ui
    property bool live: ui.busy
    property string runState: "running"
    readonly property bool paused: runState === "paused"
    readonly property bool pausing: runState === "pausing"
    readonly property bool takeover: runState === "takeover"

    visible: live
    implicitWidth: 640
    implicitHeight: live ? 32 : 0
    opacity: live ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }

    function send(msg) { controls.ui.toClient(msg) }

    RowLayout {
        anchors.fill: parent
        spacing: 8

        // Running: both pause choices. While pausing: the pending pause is shown, "Pause now" stays available.
        NimbusButton {
            ui: controls.ui
            visible: controls.runState === "running"
            text: "Pause after this step"
            symbol: "pause_circle"; fallback: "‖"
            onClicked: controls.send({ cmd: "pause", mode: "step" })
        }
        Text {
            visible: controls.pausing
            text: "Pausing after this step…"
            font.family: controls.ui.sans; font.pixelSize: 13
            color: controls.ui.dim
            Layout.leftMargin: 4
            Layout.alignment: Qt.AlignVCenter
        }
        NimbusButton {
            ui: controls.ui
            visible: controls.runState === "running" || controls.pausing
            text: "Pause now"
            symbol: "pause"; fallback: "‖"
            onClicked: controls.send({ cmd: "pause", mode: "now" })
        }

        // Paused: continue or take the wheel.
        NimbusButton {
            ui: controls.ui
            visible: controls.paused || controls.takeover
            primary: true
            text: controls.takeover ? "Hand back" : "Resume"
            symbol: "play_arrow"; fallback: "▸"
            onClicked: controls.send({ cmd: "resume" })
        }
        NimbusButton {
            ui: controls.ui
            visible: controls.paused
            text: "Take over"
            symbol: "pan_tool"; fallback: "↔"
            onClicked: controls.send({ cmd: "takeover" })
        }
        Text {
            visible: controls.takeover
            text: "You're in control"
            font.family: controls.ui.sans; font.pixelSize: 13
            color: controls.ui.dim
            Layout.leftMargin: 4
            Layout.alignment: Qt.AlignVCenter
        }

        Item { Layout.fillWidth: true }

        Text {
            text: "Esc twice to stop"
            font.family: controls.ui.sans; font.pixelSize: 12
            color: controls.ui.dim
            opacity: 0.8
            Layout.alignment: Qt.AlignVCenter
        }
        NimbusButton {
            ui: controls.ui
            selected: true
            accent: controls.ui.danger
            text: "Stop"
            hint: "Stop this run"
            symbol: "stop"; fallback: "■"
            onClicked: controls.ui.stop()
        }
    }
}
