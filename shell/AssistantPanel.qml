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
    readonly property bool available: ui.expanded && !ui.busy && !ui.confirm && !ui.listening && !ui.transcribing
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
        GradientStop { position: 0; color: panel.ui.hc ? "#000000" : panel.ui.panelTop }
        GradientStop { position: 1; color: panel.ui.hc ? "#000000" : panel.ui.panelBot }
    }
    border.width: ui.hc ? 2 : 1
    border.color: ui.hairline
    function refreshLearned() {
        ui.toClient({cmd: "learn", op: "list", limit: 80})
        ui.toClient({cmd: "learn", op: "stats"})
    }
    Connections {
        target: panel.ui
        function onShowSettingsChanged() { if (panel.ui.showSettings && panel.ui.page === 11) panel.refreshLearned() }
    }
    function close() {
        ui.showSettings = false
        field.forceActiveFocus()
    }
    Keys.onEscapePressed: close()
    component Action: NimbusButton { ui: panel.ui }
    component Caption: Text {
        font.family: panel.ui.sans; font.pixelSize: Math.round(14 * panel.ui.fs); color: panel.ui.ink
    }
    // ---- review pause settings (ui.reviewSettings comes from the daemon; every change goes back through the host)
    readonly property var review: ui.reviewSettings || ({})
    readonly property bool reviewOn: review.enabled !== false
    readonly property real reviewSeconds: review.seconds === undefined ? 5 : Number(review.seconds)
    readonly property var reviewCategories: [["message", "Messages"], ["email", "Emails"], ["post", "Posts"], ["submit", "Forms"],
        ["calendar", "Calendar"], ["git", "Git"], ["bulk_delete", "Bulk deletes"], ["command", "Commands"], ["order_final", "Final order"]]
    function categoryOn(key) { return (review.categories || {})[key] !== false }
    function toggleCategory(key) {
        const next = {}
        for (const c of reviewCategories) next[c[0]] = categoryOn(c[0])
        next[key] = !next[key]
        ui.setReviewSettings({ categories: next })
    }
    // ---- look (hero orb) settings. Defaults match shell.qml: orb only, 112 px, shade sampled from the wallpaper.
    readonly property int orbMin: 80
    readonly property int orbMax: 160
    readonly property int orbStep: 8
    function snapOrbSize(v) {
        const n = (v === null || v === undefined || v === "") ? NaN : Number(v)
        if (!isFinite(n)) return 112
        const s = Math.round(n / orbStep) * orbStep
        return Math.max(orbMin, Math.min(orbMax, s))
    }
    readonly property bool heroOn: ui.heroOrb !== false
    readonly property bool barAlways: ui.alwaysShowBar === true
    readonly property bool orbLook: heroOn && !barAlways          // the orb is what you see while idle
    readonly property int orbPx: snapOrbSize(ui.orbSize === undefined ? 112 : ui.orbSize)
    readonly property bool shadeOn: ui.orbAdaptiveShade !== false
    function setLook(key, value) {
        ui[key] = key === "orbSize" ? snapOrbSize(value) : value
        ui.saveSettings()
    }
    // Linux has the full settings window, so this panel's first page keeps only the quick toggles and an "All settings"
    // button, and the Look tab lives in the window. Windows has no such window and keeps every row here.
    readonly property bool full: ui.hasSettingsApp === true
    property bool forgotten: false
    component Preference: Item {
        id: pref
        required property string label
        required property string description
        required property bool active
        property string buttonName: ""      // objectName of the toggle (tests and accessibility tooling find it by this)
        property real reserve: 0            // room kept free left of the toggle for an extra control
        signal toggle()
        Layout.fillWidth: true
        implicitHeight: labels.implicitHeight
        ColumnLayout {
            id: labels
            anchors.left: parent.left; anchors.right: toggleButton.left; anchors.rightMargin: pref.reserve; spacing: 2
            Caption { text: pref.label; font.weight: Font.Medium }
            Caption { text: pref.description; font.pixelSize: Math.round(12 * panel.ui.fs); color: panel.ui.dim }
        }
        Action {
            id: toggleButton
            objectName: pref.buttonName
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
                    color: pref.active ? panel.ui.cyan : panel.ui.toggleOff
                    border.color: toggleButton.visualFocus ? panel.ui.ink : "transparent"
                    Behavior on color { ColorAnimation { duration: 160 } }
                    Rectangle {
                        x: pref.active ? 21 : 3; y: 3; width: 18; height: 18; radius: 9
                        color: pref.active ? panel.ui.onAccent : panel.ui.ink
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
        // 14 tabs are wider than the 640 px panel: they scroll sideways and the close button stays put.
        Flickable {
            id: tabScroll
            Layout.fillWidth: true; Layout.preferredHeight: tabRow.implicitHeight
            contentWidth: tabRow.implicitWidth; contentHeight: tabRow.implicitHeight
            clip: true; boundsBehavior: Flickable.StopAtBounds; flickableDirection: Flickable.HorizontalFlick
            Row {
                id: tabRow
                spacing: 6
                Repeater {
                    model: ["Settings", "Models", "Quick", "Review", "Widgets", "Gallery", "Look", "History", "Tools", "Hotkeys", "APIs", "Learned", "Camera", "Voice"]
                    Action {
                        required property int index
                        required property string modelData
                        text: modelData
                        visible: !(panel.full && modelData === "Look")
                        selected: panel.ui.page === index
                        accent: panel.ui.violet
                        onClicked: panel.ui.page = index
                    }
                }
            }
        }
        Action { symbol: "close"; fallback: "×"; hint: "Close panel"; onClicked: panel.close() }
    }
    ColumnLayout {
        id: pages
        x: 22; y: 60; width: parent.width - 44
        spacing: 0
        Connections { target: panel.ui; function onPageChanged() { fade.restart(); if (panel.ui.page === 7) panel.ui.toClient({cmd: "history", q: historyFind.text}); if (panel.ui.page === 11) panel.refreshLearned(); if (panel.ui.page === 13) panel.ui.toClient({cmd: "tts"}) } }
        NumberAnimation { id: fade; target: pages; property: "opacity"; from: 0.25; to: 1; duration: 180 }
        ColumnLayout {
            visible: panel.ui.page === 0
            Layout.fillWidth: true; spacing: 16
            Preference {
                visible: !panel.full
                label: "Always listening"
                description: "Listen for requests addressed to Nimbus"
                active: panel.ui.alwaysOn
                onToggle: panel.ui.setAlwaysOn(!active)
            }
            Preference {
                label: "Microphone"
                description: "Choose the input, check the level, test it"
                active: panel.ui.showMic
                onToggle: { panel.ui.showSettings = false; panel.ui.showMic = !active }
            }
            Preference {
                visible: !panel.full && panel.ui.ptt.supported
                label: "Push-to-talk hotkey"
                description: panel.ui.ptt.mode === "hold" ? "Hold the key to talk, let go to send" : "Press once to talk, again to send"
                active: panel.ui.ptt.enabled
                onToggle: panel.ui.setPtt({enabled: !active})
            }
            RowLayout {
                visible: !panel.full && panel.ui.ptt.supported && panel.ui.ptt.enabled
                spacing: 10
                FocusScope {
                    id: pttKey
                    property bool capturing: false
                    Layout.fillWidth: true; implicitHeight: 38
                    activeFocusOnTab: true
                    onActiveFocusChanged: if (!activeFocus) capturing = false
                    // Qt key event -> "Ctrl+Alt+K"; null while only modifiers are down. The daemon validates it.
                    function combo(e) {
                        const k = e.key
                        if ([Qt.Key_Control, Qt.Key_Alt, Qt.Key_Shift, Qt.Key_Meta, Qt.Key_Super_L, Qt.Key_Super_R, Qt.Key_AltGr].indexOf(k) >= 0) return null
                        let name = ""
                        if (k >= Qt.Key_A && k <= Qt.Key_Z) name = String.fromCharCode(k)
                        else if (k >= Qt.Key_0 && k <= Qt.Key_9) name = String.fromCharCode(k)
                        else if (k >= Qt.Key_F1 && k <= Qt.Key_F24) name = "F" + (k - Qt.Key_F1 + 1)
                        else if (k === Qt.Key_Space) name = "Space"
                        else if (k === Qt.Key_Return || k === Qt.Key_Enter) name = "Enter"
                        else if (k === Qt.Key_Tab) name = "Tab"
                        else if (k === Qt.Key_QuoteLeft) name = "grave"
                        else if (k === Qt.Key_Minus) name = "minus"
                        else if (k === Qt.Key_Equal) name = "equal"
                        else return null
                        const m = e.modifiers
                        return [(m & Qt.ControlModifier) ? "Ctrl" : "", (m & Qt.AltModifier) ? "Alt" : "",
                                (m & Qt.ShiftModifier) ? "Shift" : "", (m & Qt.MetaModifier) ? "Super" : "", name]
                            .filter(x => x !== "").join("+")
                    }
                    Keys.onPressed: e => {
                        if (!capturing) { if (e.key === Qt.Key_Return || e.key === Qt.Key_Space) { capturing = true; e.accepted = true } return }
                        e.accepted = true
                        if (e.key === Qt.Key_Escape) { capturing = false; return }
                        const c = combo(e)
                        if (c) { capturing = false; panel.ui.setPtt({key: c}) }
                    }
                    Rectangle {
                        anchors.fill: parent; radius: 11; color: "#101220"
                        border.color: pttKey.capturing || pttKey.activeFocus ? panel.ui.cyan : panel.ui.hairline
                        Text {
                            anchors.centerIn: parent
                            text: pttKey.capturing ? "Press the new key combination…" : panel.ui.ptt.key
                            color: pttKey.capturing ? panel.ui.dim : panel.ui.ink
                            font.family: panel.ui.sans; font.pixelSize: 13
                        }
                        MouseArea { anchors.fill: parent; onClicked: { pttKey.forceActiveFocus(); pttKey.capturing = true } }
                    }
                }
                Repeater {
                    model: [["hold", "Hold"], ["toggle", "Toggle"]]
                    Action {
                        required property var modelData
                        implicitWidth: 76; implicitHeight: 36
                        text: modelData[1]; selected: panel.ui.ptt.mode === modelData[0]
                        onClicked: panel.ui.setPtt({mode: modelData[0]})
                    }
                }
            }
            Caption {
                visible: !panel.full && panel.ui.ptt.supported && panel.ui.ptt.enabled && text !== ""
                text: panel.ui.ptt.error || (panel.ui.ptt.platform === "hyprland" ? "Also add to hyprland.conf to keep it after a restart:\n" + (panel.ui.ptt.hypr || []).join("\n") : "")
                Layout.fillWidth: true; font.pixelSize: 11; color: panel.ui.ptt.error ? panel.ui.danger : panel.ui.dim
                wrapMode: Text.Wrap; font.family: panel.ui.ptt.error ? panel.ui.sans : "monospace"
            }
            RowLayout {
                visible: !panel.full
                spacing: 10
                Caption { text: "Ask before"; Layout.fillWidth: true }
                Repeater {
                    // Extreme only (default): payments, permanent deletes, messages to people you did not name, public posts.
                    // More: also sending messages, deleting anything, installing apps and writing outside granted folders.
                    model: [["extreme", "Extreme only"], ["more", "More"]]
                    Action {
                        required property var modelData
                        text: modelData[1]; selected: panel.ui.askBefore === modelData[0]
                        onClicked: { panel.ui.askBefore = modelData[0]; panel.ui.saveSettings() }
                    }
                }
            }
            Preference {
                label: "Quiet"
                description: "Show Nimbus as muted while you work"
                active: panel.ui.quiet
                onToggle: { panel.ui.quiet = !active; panel.ui.saveSettings() }
            }
            Preference {
                buttonName: "reviewMaster"
                label: "Review pause"
                description: "A short hold before Nimbus sends, posts or submits."
                active: panel.reviewOn
                reserve: 120
                onToggle: panel.ui.setReviewSettings({ enabled: !active })
                Action {
                    objectName: "reviewCustomize"
                    anchors.right: parent.right; anchors.rightMargin: 58; anchors.verticalCenter: parent.verticalCenter
                    text: "Customize"; hint: "Review pause options"
                    onClicked: panel.ui.page = 3
                }
            }
            RowLayout {
                visible: !panel.windows && !panel.full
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
            // Feedback: how much Nimbus narrates while it works. Failures, confirms and stops always show.
            RowLayout {
                Caption { text: "Feedback"; Layout.fillWidth: true }
                Repeater {
                    model: [["quiet", "Quiet"], ["normal", "Normal"], ["detailed", "Detailed"]]
                    Action {
                        required property var modelData
                        text: modelData[1]
                        hint: "Feedback  ·  " + modelData[1]
                        selected: (panel.ui.feedbackLevel || "normal") === modelData[0]
                        onClicked: panel.ui.setFeedback(modelData[0])
                    }
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            RowLayout {
                visible: panel.full
                Action {
                    objectName: "allSettings"
                    symbol: "tune"; fallback: "⚙"; text: "All settings"; selected: true
                    hint: "Open the full settings window"
                    onClicked: { panel.ui.showSettings = false; panel.ui.openFullSettings() }
                }
                Item { Layout.fillWidth: true }
            }
            RowLayout {
                visible: !panel.full
                Action {
                    symbol: "health_and_safety"; fallback: "✓"; text: "Test my setup"
                    hint: "Check the model, voice, browser extension and desktop control"
                    onClicked: { ui.diagnose = { running: true, checks: [], summary: { head: "Checking…" } }; ui.showSettings = false; ui.toClient({cmd: "diagnose"}) }
                }
                Action { symbol: "download"; text: "Save debug report"; onClicked: ui.toClient({cmd: "debug"}) }
                Action { visible: !panel.windows; symbol: "smartphone"; text: "Phone access"; onClicked: ui.openPhone() }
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
                    font.family: panel.ui.sans; font.pixelSize: Math.round(13 * panel.ui.fs)
                    placeholderText: "Server address followed by an optional key"
                    placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                    background: Rectangle { radius: 11; color: panel.ui.field; border.color: server.activeFocus ? panel.ui.cyan : panel.ui.hairline }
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
                Layout.fillWidth: true; font.pixelSize: Math.round(12 * panel.ui.fs); color: panel.ui.dim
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
                        implicitWidth: chip.implicitWidth + 22; implicitHeight: Math.round(28 * panel.ui.fs); radius: 14
                        activeFocusOnTab: true
                        Accessible.role: Accessible.CheckBox
                        Accessible.name: modelData.name + (modelData.has ? ", key saved" : ", no key")
                        Accessible.checked: picked
                        function toggle() { provs.chosen = picked ? "" : modelData.id; panel.ui.keyMsg = ""; if (!picked) keyField.forceActiveFocus() }
                        Keys.onReturnPressed: toggle()
                        Keys.onSpacePressed: toggle()
                        Accessible.onPressAction: toggle()
                        color: picked ? Qt.alpha(panel.ui.cyan, 0.22) : Qt.rgba(1, 1, 1, 0.06)
                        border.width: activeFocus ? 3 : 1
                        border.color: activeFocus ? panel.ui.ink : picked ? panel.ui.cyan : (modelData.has ? Qt.alpha(panel.ui.cyan, 0.5) : "transparent")
                        Text {
                            id: chip; anchors.centerIn: parent
                            text: (modelData.has ? "✓ " : "") + modelData.name
                            font.family: panel.ui.sans; font.pixelSize: Math.round(12 * panel.ui.fs); color: panel.ui.ink
                        }
                        MouseArea {
                            anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                            onClicked: toggle()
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
                    font.family: panel.ui.sans; font.pixelSize: Math.round(13 * panel.ui.fs)
                    placeholderText: modelPage.chosenKey && modelPage.chosenKey.has
                                     ? "Saved " + modelPage.chosenKey.hint + " · paste to replace"
                                     : "Paste your " + (modelPage.chosenKey ? modelPage.chosenKey.name : "") + " API key"
                    placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                    background: Rectangle { radius: 11; color: panel.ui.field; border.color: keyField.activeFocus ? panel.ui.cyan : panel.ui.hairline }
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
                Action {
                    visible: modelPage.chosenKey !== null && modelPage.chosenKey.has
                    text: "Test"; implicitWidth: 66; implicitHeight: 36
                    onClicked: { panel.ui.providerMsg = "Testing " + modelPage.chosenKey.name + "…"; panel.ui.toClient({cmd: "provider_test", provider: provs.chosen}) }
                }
            }
            Caption {
                readonly property var k: modelPage.chosenKey
                visible: text !== ""
                text: panel.ui.keyMsg !== "" ? panel.ui.keyMsg
                      : (k && k.env ? "Set by the environment variable; Nimbus uses that one."
                      : (k && k.help ? "Get a key at " + k.help : ""))
                Layout.fillWidth: true; font.pixelSize: Math.round(12 * panel.ui.fs); color: panel.ui.dim
                wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
            }
            Caption {
                visible: text !== ""; text: panel.ui.providerMsg
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim
                wrapMode: Text.Wrap; maximumLineCount: 4; elide: Text.ElideRight
            }
            RowLayout {
                spacing: 10
                Action {
                    text: addForm.visible ? "Close" : "Add any provider"; implicitHeight: 34; implicitWidth: 150
                    onClicked: addForm.visible = !addForm.visible
                }
                Action {
                    text: "Find local models"; implicitHeight: 34; implicitWidth: 150
                    onClicked: { panel.ui.providerMsg = "Looking for Ollama, LM Studio…"; panel.ui.toClient({cmd: "provider_detect"}) }
                }
            }
            ColumnLayout {  // a provider by URL: OpenAI-compatible, Anthropic-compatible or Gemini
                id: addForm
                visible: false
                Layout.fillWidth: true; spacing: 8
                property string kind: "openai"
                Row {
                    spacing: 6
                    Repeater {
                        model: [["openai", "OpenAI-compatible"], ["anthropic", "Anthropic-compatible"], ["gemini", "Gemini"]]
                        delegate: Rectangle {
                            required property var modelData
                            readonly property bool picked: addForm.kind === modelData[0]
                            implicitWidth: kindText.implicitWidth + 22; implicitHeight: 28; radius: 14
                            color: picked ? Qt.alpha(panel.ui.cyan, 0.22) : Qt.rgba(1, 1, 1, 0.06)
                            border.color: picked ? panel.ui.cyan : "transparent"
                            Text {
                                id: kindText; anchors.centerIn: parent; text: parent.modelData[1]
                                font.family: panel.ui.sans; font.pixelSize: 12; color: panel.ui.ink
                            }
                            MouseArea {
                                anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                                onClicked: addForm.kind = parent.modelData[0]
                            }
                        }
                    }
                }
                Repeater {
                    id: fields
                    model: [["provName", "Name, like My gateway", false], ["provUrl", addForm.kind === "gemini" ? "Base URL (empty = Google's)" : "Base URL, like https://host/v1", false],
                            ["provKey", "API key (empty for a local server)", true], ["provModels", "Model names, only if it has no model list", false]]
                    delegate: TextField {
                        required property var modelData
                        Layout.fillWidth: true; implicitHeight: 38
                        leftPadding: 12
                        echoMode: modelData[2] ? TextInput.Password : TextInput.Normal
                        font.family: panel.ui.sans; font.pixelSize: 13
                        placeholderText: modelData[1]
                        placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                        background: Rectangle { radius: 11; color: "#101220"; border.color: parent.activeFocus ? panel.ui.cyan : panel.ui.hairline }
                    }
                }
                Action {
                    primary: true; text: "Check and add"; implicitWidth: 130; implicitHeight: 36
                    onClicked: {
                        var f = {provName: fields.itemAt(0), provUrl: fields.itemAt(1), provKey: fields.itemAt(2), provModels: fields.itemAt(3)}
                        if (!f.provName.text.trim()) { f.provName.forceActiveFocus(); return }
                        if (addForm.kind !== "gemini" && !f.provUrl.text.trim()) { f.provUrl.forceActiveFocus(); return }
                        panel.ui.providerMsg = "Checking…"
                        panel.ui.toClient({cmd: "provider_add", kind: addForm.kind, name: f.provName.text.trim(),
                                           url: f.provUrl.text.trim() || "https://generativelanguage.googleapis.com/v1beta",
                                           key: f.provKey.text.trim(), models: f.provModels.text.trim()})
                        f.provKey.clear()
                    }
                }
            }
        }
        ColumnLayout {
            id: reviewPage
            visible: panel.ui.page === 3
            Layout.fillWidth: true; spacing: 14
            Caption {
                Layout.fillWidth: true; wrapMode: Text.Wrap; font.pixelSize: 12; color: panel.ui.dim
                text: panel.reviewOn ? "Nimbus holds for a few seconds before the final click. Say “just send it” to skip the hold, or “wait” to stop it."
                                     : "Review pause is off. Turn it on from the Settings page."
            }
            ColumnLayout {
                objectName: "reviewOptions"
                Layout.fillWidth: true; spacing: 14
                enabled: panel.reviewOn
                opacity: panel.reviewOn ? 1 : 0.45
                Behavior on opacity { NumberAnimation { duration: 160 } }
                RowLayout {
                    spacing: 6
                    Caption { text: "Hold for"; Layout.fillWidth: true }
                    Repeater {
                        model: [["Off", 0], ["2 s", 2], ["3 s", 3], ["5 s", 5], ["8 s", 8], ["10 s", 10]]
                        Action {
                            required property var modelData
                            text: modelData[0]
                            selected: Math.abs(panel.reviewSeconds - modelData[1]) < 0.05
                            hint: modelData[1] === 0 ? "No hold" : "Hold for " + modelData[1] + " seconds"
                            onClicked: panel.ui.setReviewSettings({ seconds: modelData[1] })
                        }
                    }
                }
                Caption {
                    visible: !chipsMatch
                    readonly property bool chipsMatch: [0, 2, 3, 5, 8, 10].some(v => Math.abs(panel.reviewSeconds - v) < 0.05)
                    Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim
                    text: "Custom hold: " + panel.reviewSeconds + " s (set in the config file)"
                }
                Caption { text: "Pause before" }
                Flow {
                    Layout.fillWidth: true; spacing: 6
                    Repeater {
                        model: panel.reviewCategories
                        delegate: Rectangle {
                            id: catChip
                            required property var modelData
                            objectName: "reviewCat_" + modelData[0]
                            signal toggle()
                            readonly property bool picked: panel.categoryOn(modelData[0])
                            implicitWidth: catText.implicitWidth + 22; implicitHeight: 28; radius: 14
                            color: picked ? Qt.alpha(panel.ui.cyan, 0.22) : panel.ui.wash
                            border.color: picked ? panel.ui.cyan : "transparent"
                            Accessible.role: Accessible.CheckBox
                            Accessible.name: modelData[1]
                            Accessible.checked: picked
                            Text {
                                id: catText; anchors.centerIn: parent
                                text: (catChip.picked ? "✓ " : "") + catChip.modelData[1]
                                font.family: panel.ui.sans; font.pixelSize: 12; color: panel.ui.ink
                            }
                            MouseArea {
                                anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                                onClicked: catChip.toggle()
                            }
                            onToggle: panel.toggleCategory(modelData[0])
                        }
                    }
                }
                Preference {
                    buttonName: "reviewHover"
                    label: "Move the pointer to the button"
                    description: "Rest the pointer on the button while it counts down."
                    active: panel.review.hover !== false
                    onToggle: panel.ui.setReviewSettings({ hover: !active })
                }
                Preference {
                    buttonName: "reviewLearn"
                    label: "Learn from my choices"
                    description: "Offer a shorter hold if you often skip it."
                    active: panel.review.learn !== false
                    onToggle: panel.ui.setReviewSettings({ learn: !active })
                }
                RowLayout {
                    spacing: 10
                    Action {
                        objectName: "reviewForget"
                        symbol: "delete_history"; fallback: "↺"; text: "Forget what it learned"
                        onClicked: { panel.ui.forgetReviewLearning(); panel.forgotten = true }
                    }
                    Caption {
                        visible: panel.forgotten; text: "Forgotten."
                        font.pixelSize: 12; color: panel.ui.dim
                    }
                }
            }
        }
        ColumnLayout {
            id: toolsPage
            visible: panel.ui.page === 8
            Layout.fillWidth: true; spacing: 10
            onVisibleChanged: if (visible) panel.ui.toClient({cmd: "mcp", action: "list"})
            Caption {
                text: "Tools from MCP servers"
            }
            Caption {
                visible: panel.ui.mcp.length === 0
                text: "None yet. Add a server below, or import the ones Claude already uses."
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim; wrapMode: Text.Wrap
            }
            ListView {
                id: servers
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(190, contentHeight)
                clip: true; spacing: 4
                model: panel.ui.mcp
                ScrollBar.vertical: ScrollBar {}
                delegate: Rectangle {
                    id: srow
                    required property var modelData
                    width: servers.width - 12; height: 44; radius: 11
                    color: Qt.rgba(1, 1, 1, 0.05)
                    Rectangle {
                        x: 12; anchors.verticalCenter: parent.verticalCenter
                        width: 8; height: 8; radius: 4
                        color: srow.modelData.state === "ready" ? "#8fefcd"
                             : srow.modelData.state === "failed" ? "#ff8a8a"
                             : srow.modelData.state === "connecting" ? "#ffd293" : panel.ui.dim
                    }
                    Column {
                        x: 30; width: parent.width - 30 - buttons.width - 12
                        anchors.verticalCenter: parent.verticalCenter
                        Text {
                            width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                            text: srow.modelData.name + (srow.modelData.state === "ready" ? "  ·  " + srow.modelData.tools + " tools" : "")
                            font.family: panel.ui.sans; font.pixelSize: 13; font.weight: Font.Medium; color: panel.ui.ink
                        }
                        Text {
                            width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                            text: srow.modelData.error !== "" ? srow.modelData.error : srow.modelData.what
                            font.family: panel.ui.sans; font.pixelSize: 11; color: panel.ui.dim
                        }
                    }
                    Row {
                        id: buttons
                        anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        Action {
                            text: srow.modelData.enabled ? "On" : "Off"
                            selected: srow.modelData.enabled
                            hint: (srow.modelData.enabled ? "Turn off " : "Turn on ") + srow.modelData.name
                            onClicked: panel.ui.toClient({cmd: "mcp", action: "toggle", name: srow.modelData.name, on: !srow.modelData.enabled})
                        }
                        Action {
                            symbol: "delete"; fallback: "×"; hint: "Remove " + srow.modelData.name
                            onClicked: panel.ui.toClient({cmd: "mcp", action: "remove", name: srow.modelData.name})
                        }
                    }
                }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            RowLayout {
                spacing: 10
                TextField {
                    id: mcpField
                    Layout.fillWidth: true; implicitHeight: 38
                    leftPadding: 12
                    font.family: panel.ui.sans; font.pixelSize: 13
                    placeholderText: "A command (npx -y some-server) or a URL"
                    placeholderTextColor: panel.ui.dim; color: panel.ui.ink
                    background: Rectangle { radius: 11; color: "#101220"; border.color: mcpField.activeFocus ? panel.ui.cyan : panel.ui.hairline }
                    onAccepted: addMcp.addServer()
                }
                Action {
                    id: addMcp
                    primary: true; text: "Add"; implicitWidth: 76; implicitHeight: 36
                    function addServer() {
                        if (!mcpField.text.trim()) { mcpField.forceActiveFocus(); return }
                        panel.ui.mcpMsg = "Connecting…"
                        panel.ui.toClient({cmd: "mcp", action: "add", text: mcpField.text.trim()})
                        mcpField.clear()
                    }
                    onClicked: addServer()
                }
            }
            RowLayout {
                Action {
                    symbol: "download"; fallback: "↓"; text: "Import from Claude"
                    hint: "Add the servers found in Claude Desktop and Claude Code settings"
                    onClicked: { panel.ui.mcpMsg = "Looking…"; panel.ui.toClient({cmd: "mcp", action: "import"}) }
                }
                Item { Layout.fillWidth: true }
            }
            Caption {
                visible: text !== ""
                text: panel.ui.mcpMsg !== "" ? panel.ui.mcpMsg : "Anything that could change something asks you first."
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim
                wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
            }
        }
        ColumnLayout {
            id: widgetsPage
            visible: panel.ui.page === 4
            Layout.fillWidth: true; spacing: 8
            Caption {
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim; wrapMode: Text.Wrap
                text: panel.ui.widgetList.length === 0
                      ? "No widgets yet. Add one below, or say “add a clock widget”."
                      : "Drag a widget to move it, drag its corner to resize. Say “hide the clock widget” to put one away."
            }
            Rectangle {   // the widget runtime wants a yes: deleting one, or letting one read a device on your network
                visible: panel.ui.widgetConfirm !== null && panel.ui.widgetConfirm.kind !== "action"
                Layout.fillWidth: true; implicitHeight: askRow.implicitHeight + 20; radius: 14
                color: "#1fffffff"; border.color: panel.ui.cyan
                RowLayout {
                    id: askRow
                    anchors { fill: parent; margins: 10 }
                    spacing: 8
                    Caption {
                        Layout.fillWidth: true; font.pixelSize: 13; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
                        text: panel.ui.widgetConfirm ? panel.ui.widgetConfirm.prompt : ""
                    }
                    Action { text: "Yes"; primary: true; onClicked: panel.ui.toClient({ cmd: "widget_answer", token: panel.ui.widgetConfirm.token, ok: true }) }
                    Action { text: "No"; onClicked: panel.ui.toClient({ cmd: "widget_answer", token: panel.ui.widgetConfirm.token, ok: false }) }
                }
            }
            Repeater {
                model: panel.ui.widgetList.slice(0, 8)
                RowLayout {
                    id: wrow
                    required property var modelData
                    Layout.fillWidth: true; spacing: 8
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 0
                        Caption { Layout.fillWidth: true; text: wrow.modelData.name; elide: Text.ElideRight }
                        Caption {
                            Layout.fillWidth: true; font.pixelSize: 12; elide: Text.ElideRight
                            color: wrow.modelData.broken ? panel.ui.danger : panel.ui.dim
                            text: wrow.modelData.broken ? (wrow.modelData.errors.length ? wrow.modelData.errors[0] : "Needs fixing")
                                  : (wrow.modelData.visible ? "Shown" : "Hidden") + " · " + (wrow.modelData.layer === "overlay" ? "floating" : "on the desktop")
                        }
                    }
                    Action {
                        visible: !wrow.modelData.broken
                        symbol: wrow.modelData.visible ? "visibility_off" : "visibility"; fallback: wrow.modelData.visible ? "Hide" : "Show"
                        hint: wrow.modelData.visible ? "Hide" : "Show"
                        onClicked: panel.ui.toClient({ cmd: wrow.modelData.visible ? "widget_hide" : "widget_show", id: wrow.modelData.id })
                    }
                    Action {
                        symbol: "delete"; fallback: "Delete"; hint: "Delete (asks first)"; accent: panel.ui.danger
                        onClicked: panel.ui.toClient({ cmd: "widget_delete", id: wrow.modelData.id })
                    }
                }
            }
            Caption {
                visible: panel.ui.widgetList.length > 8
                font.pixelSize: 12; color: panel.ui.dim
                text: "and " + (panel.ui.widgetList.length - 8) + " more in the widgets folder"
            }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: panel.ui.widgetTemplates
                    Action {
                        required property string modelData
                        text: "+ " + modelData.replace("-", " ")
                        selected: true; accent: panel.ui.violet
                        onClicked: panel.ui.toClient({ cmd: "widget_create", template: modelData })
                    }
                }
            }
        }
        WidgetGallery {
            visible: panel.ui.page === 5
            ui: panel.ui
        }
        ApiPage {
            visible: panel.ui.page === 10
            Layout.fillWidth: true
            ui: panel.ui
        }
        AppearancePage {
            visible: panel.ui.page === 6 && !panel.full
            Layout.fillWidth: true
            ui: panel.ui
        }
        ColumnLayout {
            id: lookPage
            objectName: "lookPage"
            visible: panel.ui.page === 6 && !panel.full
            Layout.fillWidth: true; spacing: 16
            Preference {
                buttonName: "lookHero"
                label: "Orb only"
                description: "Idle and working show just the orb. Click it to open the bar."
                active: panel.heroOn
                onToggle: panel.setLook("heroOrb", !active)
            }
            Preference {
                buttonName: "lookBar"
                label: "Always show the bar"
                description: "Keep the full command bar on screen, as before."
                active: panel.barAlways
                onToggle: panel.setLook("alwaysShowBar", !active)
            }
            ColumnLayout {
                objectName: "lookOptions"
                Layout.fillWidth: true; spacing: 16
                enabled: panel.orbLook
                opacity: panel.orbLook ? 1 : 0.45
                Behavior on opacity { NumberAnimation { duration: 160 } }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 6
                    RowLayout {
                        Caption { text: "Orb size"; font.weight: Font.Medium; Layout.fillWidth: true }
                        Caption { objectName: "orbSizeLabel"; text: panel.orbPx + " px"; color: panel.ui.dim; font.pixelSize: 12 }
                    }
                    Slider {
                        id: sizeSlider
                        objectName: "orbSizeSlider"
                        Layout.fillWidth: true
                        from: panel.orbMin; to: panel.orbMax; stepSize: panel.orbStep
                        snapMode: Slider.SnapAlways
                        value: panel.orbPx
                        Accessible.name: "Orb size"
                        onMoved: panel.setLook("orbSize", value)
                        background: Item {
                            implicitHeight: 24
                            Rectangle {
                                x: 0; y: parent.height / 2 - 1.5; width: parent.width; height: 3; radius: 1.5
                                color: "#46495d"
                                Rectangle { width: sizeSlider.visualPosition * parent.width; height: parent.height; radius: 1.5; color: panel.ui.cyan }
                            }
                        }
                        handle: Rectangle {
                            x: sizeSlider.visualPosition * (sizeSlider.availableWidth - width) + (sizeSlider.width - sizeSlider.availableWidth) / 2
                            y: (sizeSlider.height - height) / 2
                            width: sizeSlider.pressed ? 20 : 16; height: width; radius: width / 2
                            color: panel.ui.ink
                            Behavior on width { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }
                        }
                    }
                    Caption { text: "The orb on screen resizes as you drag."; font.pixelSize: 12; color: panel.ui.dim }
                }
                Preference {
                    buttonName: "lookShade"
                    label: "Adapt to the wallpaper"
                    description: "A faint shade behind the orb keeps it readable on bright wallpapers."
                    active: panel.shadeOn
                    onToggle: panel.setLook("orbAdaptiveShade", !active)
                }
            }
        }
        ColumnLayout {
            id: voicePage
            visible: panel.ui.page === 13
            Layout.fillWidth: true; spacing: 12
            readonly property var v: panel.ui.tts || ({})
            readonly property var voiceList: v.voices || []
            Preference {
                label: "Speak replies"
                description: "Nimbus reads its answers out loud"
                active: voicePage.v.replies === true
                onToggle: { panel.ui.ttsMsg = ""; panel.ui.toClient({cmd: "tts_set", replies: !active}) }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            Caption { text: "Voice engine" }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: voicePage.v.engines || []
                    delegate: Rectangle {
                        required property var modelData
                        readonly property bool picked: voicePage.v.engine === modelData.id
                        implicitWidth: engineLabel.implicitWidth + 22; implicitHeight: 28; radius: 14
                        opacity: modelData.available ? 1 : 0.45
                        color: picked ? Qt.alpha(panel.ui.cyan, 0.22) : Qt.rgba(1, 1, 1, 0.06)
                        border.color: picked ? panel.ui.cyan : "transparent"
                        Accessible.role: Accessible.Button
                        Accessible.name: modelData.name + (modelData.available ? "" : " (not installed)")
                        Text {
                            id: engineLabel; anchors.centerIn: parent
                            text: modelData.name
                            font.family: panel.ui.sans; font.pixelSize: 12; color: panel.ui.ink
                        }
                        MouseArea {
                            anchors.fill: parent; enabled: modelData.available; cursorShape: Qt.PointingHandCursor
                            onClicked: { panel.ui.ttsMsg = ""; panel.ui.toClient({cmd: "tts_set", engine: modelData.id}) }
                        }
                    }
                }
            }
            Caption { visible: voicePage.voiceList.length > 0; text: "Voice" }
            Flickable {
                visible: voicePage.voiceList.length > 0
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(84, voiceFlow.implicitHeight)
                contentWidth: width; contentHeight: voiceFlow.implicitHeight
                clip: true; boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}
                Flow {
                    id: voiceFlow
                    width: parent.width - 10; spacing: 6
                    Repeater {
                        model: voicePage.voiceList
                        delegate: Rectangle {
                            required property string modelData
                            readonly property bool picked: voicePage.v.voice === modelData
                            implicitWidth: voiceName.implicitWidth + 22; implicitHeight: 28; radius: 14
                            color: picked ? Qt.alpha(panel.ui.violet, 0.24) : Qt.rgba(1, 1, 1, 0.06)
                            border.color: picked ? panel.ui.violet : "transparent"
                            Accessible.role: Accessible.Button
                            Accessible.name: modelData
                            Text {
                                id: voiceName; anchors.centerIn: parent
                                text: modelData
                                font.family: panel.ui.sans; font.pixelSize: 12; color: panel.ui.ink
                            }
                            MouseArea {
                                anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                                onClicked: panel.ui.toClient({cmd: "tts_set", voice: modelData})
                            }
                        }
                    }
                }
            }
            RowLayout {
                spacing: 8
                Caption { text: "Speed"; Layout.fillWidth: true }
                Action {
                    symbol: "remove"; fallback: "−"; hint: "Slower"; implicitWidth: 36
                    enabled: (voicePage.v.rate || 1) > 0.5
                    onClicked: panel.ui.toClient({cmd: "tts_set", rate: Math.max(0.5, (voicePage.v.rate || 1) - 0.1)})
                }
                Caption { text: (voicePage.v.rate || 1).toFixed(1) + "x"; horizontalAlignment: Text.AlignHCenter; Layout.preferredWidth: 44 }
                Action {
                    symbol: "add"; fallback: "+"; hint: "Faster"; implicitWidth: 36
                    enabled: (voicePage.v.rate || 1) < 2
                    onClicked: panel.ui.toClient({cmd: "tts_set", rate: Math.min(2, (voicePage.v.rate || 1) + 0.1)})
                }
            }
            RowLayout {
                spacing: 8
                Action {
                    primary: true; symbol: "play_arrow"; fallback: "▶"; text: "Preview"; implicitHeight: 36; implicitWidth: 110
                    onClicked: { panel.ui.ttsMsg = ""; panel.ui.toClient({cmd: "tts_preview"}) }
                }
                Action { symbol: "volume_up"; fallback: "♪"; text: "Read selected text"; implicitHeight: 36; onClicked: panel.ui.toClient({cmd: "tts_read"}) }
                Action { symbol: "stop"; fallback: "■"; hint: "Stop speaking"; implicitHeight: 36; onClicked: panel.ui.toClient({cmd: "tts_stop"}) }
            }
            Caption {
                readonly property string line: panel.ui.ttsMsg !== "" ? panel.ui.ttsMsg : (voicePage.v.hint || "")
                visible: line !== ""; text: line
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
            visible: panel.ui.page === 9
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
        ColumnLayout {
            id: historyPage
            visible: panel.ui.page === 7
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
        ColumnLayout {
            id: learnedPage
            visible: panel.ui.page === 11
            Layout.fillWidth: true; spacing: 10
            readonly property var st: panel.ui.learnedStats || ({})
            Preference {
                label: "Learn from what I teach"
                description: "Only from what you say or show me, never from pages"
                active: learnedPage.st.mode !== "off"
                onToggle: { panel.ui.toClient({cmd: "learn", op: "mode", mode: active ? "off" : "on"}); panel.refreshLearned() }
            }
            Preference {
                label: "Incognito"
                description: "Learn nothing until you turn it off"
                active: !!learnedPage.st.incognito
                onToggle: { panel.ui.toClient({cmd: "learn", op: "incognito", on: !active}); panel.refreshLearned() }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.ui.hairline }
            ListView {
                id: learnedList
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(250, Math.max(contentHeight, 1))
                clip: true; spacing: 6
                model: panel.ui.learnedItems
                ScrollBar.vertical: ScrollBar {}
                delegate: Rectangle {
                    id: lrow
                    required property var modelData
                    readonly property bool off: modelData.status === "disabled"
                    readonly property bool unsure: modelData.status === "candidate" || modelData.status === "probation" || modelData.status === "suspect"
                    width: learnedList.width - 12; implicitHeight: rowBody.implicitHeight + 16; radius: 12
                    color: Qt.rgba(1, 1, 1, 0.05); border.color: panel.ui.hairline
                    opacity: off ? 0.55 : 1
                    RowLayout {
                        id: rowBody
                        x: 12; y: 8; width: parent.width - 24; spacing: 8
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 1
                            Caption {
                                Layout.fillWidth: true; text: lrow.modelData.text; font.pixelSize: 13
                                wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
                            }
                            Caption {
                                font.pixelSize: 11; color: panel.ui.dim
                                text: lrow.modelData.kind + " · " + (lrow.modelData.trust >= 4 ? "you told me" : lrow.modelData.trust === 3 ? "you showed me" : lrow.modelData.trust === 2 ? "you confirmed" : "I worked it out")
                                      + (lrow.unsure ? " · " + lrow.modelData.status : "") + (lrow.off ? " · off" : "")
                            }
                        }
                        Action {
                            visible: lrow.unsure; text: "Keep"; implicitHeight: 30; implicitWidth: 56
                            hint: "Keep this: it will run without asking after a few good runs"
                            onClicked: panel.ui.toClient({cmd: "learn", op: "confirm", id: lrow.modelData.id})
                        }
                        Action {
                            text: lrow.off ? "On" : "Off"; implicitHeight: 30; implicitWidth: 48
                            hint: lrow.off ? "Turn this back on" : "Stop using this without forgetting it"
                            onClicked: panel.ui.toClient({cmd: "learn", op: lrow.off ? "enable" : "disable", id: lrow.modelData.id})
                        }
                        Action {
                            text: "Forget"; implicitHeight: 30; implicitWidth: 62
                            hint: "Forget this (you can undo it)"
                            onClicked: panel.ui.toClient({cmd: "learn", op: "forget", id: lrow.modelData.id})
                        }
                    }
                }
            }
            Caption {
                visible: text !== ""; text: panel.ui.learnedMsg
                Layout.fillWidth: true; font.pixelSize: 12; color: panel.ui.dim; wrapMode: Text.Wrap
            }
            RowLayout {
                Action { text: "Undo last change"; onClicked: panel.ui.toClient({cmd: "learn", op: "undo", n: 1}) }
                Item { Layout.fillWidth: true }
                Caption {
                    visible: (learnedPage.st.pending_review || 0) > 0
                    text: learnedPage.st.pending_review + " waiting for your review"; font.pixelSize: 12; color: panel.ui.dim
                }
            }
        }
        // ---- Camera: one toggle per feature. Off by default; nothing here is granted by a feature itself.
        ColumnLayout {
            id: cameraPage
            visible: panel.ui.page === 12
            Layout.fillWidth: true; spacing: 14
            readonly property var st: panel.ui.cameraSettings || ({})
            property string cloudAsk: ""     // feature id whose cloud notice is open
            readonly property var asked: (st.features || []).find(f => f.id === cloudAsk) || null
            onVisibleChanged: if (visible) panel.ui.toClient({ cmd: "camera", op: "state" })
            Caption {
                Layout.fillWidth: true; wrapMode: Text.Wrap; font.pixelSize: 12; color: panel.ui.dim
                text: cameraPage.st.killed ? "The camera is switched off. Nothing can use it until you turn it back on."
                    : (cameraPage.st.features || []).length === 0 ? "No camera features are installed yet."
                    : "The camera stays off until you turn a feature on. A dot shows whenever it is reading frames."
            }
            Repeater {
                model: cameraPage.st.features || []
                delegate: ColumnLayout {
                    required property var modelData
                    Layout.fillWidth: true; spacing: 10
                    Preference {
                        label: modelData.title
                        description: modelData.description
                        active: modelData.enabled
                        onToggle: panel.ui.toClient({ cmd: "camera", op: active ? "revoke" : "grant", feature: modelData.id })
                    }
                    Preference {
                        visible: modelData.enabled && modelData.cloud_capable
                        Layout.leftMargin: 18
                        label: "Send frames to cloud model"
                        description: modelData.cloud && cameraPage.st.cloud_target
                                     ? "Frames go to " + cameraPage.st.cloud_target.model + " on " + cameraPage.st.cloud_target.host
                                     : cameraPage.st.cloud_target ? "Frames stay on this computer" : "No cloud model is set up"
                        active: modelData.cloud
                        onToggle: {
                            if (active) panel.ui.toClient({ cmd: "camera", op: "cloud", feature: modelData.id, on: false })
                            else if (cameraPage.st.cloud_target) cameraPage.cloudAsk = modelData.id
                        }
                    }
                }
            }
            // The notice before cloud can turn on: same look as the permission card (amber, because data leaves).
            Rectangle {
                visible: cameraPage.asked !== null && cameraPage.st.cloud_target
                Layout.fillWidth: true
                implicitHeight: notice.implicitHeight + 28
                radius: 18
                gradient: Gradient {
                    GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha("#ffcc91", 0.09)) }
                    GradientStop { position: 1; color: "#171928" }
                }
                border.color: Qt.alpha("#ffcc91", 0.38)
                ColumnLayout {
                    id: notice
                    x: 16; y: 14; width: parent.width - 32; spacing: 10
                    Caption {
                        Layout.fillWidth: true; wrapMode: Text.Wrap
                        text: cameraPage.asked && cameraPage.st.cloud_target
                              ? "Each frame " + cameraPage.asked.title + " looks at will be sent to " + cameraPage.st.cloud_target.model
                                + " on " + cameraPage.st.cloud_target.host + ". The camera dot turns amber while this is on."
                              : ""
                    }
                    RowLayout {
                        spacing: 8
                        Item { Layout.fillWidth: true }
                        Action { text: "Cancel"; onClicked: cameraPage.cloudAsk = "" }
                        Action {
                            text: "Send frames"; primary: true; accent: "#ffcc91"
                            onClicked: {
                                panel.ui.toClient({ cmd: "camera", op: "cloud", feature: cameraPage.cloudAsk, on: true, ack: true })
                                cameraPage.cloudAsk = ""
                            }
                        }
                    }
                }
            }
            Preference {
                label: "Keep camera history on this computer"
                description: "A daily tally of which feature used the camera and for how long. No pictures, no names. Say \"what used the camera\" to see it."
                active: !!(cameraPage.st.ledger && cameraPage.st.ledger.persist)
                onToggle: panel.ui.toClient({ cmd: "camera", op: "ledger_persist", on: !active })
            }
            Caption {
                visible: text !== ""; Layout.fillWidth: true; wrapMode: Text.Wrap; font.pixelSize: 12; color: panel.ui.danger
                text: cameraPage.st.error || ""
            }
            RowLayout {
                spacing: 8
                Action { text: "Forget my face"; symbol: "face_retouching_off"; fallback: "×"; onClicked: panel.ui.toClient({ cmd: "camera", op: "forget_face" }) }
                Action { text: "Clear history"; symbol: "delete_history"; fallback: "×"; onClicked: panel.ui.toClient({ cmd: "camera", op: "ledger_clear" }) }
                Item { Layout.fillWidth: true }
                Action {
                    visible: cameraPage.st.killed === true
                    text: "Turn camera back on"; symbol: "videocam"; fallback: "+"
                    hint: "Features stay off until you enable them"
                    onClicked: panel.ui.toClient({ cmd: "camera", op: "clear", confirmed: true })
                }
                Action {
                    visible: cameraPage.st.killed !== true
                    text: "Camera off"; symbol: "videocam_off"; fallback: "×"
                    accent: panel.ui.danger; selected: true
                    onClicked: panel.ui.toClient({ cmd: "camera", op: "kill" })
                }
            }
        }
    }
}
