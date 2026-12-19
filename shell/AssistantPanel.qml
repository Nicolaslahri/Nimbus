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
    // ---- Talkback helpers
    function ttsCommit() { ui.saveSettings(); ui.toClient({cmd: "tts_config", tts: ui.ttsConfig()}) }
    function ttsPreview(id) {
        if (ui.ttsPreviewing === id) { ui.toClient({cmd: "tts_stop"}); ui.ttsPreviewing = ""; return }
        const text = ui.ttsTest.trim() || "Good evening. All systems are running smoothly."
        ui.ttsPreviewing = id
        ui.ttsMsg = ""
        previewGuard.restart()
        // preview is a sample, so it plays even while talkback is off; the daemon applies speed, volume and formality
        ui.toClient({cmd: "tts_preview", voice: id, text: text, speed: ui.ttsSpeed, volume: ui.ttsVolume, formality: ui.ttsFormality})
    }
    Timer { id: previewGuard; interval: 20000; onTriggered: panel.ui.ttsPreviewing = "" }
    component TuneSlider: RowLayout {
        id: tune
        required property string label
        required property real value
        property real from: 0
        property real to: 1
        property real stepSize: 0.05
        property string hint: ""
        property var format: v => Math.round(v * 100) + "%"
        signal moved(real value)
        Layout.fillWidth: true; spacing: 10
        Caption { text: tune.label; Layout.preferredWidth: 78; font.pixelSize: 13 }
        Slider {
            id: slider
            Layout.fillWidth: true; implicitHeight: 28
            from: tune.from; to: tune.to; stepSize: tune.stepSize; snapMode: Slider.SnapAlways
            value: tune.value
            onMoved: tune.moved(value)
            Accessible.name: tune.label
            background: Rectangle {
                x: slider.leftPadding; y: slider.topPadding + slider.availableHeight / 2 - 2
                width: slider.availableWidth; height: 4; radius: 2; color: "#2e3147"
                Rectangle { width: slider.visualPosition * parent.width; height: parent.height; radius: 2; color: panel.ui.cyan }
            }
            handle: Rectangle {
                x: slider.leftPadding + slider.visualPosition * (slider.availableWidth - width)
                y: slider.topPadding + slider.availableHeight / 2 - height / 2
                width: 16; height: 16; radius: 8; color: panel.ui.ink
                border.width: slider.visualFocus ? 2 : 0; border.color: panel.ui.cyan
                scale: slider.pressed ? 1.15 : 1
                Behavior on scale { NumberAnimation { duration: 90 } }
            }
        }
        Caption { text: tune.format(tune.value); Layout.preferredWidth: 46; horizontalAlignment: Text.AlignRight; font.pixelSize: 12; color: panel.ui.dim }
    }
    RowLayout {
        x: 16; y: 14; width: parent.width - 32; spacing: 6
        Repeater {
            model: ["Settings", "Models", "Quick actions", "Talkback"]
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
        ColumnLayout {
            id: talkPage
            visible: panel.ui.page === 3
            Layout.fillWidth: true; spacing: 12
            Preference {
                label: "Talk back"
                description: "Nimbus speaks its replies aloud. Off by default"
                active: panel.ui.ttsEnabled
                onToggle: {
                    panel.ui.ttsEnabled = !active
                    if (!panel.ui.ttsEnabled) { panel.ui.ttsPreviewing = ""; panel.ui.speaking = false }
                    panel.ttsCommit()
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            Caption { text: "Voice" }
            GridLayout {
                Layout.fillWidth: true; columns: 2; rowSpacing: 6; columnSpacing: 8
                opacity: panel.ui.ttsEnabled ? 1 : 0.78
                Behavior on opacity { NumberAnimation { duration: 160 } }
                Repeater {
                    model: panel.ui.ttsVoices
                    delegate: Rectangle {
                        id: card
                        required property var modelData
                        readonly property bool picked: panel.ui.ttsVoice === modelData.id
                        readonly property bool playing: panel.ui.ttsPreviewing === modelData.id
                        Layout.fillWidth: true; Layout.preferredWidth: 1; implicitHeight: 46; radius: 12
                        color: picked ? Qt.alpha(panel.ui.cyan, 0.14) : pick.containsMouse ? "#19ffffff" : "#0dffffff"
                        border.color: picked ? panel.ui.cyan : panel.ui.hairline
                        Behavior on color { ColorAnimation { duration: 120 } }
                        MouseArea {
                            id: pick
                            anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                            onClicked: { panel.ui.ttsVoice = card.modelData.id; panel.ttsCommit() }
                        }
                        Accessible.role: Accessible.RadioButton
                        Accessible.name: card.modelData.name + ", " + card.modelData.style
                        Accessible.checked: card.picked
                        Column {
                            anchors.left: parent.left; anchors.leftMargin: 12
                            anchors.right: play.left; anchors.rightMargin: 4
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: 1
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: card.modelData.name + (card.modelData.beta ? "  · beta" : "")
                                font.family: panel.ui.sans; font.pixelSize: 14; font.weight: Font.Medium
                                color: card.picked ? panel.ui.cyan : panel.ui.ink
                            }
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: card.modelData.style
                                font.family: panel.ui.sans; font.pixelSize: 11; color: panel.ui.dim
                            }
                        }
                        Action {
                            id: play
                            anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                            width: 34; height: 34
                            symbol: card.playing ? "stop" : "play_arrow"
                            fallback: card.playing ? "■" : "▶"
                            hint: (card.playing ? "Stop " : "Preview ") + card.modelData.name
                            selected: card.playing
                            onClicked: panel.ttsPreview(card.modelData.id)
                        }
                    }
                }
            }
            Caption {
                readonly property var v: panel.ui.ttsVoices.find(x => x.id === panel.ui.ttsVoice)
                visible: v !== undefined && v.note !== ""
                text: v ? v.name + ": " + v.note : ""
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim; wrapMode: Text.Wrap
            }
            TuneSlider {
                label: "Speed"; value: panel.ui.ttsSpeed; from: 0.5; to: 2; stepSize: 0.05
                format: v => v.toFixed(2) + "×"
                onMoved: v => { panel.ui.ttsSpeed = v; panel.ttsCommit() }
            }
            TuneSlider {
                label: "Volume"; value: panel.ui.ttsVolume
                onMoved: v => { panel.ui.ttsVolume = v; panel.ttsCommit() }
            }
            TuneSlider {
                label: "Formality"; value: panel.ui.ttsFormality
                format: v => v < 0.34 ? "Casual" : v > 0.66 ? "Formal" : "Polished"
                onMoved: v => { panel.ui.ttsFormality = v; panel.ttsCommit() }
            }
            RowLayout {
                spacing: 10
                TextField {
                    id: testLine
                    Layout.fillWidth: true; implicitHeight: 38
                    leftPadding: 12
                    text: panel.ui.ttsTest
                    font.family: panel.ui.sans; font.pixelSize: 13
                    placeholderText: "A sentence to try the voice on"
                    placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                    selectByMouse: true
                    background: Rectangle { radius: 11; color: "#101220"; border.color: testLine.activeFocus ? panel.ui.cyan : panel.ui.hairline }
                    onEditingFinished: { panel.ui.ttsTest = text; panel.ui.saveSettings() }
                    onAccepted: speakTest.clicked()
                }
                Action {
                    id: speakTest
                    primary: true; implicitWidth: 94; implicitHeight: 36
                    text: panel.ui.ttsPreviewing === panel.ui.ttsVoice ? "Stop" : "Say it"
                    onClicked: { panel.ui.ttsTest = testLine.text; panel.ui.saveSettings(); panel.ttsPreview(panel.ui.ttsVoice) }
                }
            }
            Caption {
                visible: text !== ""; text: panel.ui.ttsMsg
                Layout.fillWidth: true; font.pixelSize: 12; color: "#ffca89"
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
