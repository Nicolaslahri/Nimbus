import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: prompt
    required property var ui
    readonly property bool review: ui.confirm !== null
    // Optional fields on ui.confirm (set by the shell from the intent/confirm events):
    //   intent: plain outcome sentence ("Send this message to Priya"); falls back to the technical summary
    //   irreversible: bool; tone: "danger" | "amber" | "cyan"; countdown or timeout_s: seconds to answer
    //   takeover: bool, or kind: "login" | "captcha" (shows the quiet Take over button)
    readonly property var cf: review ? ui.confirm : null
    readonly property bool hasIntent: !!(cf && cf.intent)
    readonly property bool irreversible: !!(cf && cf.irreversible)
    readonly property string toneName: cf && cf.tone ? cf.tone : ""
    readonly property color tint: !review ? "#ffcc91"
        : (irreversible || !hasIntent || toneName === "danger") ? ui.danger
        : toneName === "cyan" ? ui.cyan : "#ffcc91"
    readonly property bool canTakeOver: !!(cf && (cf.takeover === true || cf.kind === "login" || cf.kind === "captcha"))
    readonly property real total: cf ? Math.max(1, cf.countdown || cf.timeout_s || 60) : 60
    readonly property string timeoutNote: "You did not answer in time, so Nimbus did not do it."
    readonly property string waitingLabel: "Waiting for you"
    property real now: Date.now()
    property real shownAt: 0      // Return ignores the first half second: a Return typed for something else must never allow
    property real popFrom: 0.95     // start scale of the pop-in (the card stack lowers it in orb-only mode)
    readonly property real seconds: review ? Math.max(0, total - (now - ui.confirm.t0) / 1000) : 0
    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: (ui.expanded || ui.heroCollapsed === true) && review
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: prompt.ui.hc ? "#000000" : Qt.tint(prompt.ui.glassHi, Qt.alpha(prompt.tint, 0.09)) }
        GradientStop { position: 1; color: prompt.ui.hc ? "#000000" : prompt.ui.panelBot }
    }
    border.width: ui.hc ? 2 : 1
    border.color: ui.hc ? tint : Qt.alpha(tint, 0.38)
    onVisibleChanged: if (visible) {
        now = Date.now(); shownAt = now
        Qt.callLater(() => { if (visible) forceActiveFocus() })
        arrive.restart()
    }
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: prompt; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: prompt; property: "scale"; from: prompt.popFrom; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }
    Timer {
        running: prompt.review; interval: 100; repeat: true
        onTriggered: {
            prompt.now = Date.now()
            if (prompt.review && prompt.seconds <= 0) prompt.expire()
        }
    }
    // Unanswered in time: tell the shell so the tray shows the calm timeout line (never "you said no"),
    // then send the deny the daemon needs. The daemon's confirm_result outcome "timeout" is the source of truth.
    function expire() {
        if (typeof ui.confirmTimedOut === "function") ui.confirmTimedOut(timeoutNote)
        ui.answer(false)
    }
    function takeOver() {
        if (!review) return
        if (typeof ui.takeOver === "function") { ui.takeOver(); return }
        ui.toClient({ cmd: "takeover", id: ui.confirm.id })
        ui.answer(false)
    }
    function decide(allow) {
        if (review) {
            now = Date.now()
            if (allow && seconds <= 0) { expire(); return }
            ui.answer(allow)
            return
        }
        // No consent card any more: this prompt is only for the few extreme actions the daemon asks about.
    }
    activeFocusOnTab: true
    Accessible.role: Accessible.AlertMessage
    Accessible.name: (review ? "Nimbus needs your approval. " : "Allow Nimbus to control your computer? ") + "Enter allows, Escape denies"
    Keys.onEscapePressed: decide(false)
    Keys.onReturnPressed: event => {
        event.accepted = true
        if (event.isAutoRepeat || Date.now() - shownAt < 500) return
        decide(true)
    }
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
                    readonly property bool icons: prompt.ui.iconFont
                    font.family: icons ? "Material Symbols Rounded" : prompt.ui.sans
                    font.pixelSize: Math.round(23 * prompt.ui.fs)
                    text: icons ? (prompt.review ? "shield" : "mouse") : "!"
                }
            }
            Text {
                Layout.fillWidth: true; font.family: prompt.ui.sans; font.pixelSize: Math.round(19 * prompt.ui.fs); font.weight: Font.DemiBold
                text: prompt.review ? (ui.confirm.always !== "" ? "Allow access outside your folders?" : "Allow this action?") : "Let Nimbus control your desktop?"
                color: prompt.ui.ink
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 6
            Flickable {
                Layout.fillWidth: true; implicitHeight: Math.min(185, contentHeight)
                contentHeight: description.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}
                Text {
                    id: description
                    width: parent.width - 12; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    font.family: prompt.ui.sans; font.pixelSize: Math.round(15 * prompt.ui.fs); color: prompt.ui.ink; lineHeight: 1.22
                    text: prompt.review ? (prompt.hasIntent ? prompt.cf.intent : prompt.cf.summary) :
                        "In Drive mode, Nimbus can move the pointer, click, scroll and type in any app. It sends screenshots to " + prompt.ui.modelLabel() + ". Press Esc twice to stop."
                }
            }
            Text {
                visible: prompt.review && prompt.irreversible
                Layout.fillWidth: true; wrapMode: Text.Wrap
                font.family: prompt.ui.sans; font.pixelSize: Math.round(13 * prompt.ui.fs); color: prompt.tint
                text: "This cannot be undone."
            }
        }
        Rectangle {
            visible: prompt.review
            Layout.fillWidth: true; implicitHeight: 4; radius: 2; color: prompt.ui.hairline
            Rectangle {
                height: 4; radius: 2; color: prompt.tint
                width: prompt.review ? parent.width * Math.min(1, prompt.seconds / prompt.total) : 0
            }
        }
        RowLayout {
            spacing: 10
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                font.family: prompt.ui.sans; font.pixelSize: Math.round(13 * prompt.ui.fs); color: prompt.tint
                text: prompt.review ? "Auto-deny in " + Math.ceil(prompt.seconds) + "s"
                      : prompt.ui.askDeletes ? "Asking before deletes and more" : "Asking before deletes only"
            }
            NimbusButton {
                visible: prompt.canTakeOver
                ui: prompt.ui; implicitHeight: 38
                text: "Take over"
                onClicked: prompt.takeOver()
            }
            NimbusButton {
                ui: prompt.ui; selected: true; accent: ui.ink; implicitHeight: 38
                text: "Deny  ·  N"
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
