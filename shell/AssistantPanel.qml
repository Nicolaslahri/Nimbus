pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: panel
    required property var ui
    required property var field
    property bool windows: false
    signal quitRequested()
    readonly property bool available: ui.expanded && !ui.busy && !ui.askConsent && !ui.confirm && !ui.listening && !ui.transcribing
    enabled: available && ui.showSettings
    visible: available && (ui.showSettings || opacity > 0)
    opacity: enabled ? 1 : 0
    scale: enabled ? 1 : 0.965
    transformOrigin: Item.Bottom
    clip: true
    Behavior on opacity { NumberAnimation { duration: 145; easing.type: Easing.OutQuad } }
    Behavior on scale { NumberAnimation { duration: 240; easing.type: Easing.OutCubic } }
    Behavior on implicitHeight {
        enabled: panel.visible && panel.opacity > 0.95
        NumberAnimation { duration: 225; easing.type: Easing.OutCubic }
    }
    Layout.fillWidth: true
    implicitHeight: 78 + pages.implicitHeight
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: "#22243a" }
        GradientStop { position: 1; color: "#171927" }
    }
    border.color: ui.hairline
    function close() {
        ui.showSettings = false
        field.forceActiveFocus()
    }
    Keys.onEscapePressed: close()
    component Action: NimbusButton { ui: panel.ui }
    component Caption: Text {
        font.family: panel.ui.sans; font.pixelSize: 14; color: panel.ui.ink
    }
    component Preference: Item {
        id: pref
        required property string label
        required property string description
        required property bool active
        signal toggle()
        Layout.fillWidth: true
        implicitHeight: labels.implicitHeight
        ColumnLayout {
            id: labels
            anchors.left: parent.left; anchors.right: toggleButton.left; spacing: 2
            Caption { text: pref.label; font.weight: Font.Medium }
            Caption { text: pref.description; font.pixelSize: 12; color: panel.ui.dim }
        }
        Action {
            id: toggleButton
            anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
            width: 46; height: 32
            hint: pref.label + (pref.active ? " · On" : " · Off")
            Accessible.role: Accessible.CheckBox
            Accessible.checked: pref.active
            onClicked: pref.toggle()
            background: Item {
                Rectangle {
                    anchors.centerIn: parent
                    width: 42; height: 24; radius: 12
                    color: pref.active ? panel.ui.cyan : "#46495d"
                    border.color: toggleButton.visualFocus ? panel.ui.ink : "transparent"
                    Behavior on color { ColorAnimation { duration: 160 } }
                    Rectangle {
                        x: pref.active ? 21 : 3; y: 3; width: 18; height: 18; radius: 9
                        color: pref.active ? "#161a2c" : panel.ui.ink
                        Behavior on x { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
                    }
                }
            }
        }
    }
    RowLayout {
        x: 16; y: 14; width: parent.width - 32; spacing: 6
        Repeater {
            model: ["Settings", "Models", "Quick actions"]
            Action {
                required property int index
                required property string modelData
                text: modelData
                selected: panel.ui.page === index
                accent: panel.ui.violet
                onClicked: panel.ui.page = index
            }
        }
        Item { Layout.fillWidth: true }
        Action { symbol: "close"; fallback: "×"; hint: "Close panel"; onClicked: panel.close() }
    }
    ColumnLayout {
        id: pages
        x: 22; y: 60; width: parent.width - 44
        spacing: 0
        Connections { target: panel.ui; function onPageChanged() { fade.restart() } }
        NumberAnimation { id: fade; target: pages; property: "opacity"; from: 0.25; to: 1; duration: 180 }
        ColumnLayout {
            visible: panel.ui.page === 0
            Layout.fillWidth: true; spacing: 16
            RowLayout {
                spacing: 10
                Repeater {
                    model: [["dry-run", "Dry run", "Preview actions", "visibility"], ["drive", "Drive", "Control your desktop", "mouse"]]
                    Action {
                        required property var modelData
                        Layout.fillWidth: true; Layout.preferredWidth: 1; implicitHeight: 44
                        text: modelData[1] + "  ·  " + modelData[2]
                        symbol: modelData[3]
                        selected: ui.mode === modelData[0]
                        accent: modelData[0] === "drive" ? "#ffca89" : ui.cyan
                        onClicked: ui.setMode(modelData[0])
                        Rectangle { anchors.fill: parent; radius: 10; border.color: panel.ui.hairline; color: "transparent" }
                    }
                }
            }
            Preference {
                label: "Always listening"
                description: "Ask naturally. Your voice profile helps filter background conversations."
                active: panel.ui.alwaysOn
                onToggle: panel.ui.setAlwaysOn(!active)
            }
            RowLayout {
                id: speaker
                visible: panel.ui.alwaysOn
                readonly property string stateName: panel.ui.profileState
                readonly property bool active: stateName === "active" || stateName === "unavailable"
                readonly property bool collecting: ["recording", "loading", "saving"].includes(stateName)
                readonly property bool inSettings: panel.enabled && panel.ui.page === 0
                onInSettingsChanged: if (!inSettings && collecting) panel.ui.toVoice("profile cancel")
                Layout.fillWidth: true
                ColumnLayout {
                    spacing: 3
                    Layout.fillWidth: true
                    Caption { text: "Voice profile"; font.weight: Font.Medium }
                    Caption {
                        Layout.fillWidth: true; font.pixelSize: 12; wrapMode: Text.Wrap
                        color: speaker.collecting ? panel.ui.cyan : panel.ui.dim
                        text: ({
                            "active": "Matching your voice locally. Only the profile is saved.",
                            "loading": "Preparing the local voice filter…",
                            "recording": "Speak naturally by yourself for 16 seconds · " + panel.ui.profileProgress + "%",
                            "saving": "Saving your voice profile on this device…",
                            "unavailable": "Profile unavailable. Hands-free commands are paused.",
                            "setup": "Voice filter setup failed. Check the voice installation.",
                            "download failed": "Download failed. Check your connection and try again.",
                            "save failed": "Could not save your profile. Try again."
                        })[speaker.stateName] || "Optional download. Match your voice on this device."
                    }
                    Rectangle {
                        visible: speaker.stateName === "recording"
                        Layout.fillWidth: true; implicitHeight: 4; radius: 2; color: panel.ui.hairline
                        Rectangle {
                            height: 4; radius: 2; color: panel.ui.cyan
                            width: parent.width * panel.ui.profileProgress / 100
                            Behavior on width { NumberAnimation { duration: 240 } }
                        }
                    }
                }
                Action {
                    enabled: ui.voiceReady
                    selected: true
                    text: speaker.collecting ? "Cancel" : speaker.active ? "Forget voice" : "Download & enroll"
                    hint: speaker.active ? "Remove the saved voice profile" : "Voice recognition runs locally"
                    onClicked: {
                        const cmd = speaker.collecting ? "cancel" : speaker.active ? "forget" : "enroll"
                        if (cmd === "enroll") ui.profileState = "loading"
                        ui.toVoice("profile " + cmd)
                    }
                }
            }
            Preference {
                label: "Ask before deleting"
                description: "Require confirmation for delete actions"
                active: panel.ui.askDeletes
                onToggle: { panel.ui.askDeletes = !active; panel.ui.saveSettings() }
            }
            RowLayout {
                visible: !panel.windows
                Caption { text: "Timers and music"; Layout.fillWidth: true }
                Repeater {
                    model: [["top", "Top"], ["top-right", "Top right"], ["bottom-right", "Bottom right"]]
                    Action {
                        required property var modelData
                        text: modelData[1]; selected: !panel.windows && ui.dockPos === modelData[0]
                        onClicked: { ui.dockPos = modelData[0]; ui.saveSettings() }
                    }
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            RowLayout {
                Action { symbol: "download"; text: "Save debug report"; onClicked: ui.toClient({cmd: "debug"}) }
                Item { Layout.fillWidth: true }
                Action { visible: panel.windows; text: "Quit Nimbus"; onClicked: panel.quitRequested() }
            }
        }
        ColumnLayout {
            visible: panel.ui.page === 1
            Layout.fillWidth: true; spacing: 12
            ListView {
                id: models
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(200, contentHeight)
                clip: true; spacing: 3
                model: panel.ui.models
                currentIndex: panel.ui.models.findIndex(m => m[0] === panel.ui.model)
                ScrollBar.vertical: ScrollBar {}
                delegate: Action {
                    required property var modelData
                    width: models.width - 12; height: 38
                    selected: ui.model === modelData[0]
                    symbol: selected ? "check" : "auto_awesome"
                    fallback: selected ? "✓" : ""
                    text: modelData[2]
                    onClicked: { ui.chooseModel(modelData[0]); panel.close() }
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            Caption { text: "Connect a model server" }
            RowLayout {
                spacing: 10
                TextField {
                    id: server
                    Layout.fillWidth: true; implicitHeight: 38
                    leftPadding: 12
                    font.family: panel.ui.sans; font.pixelSize: 13
                    placeholderText: "Server address followed by an optional key"
                    placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                    background: Rectangle { radius: 11; color: "#101220"; border.color: server.activeFocus ? panel.ui.cyan : panel.ui.hairline }
                    onAccepted: add.connectServer()
                }
                Action {
                    id: add
                    primary: true; text: "Connect"; implicitWidth: 94; implicitHeight: 36
                    function connectServer() {
                        if (!server.text.trim()) { server.forceActiveFocus(); return }
                        ui.connectMsg = "Checking…"
                        ui.toClient({cmd: "connect", text: server.text.trim()})
                        server.clear()
                    }
                    onClicked: connectServer()
                }
            }
            Caption {
                visible: text !== ""; text: panel.ui.connectMsg
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim
                wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
            }
        }
        GridLayout {
            visible: panel.ui.page === 2
            Layout.fillWidth: true; columns: 3; rowSpacing: 10; columnSpacing: 10
            Repeater {
                model: [
                    ["partly_cloudy_day", "Weather", "What's the weather today?", "#ffd293"],
                    ["timer", "Focus timer", "Set a 25 minute timer", "#89e5ff"],
                    ["notifications", "Reminder", "Remind me in 30 minutes to stretch", "#c9b5ff"],
                    ["screenshot_monitor", "Screenshot", "Take a screenshot", "#8fefcd"],
                    ["graphic_eq", "Now playing", "What's playing?", "#ffb4ca"],
                    ["memory", "System stats", "System stats", "#a2bdff"]
                ]
                Action {
                    required property var modelData
                    Layout.fillWidth: true; Layout.preferredWidth: 1
                    required property int index
                    id: shortcutButton
                    implicitHeight: 64
                    onVisibleChanged: if (visible) stagger.restart()
                    SequentialAnimation {
                        id: stagger
                        PropertyAction { target: shortcutButton; property: "opacity"; value: 0 }
                        PauseAnimation { duration: shortcutButton.index * 28 }
                        NumberAnimation { target: shortcutButton; property: "opacity"; to: 1; duration: 160 }
                    }
                    symbol: modelData[0]; text: modelData[1]
                    selected: true; accent: modelData[3]
                    hint: "Insert request · " + modelData[2]
                    onClicked: {
                        panel.field.insert(panel.field.cursorPosition, modelData[2])
                        panel.close()
                    }
                }
            }
        }
    }
}
