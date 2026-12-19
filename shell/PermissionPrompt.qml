import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: prompt
    required property var ui
    readonly property bool review: ui.confirm !== null
    readonly property color tint: review ? ui.danger : "#ffcc91"
    property real now: Date.now()
    readonly property real seconds: review ? Math.max(0, ui.confirm.countdown - (now - ui.confirm.t0) / 1000) : 0
    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: ui.expanded && (review || ui.askConsent)
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(prompt.tint, 0.09)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(tint, 0.38)
    onVisibleChanged: if (visible) {
        now = Date.now()
        Qt.callLater(() => { if (visible) forceActiveFocus() })
        arrive.restart()
    }
    NumberAnimation { id: arrive; target: prompt; property: "opacity"; from: 0; to: 1; duration: 160 }
    Timer {
        running: prompt.review; interval: 100; repeat: true
        onTriggered: {
            prompt.now = Date.now()
            if (prompt.review && prompt.seconds <= 0) prompt.ui.answer(false)
        }
    }
    function decide(allow) {
        if (review) {
            now = Date.now()
            ui.answer(allow && seconds > 0)
            return
        }
        if (!ui.askConsent) return
        const pending = ui.pendingText
        ui.pendingText = ""
        ui.askConsent = false
        if (allow) {
            ui.driveConsent = true
            ui.mode = "drive"
            ui.saveSettings()
        }
        if (allow && pending) ui.send(pending)
        else ui.input.forceActiveFocus()
    }
    Keys.onEscapePressed: decide(false)
    Keys.onReturnPressed: decide(true)
    Keys.onPressed: event => {
        if (review && (event.key === Qt.Key_N || event.key === Qt.Key_Backspace)) {
            event.accepted = true
            decide(false)
        }
    }
    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 14
        RowLayout {
            spacing: 12
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(prompt.tint, 0.14)
                Text {
                    anchors.centerIn: parent; color: prompt.tint
                    readonly property bool icons: Qt.fontFamilies().includes("Material Symbols Rounded")
                    font.family: icons ? "Material Symbols Rounded" : prompt.ui.sans
                    font.pixelSize: 23
                    text: icons ? (prompt.review ? "shield" : "mouse") : "!"
                }
            }
            Text {
                Layout.fillWidth: true; font.family: prompt.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold
                text: prompt.review ? (ui.confirm.always !== "" ? "Allow access outside your folders?" : "Allow this action?") : "Let Nimbus control your desktop?"
                color: prompt.ui.ink
            }
        }
        Flickable {
            Layout.fillWidth: true; implicitHeight: Math.min(185, contentHeight)
            contentHeight: description.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            Text {
                id: description
                width: parent.width - 12; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: prompt.ui.sans; font.pixelSize: 15; color: prompt.ui.ink; lineHeight: 1.22
                text: prompt.review ? prompt.ui.confirm.summary :
                    "In Drive mode, Nimbus can move the pointer, click, scroll and type in any app. It sends screenshots to " + prompt.ui.modelLabel() + ". Press Esc twice to stop."
            }
        }
        Rectangle {
            visible: prompt.review
            Layout.fillWidth: true; implicitHeight: 4; radius: 2; color: prompt.ui.hairline
            Rectangle {
                height: 4; radius: 2; color: prompt.tint
                width: prompt.review ? parent.width * Math.min(1, prompt.seconds / prompt.ui.confirm.countdown) : 0
            }
        }
        RowLayout {
            spacing: 10
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                font.family: prompt.ui.sans; font.pixelSize: 13; color: prompt.tint
                text: prompt.review ? "Auto-deny in " + Math.ceil(prompt.seconds) + "s"
                      : prompt.ui.askDeletes ? "Deletion confirmation is on" : "Deletion confirmation is off"
            }
            NimbusButton {
                ui: prompt.ui; selected: true; accent: ui.ink; implicitHeight: 38
                text: prompt.review ? "Deny  ·  N" : "Not now"
                onClicked: prompt.decide(false)
            }
            NimbusButton {
                // an access outside the allowed folders: allow once (↵) or add the folder for good
                visible: prompt.review && prompt.ui.confirm.always !== ""
                ui: prompt.ui; selected: true; accent: prompt.tint; implicitHeight: 38
                text: "Always allow"
                onClicked: prompt.ui.answer(prompt.seconds > 0, true)
            }
            NimbusButton {
                ui: prompt.ui; primary: true; accent: prompt.tint; implicitHeight: 38
                text: prompt.review ? (prompt.ui.confirm.always !== "" ? "Allow once  ↵" : "Allow  ↵") : "Enable Drive"
                onClicked: prompt.decide(true)
            }
        }
    }
}
