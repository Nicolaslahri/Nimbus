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
            model: ["Settings", "Models", "Quick actions", "History"]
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
        Connections { target: panel.ui; function onPageChanged() { fade.restart(); if (panel.ui.page === 3) panel.ui.toClient({cmd: "history", q: historyFind.text}) } }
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
            id: historyPage
            visible: panel.ui.page === 3
            Layout.fillWidth: true; spacing: 10
            property bool confirmClear: false
            readonly property bool off: panel.ui.history.privacy === "off"
            Timer { id: historyDelay; interval: 250; onTriggered: panel.ui.toClient({cmd: "history", q: historyFind.text.trim()}) }
            onVisibleChanged: if (!visible) confirmClear = false
            TextField {
                id: historyFind
                Layout.fillWidth: true; implicitHeight: 38
                leftPadding: 12
                font.family: panel.ui.sans; font.pixelSize: 13
                placeholderText: "Search what Nimbus did"
                placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                background: Rectangle { radius: 11; color: "#101220"; border.color: historyFind.activeFocus ? panel.ui.cyan : panel.ui.hairline }
                onTextChanged: historyDelay.restart()
            }
            ListView {
                id: historyList
                Layout.fillWidth: true
                Layout.preferredHeight: 210
                clip: true; spacing: 3
                model: panel.ui.history.items
                ScrollBar.vertical: ScrollBar {}
                Caption {
                    parent: historyList
                    anchors.centerIn: parent; width: parent.width - 40
                    visible: historyList.count === 0
                    horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                    color: panel.ui.dim; font.pixelSize: 13
                    text: historyPage.off && panel.ui.history.total === 0 ? "History is off. Nothing is being recorded."
                          : historyFind.text !== "" ? "Nothing matches that." : "Nothing yet. Ask Nimbus for something."
                }
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    width: historyList.width - 12; height: 54; radius: 10
                    color: rowHover.hovered ? "#19ffffff" : "transparent"
                    HoverHandler { id: rowHover }
                    ColumnLayout {
                        anchors.left: parent.left; anchors.right: again.left; anchors.leftMargin: 10; anchors.rightMargin: 8
                        anchors.verticalCenter: parent.verticalCenter; spacing: 1
                        Caption { text: row.modelData.request; Layout.fillWidth: true; elide: Text.ElideRight; font.weight: Font.Medium }
                        Caption {
                            Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 12; color: panel.ui.dim
                            text: row.modelData.when + "  ·  " + row.modelData.result + (row.modelData.steps.length ? "  ·  " + row.modelData.steps.join(", ") : "")
                        }
                    }
                    Action {
                        id: again
                        anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                        symbol: "replay"; fallback: "↻"
                        enabled: row.modelData.request.indexOf("***") < 0     // a request with a blanked secret cannot run as written
                        hint: enabled ? "Run again" : "Part of this request was hidden, so it cannot be repeated"
                        onClicked: { panel.ui.showSettings = false; panel.ui.send(row.modelData.request) }
                    }
                }
            }
            Caption {
                visible: panel.ui.historyNote !== ""; text: panel.ui.historyNote
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim
                wrapMode: Text.WrapAnywhere; maximumLineCount: 2; elide: Text.ElideRight
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            RowLayout {
                spacing: 6
                Caption { text: "Record"; Layout.fillWidth: true }
                Repeater {
                    model: [["full", "Everything"], ["requests", "Requests only"], ["off", "Off"]]
                    Action {
                        required property var modelData
                        text: modelData[1]; selected: panel.ui.history.privacy === modelData[0]
                        hint: modelData[0] === "full" ? "Requests, steps and replies" : modelData[0] === "requests" ? "Only what you asked and how it ended" : "Record nothing"
                        onClicked: panel.ui.toClient({cmd: "history", what: "set", privacy: modelData[0], q: historyFind.text.trim()})
                    }
                }
            }
            RowLayout {
                spacing: 6
                Caption { text: "Keep"; Layout.fillWidth: true }
                Repeater {
                    model: [[7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "Forever"]]
                    Action {
                        required property var modelData
                        text: modelData[1]; selected: panel.ui.history.days === modelData[0]
                        onClicked: panel.ui.toClient({cmd: "history", what: "set", days: modelData[0], q: historyFind.text.trim()})
                    }
                }
            }
            RowLayout {
                spacing: 6
                Action { symbol: "download"; fallback: "↓"; text: "Export"; hint: "Save the history as JSON to Downloads"
                         onClicked: panel.ui.toClient({cmd: "history", what: "export", format: "json", q: historyFind.text.trim()}) }
                Action { text: "CSV"; hint: "Save as a spreadsheet"
                         onClicked: panel.ui.toClient({cmd: "history", what: "export", format: "csv", q: historyFind.text.trim()}) }
                Action { text: "Markdown"; hint: "Save as a readable document"
                         onClicked: panel.ui.toClient({cmd: "history", what: "export", format: "md", q: historyFind.text.trim()}) }
                Item { Layout.fillWidth: true }
                Action {
                    symbol: "delete"; fallback: "×"
                    text: historyPage.confirmClear ? "Delete all " + panel.ui.history.total + "? Click again" : "Clear history"
                    selected: historyPage.confirmClear; accent: "#ff9aa8"
                    enabled: panel.ui.history.total > 0
                    onClicked: {
                        if (!historyPage.confirmClear) { historyPage.confirmClear = true; return }
                        historyPage.confirmClear = false
                        panel.ui.toClient({cmd: "history", what: "clear"})
                    }
                }
            }
        }
    }
}
