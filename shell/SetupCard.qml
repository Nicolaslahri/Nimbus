import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// First-run checklist: a brain to think with, voice, and the browser extension. Each step that is not done has a
// button that does it (Nimbus installs its own extension with its own hands). Shared by the Linux and Windows bars.
Rectangle {
    id: card
    required property var ui
    readonly property var st: ui.setup || ({})
    readonly property bool aiOk: st.ai === true
    readonly property bool voiceOk: ui.voiceReady === true
    readonly property bool browserOk: st.browser === true || ui.bridgeUp === true
    readonly property bool allDone: aiOk && voiceOk && browserOk
    readonly property bool wanted: ui.setup !== null && !ui.setupHidden && !later && !(allDone && !justFinished)
    property bool justFinished: false
    // Celebrate only a finish the user watched; "all set" also hides the card for good.
    onAllDoneChanged: if (allDone && visible) { justFinished = true; finishTimer.restart() }
    property bool later: false   // "Later": hidden until Nimbus starts again
    Timer { id: finishTimer; interval: 2600; onTriggered: { card.justFinished = false; card.ui.setupHidden = true; card.ui.saveSettings() } }

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 36
    visible: (ui.expanded || ui.heroCollapsed === true) && wanted && !ui.wizardLive && !ui.busy && ui.confirm === null && !ui.showSettings && ui.diagnose === null && !ui.showMic
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: card.ui.hc ? "#000000" : Qt.tint(card.ui.glassHi, Qt.alpha(card.ui.cyan, 0.06)) }
        GradientStop { position: 1; color: card.ui.hc ? "#000000" : card.ui.panelBot }
    }
    border.width: ui.hc ? 2 : 1
    border.color: ui.hc ? card.ui.ink : Qt.alpha(card.ui.cyan, 0.28)
    onVisibleChanged: if (visible) arrive.restart()
    property real popFrom: 0.95
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: card.popFrom; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }

    readonly property bool icons: card.ui.iconFont

    component Step: RowLayout {
        id: step
        required property string symbol
        required property string title
        required property string detail
        required property bool done
        default property alias buttons: actions.data
        spacing: 12
        Layout.fillWidth: true
        Rectangle {
            implicitWidth: 36; implicitHeight: 36; radius: 12
            color: step.done ? Qt.alpha(card.ui.cyan, 0.16) : card.ui.wash
            Text {
                anchors.centerIn: parent
                font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                font.pixelSize: Math.round(20 * card.ui.fs)
                color: step.done ? card.ui.cyan : card.ui.ink
                text: card.icons ? (step.done ? "check" : step.symbol) : (step.done ? "✓" : "•")
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            Text { text: step.title; font.family: card.ui.sans; font.pixelSize: Math.round(15 * card.ui.fs); font.weight: Font.DemiBold; color: card.ui.ink }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; text: step.detail
                font.family: card.ui.sans; font.pixelSize: Math.round(13 * card.ui.fs); color: card.ui.dim
            }
        }
        RowLayout { id: actions; spacing: 8; visible: !step.done }
    }

    ColumnLayout {
        id: body
        x: 20; y: 18; width: parent.width - 40; spacing: 14
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true
                text: card.allDone ? "You're all set" : "Finish setting up Nimbus"
                font.family: card.ui.sans; font.pixelSize: Math.round(19 * card.ui.fs); font.weight: Font.DemiBold; color: card.ui.ink
            }
            Text {
                visible: !card.allDone
                text: [card.aiOk, card.voiceOk, card.browserOk].filter(x => x).length + " of 3"
                font.family: card.ui.sans; font.pixelSize: Math.round(13 * card.ui.fs); color: card.ui.dim
            }
        }
        Step {
            symbol: "neurology"; title: "A brain"; done: card.aiOk
            detail: card.aiOk ? "Thinking with " + card.ui.modelLabel() + ". Change it any time from the model menu."
                                + (card.st.servers_found && card.st.servers_found.length ? " Also found here: " + card.st.servers_found.join(", ") + "." : "")
                  : card.st.claude ? "Sign in with your Claude plan, or connect a model server."
                  : "Use your Claude plan (installed for you), or a model server. Ollama, LM Studio and the ChatGPT "
                    + "or MiniMax apps are found by themselves when installed."
            NimbusButton {
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 34
                text: card.st.claude === true ? "Sign in" : "Get Claude"
                onClicked: {
                    card.ui.toClient({ cmd: "signin" })
                    card.ui.status = card.st.claude === true ? "Sign in in the window that opened…"
                                                             : "Installing Claude in the window that opened, then sign in there…"
                }
            }
            NimbusButton {
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 34; text: "Use a server"
                hint: "Add a model server or an API key"
                onClicked: { card.ui.page = 1; card.ui.showSettings = true }
            }
            NimbusButton {
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 34; text: "Look again"
                hint: "Search this computer for Ollama, LM Studio and other tools"
                onClicked: { card.ui.toClient({ cmd: "rescan" }); card.ui.status = "Looking for models…" }
            }
        }
        Step {
            symbol: "mic"; title: "Voice"; done: card.voiceOk
            detail: card.voiceOk ? "Just say “Nimbus, …”"
                  : card.st.voice_packages === false ? (Qt.platform.os === "windows"
                      ? "The speech packages are not installed. Run the Nimbus installer again without -NoVoice. Typing works already."
                      : "The speech package (faster-whisper) is not installed. Typing works already.")
                  : card.st.mic === "none" ? "No microphone found. Plug one in or enable it in Sound settings. Typing works already."
                  : card.st.mic === "blocked" ? "Windows is blocking microphone access for apps. Allow it in Settings. Typing works already."
                  : "Getting the speech model ready. Typing works already."
            NimbusButton {
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 34
                visible: card.st.mic === "none" || card.st.mic === "blocked"
                text: card.st.mic === "blocked" ? "Open privacy settings" : "Open sound settings"
                onClicked: card.ui.toClient({ cmd: "setup_fix", what: "mic" })
            }
        }
        Text {
            visible: card.voiceOk
            Layout.leftMargin: 48
            text: "Choose or test the microphone"
            font.family: card.ui.sans; font.pixelSize: 13; color: micMa.containsMouse ? card.ui.ink : card.ui.cyan
            MouseArea {
                id: micMa; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                onClicked: card.ui.showMic = true
            }
        }
        Step {
            symbol: "language"; title: "Web pages"; done: card.browserOk
            detail: card.browserOk ? "The browser extension is connected."
                  : !card.st.browser_app ? "No Chrome, Edge or Chromium found. Install one to let Nimbus work in web pages."
                  : !card.aiOk ? "Needs a brain first (step 1): Nimbus does the clicking itself."
                  : "Found " + card.st.browser_app + ". Nimbus installs its extension itself, just watch."
            NimbusButton {
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 34; text: "Set up for me"
                enabled: card.aiOk && !!card.st.browser_app
                onClicked: card.ui.send("install your browser extension")
            }
        }
        Step {  // only when Premiere Pro is installed; not part of the "of 3" count
            visible: card.st.premiere === true
            symbol: "movie_edit"; title: "Premiere Pro"; done: card.st.premiere_connected === true
            detail: card.st.premiere_connected === true ? "Connected. Try “add a marker” or “cut here”."
                  : card.st.premiere_panel === true
                    ? (card.st.premiere_running === true ? "Installed. Restart Premiere once to connect it."
                                                        : "Installed. It connects when you open Premiere.")
                  : card.st.premiere_error ? "Could not set up the panel: " + card.st.premiere_error
                  : "Setting up the Nimbus panel in Premiere…"
            NimbusButton {
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 34
                visible: card.st.premiere_panel !== true
                text: card.st.premiere_error ? "Try again" : "Set up now"
                onClicked: card.ui.toClient({ cmd: "setup_fix", what: "premiere" })
            }
        }
        Step {  // video editing needs ffmpeg; Nimbus downloads its own copy (not part of the "of 3" count)
            visible: Qt.platform.os === "windows" && card.st.ffmpeg === false
            symbol: "video_settings"; title: "Video tools"; done: card.st.ffmpeg === true
            detail: "FFmpeg is missing, so cutting, silence removal and captions cannot run yet."
            NimbusButton {
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 34; text: "Install FFmpeg"
                onClicked: card.ui.send("install ffmpeg")
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap
            visible: Qt.platform.os === "windows"
            text: "Tip: Ctrl+Space opens Nimbus from anywhere, Ctrl+Alt+Space talks. Drag the orb to move it."
            font.family: card.ui.sans; font.pixelSize: Math.round(12 * card.ui.fs); color: card.ui.dim
        }
        RowLayout {
            visible: !card.allDone
            Layout.fillWidth: true; spacing: 18
            Text {
                text: "Test my setup"
                activeFocusOnTab: true
                Accessible.role: Accessible.Button
                Accessible.name: "Test my setup"
                Accessible.onPressAction: testMa.clicked(null)
                Keys.onReturnPressed: testMa.clicked(null)
                Keys.onSpacePressed: testMa.clicked(null)
                Rectangle { visible: parent.activeFocus; anchors.fill: parent; anchors.margins: -4; radius: 6; color: "transparent"; border.width: 2; border.color: card.ui.ink }
                font.family: card.ui.sans; font.pixelSize: Math.round(13 * card.ui.fs); color: testMa.containsMouse ? card.ui.ink : card.ui.dim
                MouseArea {
                    id: testMa; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: { card.ui.diagnose = { running: true, checks: [], summary: { head: "Checking…" } }; card.ui.toClient({ cmd: "diagnose" }) }
                }
            }
            Item { Layout.fillWidth: true }
            Text {
                text: "Later"
                activeFocusOnTab: true
                Accessible.role: Accessible.Button
                Accessible.name: "Set up later"
                Accessible.onPressAction: card.later = true
                Keys.onReturnPressed: card.later = true
                Keys.onSpacePressed: card.later = true
                Rectangle { visible: parent.activeFocus; anchors.fill: parent; anchors.margins: -4; radius: 6; color: "transparent"; border.width: 2; border.color: card.ui.ink }
                font.family: card.ui.sans; font.pixelSize: Math.round(13 * card.ui.fs); color: laterMa.containsMouse ? card.ui.ink : card.ui.dim
                MouseArea {
                    id: laterMa; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: card.later = true
                }
            }
        }
    }
}
