import QtQuick
import QtQuick.Layouts

// Step "try" (part 9, plan 4.7): clickable sample commands that run for real through the normal `run` path, plus a field
// to type your own. The result card is the normal bar's; this step never draws a result or a demo of its own.
//
// Daemon in : live.tryit {chips[{id,label,needs,run}], last{n,id,ok,wins}}   last = how the latest run really ended
//             live.first_win {id, ms}
// Daemon out: tryit_chips (on show), tryit_stop (on hide), run {text, mode:"drive"}
// Host out  : ui_set {key:"alwaysOn", value} when the wake word card is answered "Turn on"/"Not now" (a bar setting)
//             ui_set {key:"sessionHint", value:"Press <talk key> to talk"} on Done (the bar keeps it for the session)
// Done calls advance(): the wizard marks onboarding complete and folds into the bar.
FocusScope {
    id: root

    // ---- step contract ----
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: "linux"
    property bool busy: false
    property real maxCardHeight: 460              // the wizard host sets this; the body scrolls beyond it
    signal send(string cmd, var payload)
    signal advance()
    signal skip()
    signal back()
    function onShown() {
        var l = live.tryit ? live.tryit.last : null
        seenN = l ? l.n : -1
        send("tryit_chips", {})
        frame.focusHeading()
    }
    function onHidden() { send("tryit_stop", {}) }

    // ---- state ----
    property string runningId: ""          // chip id, "custom" for typed text, "" when nothing runs
    property string doneId: ""
    property bool won: false
    property int localWins: 0
    property bool failed: false
    property bool wakeAnswered: false
    property int seenN: -1
    property string talkKey: (ob && ob.talkKey) ? ob.talkKey : (osName === "windows" ? "Ctrl+Alt+Space" : "Super+Alt+Z")
    readonly property var chips: (live.tryit && live.tryit.chips) ? live.tryit.chips : []
    readonly property bool loaded: live.tryit !== undefined && live.tryit !== null
    readonly property bool running: runningId !== ""
    readonly property int wins: Math.max(localWins, (ob && ob.winsCount) ? ob.winsCount : 0)
    readonly property bool offerWake: won && wins >= 3 && !wakeAnswered
    readonly property var icons: ({ "timer": "timer", "screen": "screenshot_monitor", "newtab": "language",
                                    "marker": "movie_edit", "summarise": "auto_awesome" })

    implicitWidth: frame.implicitWidth
    implicitHeight: frame.implicitHeight

    function run(id, text) {
        text = (text || "").trim()
        if (text === "" || running) return
        failed = false
        runningId = id
        send("run", { text: text, mode: "drive" })     // the normal path: the bar's result card shows what happened
    }
    function finish() {
        send("ui_set", { key: "sessionHint", value: qsTr("Press %1 to talk").arg(talkKey) })
        advance()
    }
    function answerWake(on) {
        wakeAnswered = true
        send("ui_set", { key: "alwaysOn", value: on })
    }

    onLiveChanged: {
        var w = live.first_win
        if (w) won = true
        var l = live.tryit ? live.tryit.last : null
        if (l && l.n !== seenN) {
            seenN = l.n
            runningId = ""
            if (l.ok === true) {
                failed = false
                won = true
                doneId = l.id || ""
                localWins = Math.max(localWins + 1, l.wins || 0)
            } else {
                failed = true
            }
        }
    }

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "try"
        maxCardHeight: root.maxCardHeight
        title: qsTr("Try something")
        lead: qsTr("Pick one, or type your own. These run for real.")
        primaryText: qsTr("Done")
        primaryEnabled: root.won
        skipText: root.won ? "" : qsTr("Skip for now")
        focus: true
        onPrimary: root.finish()
        onSkip: root.skip()
        onBack: root.back()

        Flow {
            Layout.fillWidth: true
            spacing: Look.gapSmall
            Repeater {
                model: root.chips
                delegate: SampleChip {
                    required property var modelData
                    text: modelData.label
                    iconName: root.icons[modelData.id] || "bolt"
                    phase: root.runningId === modelData.id ? "running" : root.won && root.doneId === modelData.id ? "done" : "idle"
                    blocked: root.running
                    onClicked: root.run(modelData.id, modelData.run)
                }
            }
        }
        Txt { visible: !root.loaded; Layout.fillWidth: true; role: "detail"; text: qsTr("Looking for commands…") }

        // Type your own: the same path as the chips.
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 40
            radius: Look.rInput
            color: Look.input
            border.width: 1
            border.color: entry.activeFocus ? Look.cyan : Look.hairline
            Behavior on border.color { ColorAnimation { duration: Look.arrive } }
            TextInput {
                id: entry
                anchors { left: parent.left; right: sendBtn.left; verticalCenter: parent.verticalCenter; leftMargin: 14; rightMargin: 8 }
                font.family: Look.sans
                font.pixelSize: Look.sizeBody
                color: Look.ink
                selectionColor: Look.violet
                selectedTextColor: Look.onAccent
                clip: true
                readOnly: root.running
                renderType: Text.NativeRendering
                Accessible.role: Accessible.EditableText
                Accessible.name: qsTr("Type your own")
                onAccepted: { if (text.trim() !== "") { root.run("custom", text); text = "" } }
                Text {
                    visible: entry.text === ""
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTr("Type your own")
                    font: entry.font
                    color: Look.dim
                    renderType: Text.NativeRendering
                    Accessible.ignored: true
                }
            }
            Rectangle {
                id: sendBtn
                anchors { right: parent.right; rightMargin: 5; verticalCenter: parent.verticalCenter }
                width: 30; height: 30; radius: Look.rButton
                color: Qt.alpha(Look.cyan, sendArea.containsMouse ? 0.22 : 0.13)
                opacity: entry.text.trim() !== "" && !root.running ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: Look.arrive } }
                Accessible.role: Accessible.Button
                Accessible.name: qsTr("Run")
                Accessible.onPressAction: entry.accepted()
                Glyph { anchors.centerIn: parent; name: "arrow_upward"; size: 18; color: Look.cyan }
                MouseArea { id: sendArea; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                            enabled: parent.opacity > 0; onClicked: entry.accepted() }
            }
        }

        // The real result card is in the bar. This line only says a command is running, or that it did not work.
        Txt { visible: root.running; Layout.fillWidth: true; role: "detail"; color: Look.violet; text: qsTr("Running…") }
        Txt {
            visible: root.failed && !root.running
            Layout.fillWidth: true
            role: "detail"
            color: Look.danger
            text: qsTr("That did not work. Try another one.")
        }

        WinBanner { Layout.fillWidth: true; visible: root.won && !root.offerWake }

        // Wake word, offered once after the third success. One row so the card never needs to scroll.
        Rectangle {
            Layout.fillWidth: true
            visible: root.offerWake
            implicitHeight: Math.max(wakeText.implicitHeight, 36) + 28
            radius: Look.rTile
            color: Look.tile
            border.width: 1
            border.color: Look.tileLine
            Accessible.role: Accessible.Grouping
            Accessible.name: qsTr("Want to say Nimbus instead of pressing a key?")
            RowLayout {
                anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 14 }
                spacing: Look.gapSmall
                Txt { id: wakeText; Layout.fillWidth: true; role: "step"; text: qsTr("Want to say Nimbus instead of pressing a key?") }
                Btn { text: qsTr("Turn on"); selected: true; onClicked: root.answerWake(true) }
                Btn { text: qsTr("Not now"); onClicked: root.answerWake(false) }
            }
        }
    }
}
