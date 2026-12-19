import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Asks for one secret (an API key, a token) for a repo being set up. The field hides what is typed, asks the input
// method not to remember or predict it, and is cleared the moment the card closes. The value goes straight to the
// daemon, into the app's own .env; it never touches chat, a model, the plan or a log. The bar is also hidden from the
// screen Nimbus reads while this is open (the whole panel is reported as its own window).
RepoCard {
    id: card
    required property var stack
    readonly property var ask: stack.secret || ({})
    visible: stack.secret !== null
    tint: ui.violet
    onVisibleChanged: if (!visible) value.text = ""; else Qt.callLater(() => { if (card.visible) value.forceActiveFocus() })

    function send(save) {
        const id = ask.id
        const v = save ? value.text : ""
        value.text = ""
        stack.reply("secret", id, { value: v === "" ? null : v })
        stack.secret = null
    }
    Keys.onEscapePressed: send(false)

    RepoHead {
        ui: card.ui; tint: card.tint; symbol: "key"; fallback: "•"
        title: card.ask.label || ("Needs " + (card.ask.key || "a key"))
        caption: card.ask.optional ? "Optional" : ""
    }
    Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        text: card.ask.hint || ""; visible: text !== ""
        color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15; lineHeight: 1.15
    }
    TextField {
        id: value
        Layout.fillWidth: true; implicitHeight: 42
        echoMode: TextInput.Password
        inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase | Qt.ImhHiddenText
        placeholderText: card.ask.key || "Value"; placeholderTextColor: card.ui.dim
        color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15
        selectByMouse: false; leftPadding: 14; rightPadding: 14
        Accessible.name: card.ask.key || "Secret value"
        Accessible.passwordEdit: true
        background: Rectangle { radius: 11; color: "#101220"; border.color: value.activeFocus ? card.ui.cyan : card.ui.hairline }
        onAccepted: if (text !== "") card.send(true)
    }
    RowLayout {
        Layout.fillWidth: true; spacing: 10
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            text: "Saved only in this app's own settings file, readable only by you. I never see it or send it anywhere else."
            color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
        }
        NimbusButton {
            ui: card.ui; implicitHeight: 38; text: card.ask.optional ? "Skip" : "Not now"
            onClicked: card.send(false)
        }
        NimbusButton {
            ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38; text: "Save  ↵"
            enabled: value.text !== ""
            onClicked: card.send(true)
        }
    }
}
