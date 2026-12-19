import QtQuick
import QtQuick.Layouts

// One step that needs admin rights. Nimbus never types a password: the user runs the command in their own terminal
// (or approves the system prompt) and says when it is done.
RepoCard {
    id: card
    required property var stack
    readonly property var ask: stack.elevate || ({})
    readonly property color amber: "#ffca89"
    readonly property bool prompt: ask.mode === "pkexec"
    visible: stack.elevate !== null
    tint: amber

    function done(ok) {
        stack.reply("elevate_done", ask.id, { ok: ok })
        stack.elevate = null
    }
    Keys.onEscapePressed: done(false)
    onVisibleChanged: if (visible) Qt.callLater(() => { if (card.visible) card.forceActiveFocus() })

    RepoHead {
        ui: card.ui; tint: card.tint; symbol: "admin_panel_settings"; fallback: "!"
        title: "Needs admin rights"
    }
    Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        text: card.ask.step || ""
        color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15
    }
    RepoMono { ui: card.ui; lines: 6; visible: !card.prompt; text: card.ask.command || "" }
    Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        text: card.prompt ? "Approve the system prompt that opened. I do not see your password."
                          : "Run this in a terminal and type your password there. I will not type it for you. Press Done when it has finished."
        color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
    }
    RowLayout {
        Layout.fillWidth: true; spacing: 8
        NimbusButton {
            ui: card.ui; implicitHeight: 38; text: "Skip  ·  Esc"
            hint: "Carry on without this step; setup may fail later"
            onClicked: card.done(false)
        }
        NimbusButton {
            visible: !card.prompt
            ui: card.ui; implicitHeight: 38; selected: true; accent: card.tint
            text: "Copy command"; symbol: "content_copy"; fallback: "⧉"
            onClicked: card.ui.toClient({ cmd: "card", what: "copy", arg: card.ask.command || "" })
        }
        Item { Layout.fillWidth: true }
        NimbusButton {
            ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38; text: "Done  ↵"
            onClicked: card.done(true)
        }
    }
    Keys.onReturnPressed: card.done(true)
}
