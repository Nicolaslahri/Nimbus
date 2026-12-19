pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: panel
    required property var ui
    required property var field
    property bool windows: false
    property string capturing: ""        // the hotkey action waiting for a key press
    property string forceAction: ""      // a chord another program has, offered with "Use anyway"
    property string forceChord: ""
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
    // Qt key event -> "Ctrl+Alt+Space" (hotkeys.py reads the same spelling). "" for a bare modifier.
    function chordOf(e) {
        const names = {}
        names[Qt.Key_Space] = "Space"; names[Qt.Key_Return] = "Enter"; names[Qt.Key_Enter] = "Enter"; names[Qt.Key_Tab] = "Tab"
        names[Qt.Key_Left] = "Left"; names[Qt.Key_Right] = "Right"; names[Qt.Key_Up] = "Up"; names[Qt.Key_Down] = "Down"
        names[Qt.Key_Home] = "Home"; names[Qt.Key_End] = "End"; names[Qt.Key_PageUp] = "PageUp"; names[Qt.Key_PageDown] = "PageDown"
        names[Qt.Key_Insert] = "Insert"; names[Qt.Key_Delete] = "Delete"; names[Qt.Key_Print] = "Print"
        let key = names[e.key] || ""
        if (!key && e.key >= Qt.Key_F1 && e.key <= Qt.Key_F24) key = "F" + (e.key - Qt.Key_F1 + 1)
        if (!key && e.key >= 0x21 && e.key <= 0x7e) key = String.fromCharCode(e.key)
        if (!key) return ""
        const m = e.modifiers
        return ((m & Qt.ControlModifier) ? "Ctrl+" : "") + ((m & Qt.MetaModifier) ? "Super+" : "")
             + ((m & Qt.AltModifier) ? "Alt+" : "") + ((m & Qt.ShiftModifier) ? "Shift+" : "") + key
    }
    function setHotkey(action, chord, force) {
        capturing = ""; forceAction = ""
        ui.toClient({ cmd: "hotkeys_set", action: action, chord: chord, force: force === true })
    }
    Connections {
        target: panel.ui
        function onHotkeysChanged() {
            const h = panel.ui.hotkeys
            panel.forceAction = ""
            if (h.canForce && panel.pending.action) { panel.forceAction = panel.pending.action; panel.forceChord = panel.pending.chord }
        }
    }
    property var pending: ({ action: "", chord: "" })
    RowLayout {
        x: 16; y: 14; width: parent.width - 32; spacing: 6
        Repeater {
            model: ["Settings", "Models", "Quick actions", "Hotkeys"]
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
                description: "Listen for requests addressed to Nimbus"
                active: panel.ui.alwaysOn
                onToggle: panel.ui.setAlwaysOn(!active)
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
                        text: modelData[1]; selected: !panel.windows && ui.islandX < 0 && ui.dockPos === modelData[0]
                        onClicked: { ui.dockPos = modelData[0]; ui.islandX = -1; ui.islandY = -1; ui.saveSettings() }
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
            id: modelPage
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
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            Caption { text: "API keys" }
            Flow {  // providers: tap one, paste its key; a saved key shows a check
                id: provs
                property string chosen: ""
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: panel.ui.keys
                    delegate: Rectangle {
                        required property var modelData
                        readonly property bool picked: provs.chosen === modelData.id
                        implicitWidth: chip.implicitWidth + 22; implicitHeight: 28; radius: 14
                        color: picked ? Qt.alpha(panel.ui.cyan, 0.22) : Qt.rgba(1, 1, 1, 0.06)
                        border.color: picked ? panel.ui.cyan : (modelData.has ? Qt.alpha(panel.ui.cyan, 0.5) : "transparent")
                        Text {
                            id: chip; anchors.centerIn: parent
                            text: (modelData.has ? "✓ " : "") + modelData.name
                            font.family: panel.ui.sans; font.pixelSize: 12; color: panel.ui.ink
                        }
                        MouseArea {
                            anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: { provs.chosen = picked ? "" : modelData.id; panel.ui.keyMsg = ""; if (!picked) keyField.forceActiveFocus() }
                        }
                    }
                }
            }
            readonly property var chosenKey: panel.ui.keys.find(k => k.id === provs.chosen) || null
            RowLayout {
                visible: provs.chosen !== ""
                spacing: 10
                TextField {
                    id: keyField
                    Layout.fillWidth: true; implicitHeight: 38
                    leftPadding: 12
                    echoMode: TextInput.Password
                    font.family: panel.ui.sans; font.pixelSize: 13
                    placeholderText: modelPage.chosenKey && modelPage.chosenKey.has
                                     ? "Saved " + modelPage.chosenKey.hint + " · paste to replace"
                                     : "Paste your " + (modelPage.chosenKey ? modelPage.chosenKey.name : "") + " API key"
                    placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                    background: Rectangle { radius: 11; color: "#101220"; border.color: keyField.activeFocus ? panel.ui.cyan : panel.ui.hairline }
                    onAccepted: saveKey.save()
                }
                Action {
                    id: saveKey
                    primary: true; text: "Save"; implicitWidth: 76; implicitHeight: 36
                    function save() {
                        if (!keyField.text.trim()) { keyField.forceActiveFocus(); return }
                        panel.ui.keyMsg = "Checking the key…"
                        panel.ui.toClient({cmd: "apikey", provider: provs.chosen, key: keyField.text.trim()})
                        keyField.clear()
                    }
                    onClicked: save()
                }
                Action {
                    visible: modelPage.chosenKey !== null && modelPage.chosenKey.has && !modelPage.chosenKey.env
                    text: "Remove"; implicitWidth: 86; implicitHeight: 36
                    onClicked: { panel.ui.keyMsg = "Removing…"; panel.ui.toClient({cmd: "apikey_remove", provider: provs.chosen}) }
                }
            }
            Caption {
                readonly property var k: modelPage.chosenKey
                visible: text !== ""
                text: panel.ui.keyMsg !== "" ? panel.ui.keyMsg
                      : (k && k.env ? "Set by the environment variable; Nimbus uses that one."
                      : (k && k.help ? "Get a key at " + k.help : ""))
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
        ColumnLayout {
            visible: panel.ui.page === 3
            Layout.fillWidth: true; spacing: 6
            onVisibleChanged: if (visible) panel.ui.toClient({ cmd: "hotkeys" })
            Repeater {
                model: panel.ui.hotkeys.actions
                RowLayout {
                    id: hk
                    required property var modelData
                    readonly property bool capture: panel.capturing === modelData.id
                    Layout.fillWidth: true; spacing: 8
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 1
                        Caption { text: hk.modelData.label; font.weight: Font.Medium }
                        Caption {
                            Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 12
                            text: hk.modelData.conflict !== "" ? hk.modelData.conflict
                                : hk.modelData.command !== "" ? hk.modelData.command : hk.modelData.hint
                            color: hk.modelData.level === "block" ? panel.ui.danger
                                 : hk.modelData.level === "warn" ? "#ffca89" : panel.ui.dim
                        }
                    }
                    Action {
                        id: chordButton
                        visible: panel.ui.hotkeys.supported
                        implicitWidth: 168; implicitHeight: 34
                        selected: true
                        accent: hk.capture ? panel.ui.cyan : hk.modelData.level === "block" ? panel.ui.danger : panel.ui.violet
                        text: hk.capture ? "Press the keys…" : hk.modelData.chord === "" ? "Off" : hk.modelData.chord
                        hint: hk.capture ? "Esc cancels, Backspace turns it off" : "Change " + hk.modelData.label
                        focus: hk.capture
                        onClicked: { panel.capturing = hk.modelData.id; forceActiveFocus() }
                        onActiveFocusChanged: if (!activeFocus && hk.capture) panel.capturing = ""
                        Keys.onPressed: e => {
                            if (!hk.capture) return
                            e.accepted = true
                            if (e.key === Qt.Key_Escape) { panel.capturing = ""; return }
                            if (e.key === Qt.Key_Backspace && e.modifiers === Qt.NoModifier) { panel.setHotkey(hk.modelData.id, "", false); return }
                            const c = panel.chordOf(e)
                            if (c === "") return
                            panel.pending = { action: hk.modelData.id, chord: c }
                            panel.setHotkey(hk.modelData.id, c, false)
                        }
                    }
                    Action {
                        visible: panel.ui.hotkeys.supported
                        symbol: "restart_alt"; fallback: "↺"
                        enabled: hk.modelData.chord !== hk.modelData.default
                        hint: "Back to " + hk.modelData.default
                        onClicked: panel.setHotkey(hk.modelData.id, null, false)
                    }
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                Caption {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
                    font.pixelSize: 12
                    text: panel.ui.hotkeys.error !== "" ? panel.ui.hotkeys.error : panel.ui.hotkeys.note
                    color: panel.ui.hotkeys.error !== "" ? panel.ui.danger : panel.ui.dim
                }
                Action {
                    visible: panel.forceAction !== ""
                    text: "Use anyway"
                    accent: "#ffca89"; selected: true
                    onClicked: panel.setHotkey(panel.forceAction, panel.forceChord, true)
                }
                Action {
                    visible: panel.ui.hotkeys.backend === "hyprland"
                    text: "Write to Hyprland"
                    hint: "Save these keys into your Hyprland config (a backup is kept)"
                    onClicked: panel.ui.toClient({ cmd: "hotkeys_apply" })
                }
            }
        }
    }
}
