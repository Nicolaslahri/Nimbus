pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic
import "arc"

Rectangle {
    id: tray
    required property var ui
    required property ListModel entries
    property bool includeStatus: false
    readonly property bool failed: ui.errorText !== ""
    readonly property string message: failed ? ui.errorText : ui.sayText
    readonly property bool receipt: message === "Copied" || message === "Cancelled"
    readonly property bool showSteps: !ui.card && entries.count > 0
    readonly property bool showMessage: message !== "" && (!ui.card || failed || receipt)
    readonly property bool showStatus: includeStatus && !ui.busy && !ui.card && !showMessage && ui.status !== ""
    readonly property bool hovered: hover.hovered
    HoverHandler { id: hover }
    TapHandler {  // a click on the message dismisses it (buttons inside keep their own clicks)
        enabled: !tray.ui.busy
        cursorShape: Qt.PointingHandCursor
        onTapped: tray.ui.trayShown = false
    }
    // Esc dismisses the tray while it is idle (a running task keeps Esc for "stop"); the screen reader hears new messages.
    Keys.onEscapePressed: event => { if (!ui.busy) ui.trayShown = false; else event.accepted = false }
    Accessible.role: failed ? Accessible.AlertMessage : Accessible.Pane
    Accessible.name: failed ? "Error: " + message : message !== "" ? message : ui.busy ? "In progress" : "Nimbus activity"
    visible: ui.expanded && ui.showResults && ui.trayShown && !ui.listening && !ui.transcribing
             && (showSteps || showMessage || showStatus)
    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 28
    radius: 20
    color: ui.glassHi
    border.width: ui.hc ? 2 : 1
    border.color: failed ? Qt.alpha(ui.danger, 0.5) : ui.hairline
    onVisibleChanged: if (visible) enter.restart()
    transformOrigin: Item.Bottom
    ParallelAnimation {
        id: enter
        NumberAnimation { target: tray; property: "opacity"; from: 0; to: 1; duration: 170 }
        NumberAnimation { target: tray; property: "scale"; from: 0.97; to: 1; duration: 240; easing.type: Easing.OutCubic }
    }
    ColumnLayout {
        id: body
        x: 16; y: 14; width: parent.width - 32; spacing: 10
        RowLayout {
            Layout.fillWidth: true; spacing: 9
            ArcView {                              // the orb-size arc animation replaces the status dot when the host has one
                visible: tray.ui.arcCtl !== undefined && tray.ui.arcCtl !== null
                Layout.preferredWidth: 26; Layout.preferredHeight: 26
                preset: "orb"; showFace: true
                animate: tray.visible
                reducedMotion: tray.ui.reducedMotion === true
                scene: visible ? tray.ui.arcCtl.scene : "ready"
                seq: visible ? tray.ui.arcCtl.seq : 0
                micLevel: visible ? tray.ui.arcCtl.micLevel : 0
                speakLevel: visible ? tray.ui.arcCtl.speakLevel : 0
                aimX: visible ? tray.ui.arcCtl.aimX : 0.5
                aimY: visible ? tray.ui.arcCtl.aimY : 0.5
            }
            Rectangle {
                Accessible.ignored: true
                visible: tray.ui.arcCtl === undefined || tray.ui.arcCtl === null
                implicitWidth: 8; implicitHeight: 8; radius: 4
                color: tray.failed ? tray.ui.danger : tray.ui.busy ? tray.ui.violet : tray.ui.cyan
                SequentialAnimation on scale {
                    running: tray.visible && tray.ui.busy; loops: Animation.Infinite
                    NumberAnimation { from: 0.8; to: 1.2; duration: 480 }
                    NumberAnimation { to: 0.8; duration: 480 }
                }
            }
            Text {
                Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                text: tray.failed ? "Something went wrong" : tray.receipt ? tray.message :
                      tray.ui.busy ? "In progress" : tray.showStatus ? tray.ui.status : "Nimbus"
                color: tray.failed ? tray.ui.danger : tray.ui.ink
                font.family: tray.ui.sans; font.pixelSize: Math.round(14 * tray.ui.fs); font.weight: Font.DemiBold
            }
            NimbusButton {
                ui: tray.ui; symbol: "close"; fallback: "×"; hint: "Dismiss activity"
                implicitHeight: 26; implicitWidth: 28
                onClicked: tray.ui.trayShown = false
            }
        }
        Text {  // what is being held and why
            visible: tray.ui.busy && (tray.ui.paused || tray.ui.stepWait !== null)
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: tray.ui.paused ? "Paused. " + tray.ui.pauseReason : "Next: " + (tray.ui.stepWait ? tray.ui.stepWait.label : "")
            color: tray.ui.ink; font.family: tray.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold
        }
        RowLayout {  // take-over controls
            visible: tray.ui.busy
            Layout.fillWidth: true; spacing: 8
            NimbusButton { ui: tray.ui; text: "Resume"; primary: true; visible: tray.ui.paused
                           onClicked: tray.ui.toClient({cmd: "resume"}) }
            NimbusButton { ui: tray.ui; text: "Next"; primary: true; visible: !tray.ui.paused && tray.ui.stepWait !== null
                           onClicked: tray.ui.toClient({cmd: "step", id: tray.ui.stepWait.id, do: "next"}) }
            NimbusButton { ui: tray.ui; text: "Skip"; visible: !tray.ui.paused && tray.ui.stepWait !== null
                           onClicked: tray.ui.toClient({cmd: "step", id: tray.ui.stepWait.id, do: "skip"}) }
            NimbusButton { ui: tray.ui; text: "Pause"; visible: !tray.ui.paused && tray.ui.stepWait === null
                           onClicked: tray.ui.toClient({cmd: "pause"}) }
            NimbusButton { ui: tray.ui; text: "Step by step"; selected: tray.ui.stepMode
                           onClicked: tray.ui.setStepMode(!tray.ui.stepMode) }
            Item { Layout.fillWidth: true }
            NimbusButton { ui: tray.ui; text: "Stop"; accent: tray.ui.danger; onClicked: tray.ui.stop() }
        }
        Repeater {
            model: tray.showSteps ? tray.entries : null
            delegate: RowLayout {
                id: step
                required property int index
                required property string label
                required property string detail
                required property string st
                visible: index >= tray.entries.count - 4
                Layout.fillWidth: true; spacing: 10
                Accessible.role: Accessible.ListItem
                Accessible.name: step.label + (step.detail ? ", " + step.detail : "") + ", "
                                 + (step.st === "ok" ? "done" : step.st === "fail" ? "failed" : step.st === "running" ? "running" : "waiting")
                NumberAnimation on opacity { from: 0; to: 1; duration: 180 }
                Text {
                    Layout.preferredWidth: 16; horizontalAlignment: Text.AlignHCenter
                    Accessible.ignored: true
                    text: step.st === "ok" ? "✓" : step.st === "fail" ? "×" : step.st === "running" ? "◌" : "–"
                    color: step.st === "fail" ? tray.ui.danger : step.st === "running" ? tray.ui.violet : tray.ui.cyan
                    font.pixelSize: Math.round(16 * tray.ui.fs); font.weight: Font.Bold
                    RotationAnimation on rotation {
                        running: step.visible && step.st === "running"
                        from: 0; to: 360; duration: 900; loops: Animation.Infinite
                    }
                    onTextChanged: rotation = 0
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    text: step.label + (step.detail ? "  ·  " + step.detail : "")
                    font.family: tray.ui.sans; font.pixelSize: Math.round(14 * tray.ui.fs)
                    Accessible.ignored: true
                    color: step.st === "running" ? tray.ui.ink : tray.ui.dim
                }
            }
        }
        Flickable {
            visible: tray.showMessage && !tray.receipt
            Layout.fillWidth: true; implicitHeight: Math.min(tray.ui.card ? 46 : 158, contentHeight)
            clip: true; contentHeight: reply.implicitHeight; boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            Text {
                id: reply
                width: parent.width - 12; wrapMode: Text.Wrap
                textFormat: tray.failed ? Text.PlainText : Text.MarkdownText
                text: tray.message; color: tray.ui.ink; lineHeight: 1.2
                font.family: tray.ui.sans; font.pixelSize: Math.round(15 * tray.ui.fs)
            }
        }
    }
}
