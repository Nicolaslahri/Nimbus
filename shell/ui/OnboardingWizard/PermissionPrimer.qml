import QtQuick
import QtQuick.Layouts

// PermissionPrimer: the pre-prompt card Nimbus shows BEFORE an OS permission dialog.
// One permission at a time. Reason and benefit in one line, a primary "Allow", a quiet "Not now".
// After a denial it turns amber: what still works, a way to fix it, and "Check again". Never a dead end.
//
// Colour, size, radius and motion come from Look; icons from Glyph, text from Txt, buttons from Btn.
//
// Host contract:
//   permId     mic | input_control | screen_capture | notifications
//   forText    optional: what the user just asked for ("click the button you pointed at")
//   perm       latest `perm` event payload (the primer ignores other ids)
//   send(cmd, payload)   -> ui.send (perm_check every 2 s while visible, perm_open_settings)
//   allowed()  the user pressed Allow: the host triggers the OS prompt (only mic is asked inside the wizard)
//   dismissed()  "Not now" or Esc;   resolved(result)  "granted" once the grant is seen
FocusScope {
    id: root
    property string permId: "mic"
    property string forText: ""
    property var perm: null
    property string osName: "linux"
    property int pollMs: 2000
    property int waitTimeoutMs: 10000
    property int grantedHoldMs: 900

    // idle (before Allow) -> waiting (Allow pressed) -> granted | denied | unknown. hidden after Not now.
    property string state: "ask"
    property bool checking: false
    signal send(string cmd, var payload)
    signal allowed()
    signal dismissed()
    signal resolved(string result)

    implicitWidth: 640
    implicitHeight: card.implicitHeight
    visible: state !== "hidden"
    Accessible.role: Accessible.Grouping
    Accessible.name: copy.title
    Accessible.description: bodyText.text

    // ------------------------------------------------------------ copy
    readonly property var table: ({
        "mic": {
            icon: "mic",
            title: qsTr("Let Nimbus use your microphone?"),
            reason: qsTr("So you can talk to Nimbus instead of typing. It listens only while you hold the key or say its name."),
            still: qsTr("Typing still works.")
        },
        "input_control": {
            icon: "ads_click",
            title: qsTr("Let Nimbus click and type for you?"),
            reason: qsTr("So Nimbus can click where you point."),
            still: qsTr("Answers, timers and anything that needs no clicking still work.")
        },
        "screen_capture": {
            icon: "screenshot_monitor",
            title: qsTr("Let Nimbus see your screen?"),
            reason: qsTr("So Nimbus can read what is on screen when you ask about it."),
            still: qsTr("Everything that does not need to see the screen still works.")
        },
        "notifications": {
            icon: "notifications",
            title: qsTr("Show notifications?"),
            reason: qsTr("So timers and finished jobs can tell you when you are in another app."),
            still: qsTr("Results still appear in the bar.")
        }
    })
    readonly property var copy: table[permId] !== undefined ? table[permId] : table["mic"]
    readonly property var settings: perm && perm.settings ? perm.settings : ({ kind: "none", target: "", label: "" })
    readonly property bool hasCommand: settings.kind === "command" && settings.target !== ""
    readonly property bool hasLink: settings.kind === "url" && settings.target !== ""
    readonly property color tint: state === "denied" || state === "unknown" ? Look.amber : Look.cyan
    readonly property string how: perm && perm.how ? perm.how : ""

    // ------------------------------------------------------------ state machine
    // Pure function: next state from the current one, an event and (for status events) the reported status.
    function reduce(cur, ev, status) {
        if (cur === "hidden") return cur
        if (ev === "dismiss") return "hidden"
        if (ev === "allow") return cur === "ask" || cur === "unknown" ? "waiting" : cur
        if (ev === "timeout") return cur === "waiting" ? "unknown" : cur
        if (ev === "status") {
            if (status === "granted") return "granted"
            if (cur === "granted") return cur
            if (status === "denied") return "denied"
            // unknown: nothing learned. A recheck from denied or waiting says so honestly; an untouched card stays as it is.
            if (cur === "denied" || cur === "unknown") return "unknown"
            return cur
        }
        return cur
    }
    function apply(ev, status) {
        const next = reduce(state, ev, status)
        if (next !== state) state = next
    }
    onPermChanged: {
        if (!perm || perm.id !== permId) return
        const wasChecking = checking
        checking = false
        // An answer from a poll that nobody asked for must not flip a card the user has not touched into "unknown".
        if (perm.status === "unknown" && !wasChecking && state !== "waiting") return
        apply("status", perm.status)
    }
    onStateChanged: {
        if (state === "granted") holdTimer.restart()
        if (state === "waiting") waitTimer.restart(); else waitTimer.stop()
    }
    function recheck() {
        checking = true
        root.send("perm_check", { id: permId })
    }
    function allow() {
        if (state === "granted" || state === "hidden") return
        apply("allow")
        root.allowed()
        recheck()
    }
    function notNow() {
        apply("dismiss")
        root.dismissed()
    }
    function openSettings() { root.send("perm_open_settings", { id: permId }) }
    function onShown() { recheck() }
    function onHidden() { pollTimer.stop() }

    Timer {   // polls only while the primer is visible and unresolved
        id: pollTimer
        interval: root.pollMs
        repeat: true
        running: root.visible && root.state !== "granted" && root.state !== "hidden"
        onTriggered: root.send("perm_check", { id: root.permId })
    }
    Timer { id: waitTimer; interval: root.waitTimeoutMs; onTriggered: root.apply("timeout") }
    Timer { id: holdTimer; interval: root.grantedHoldMs; onTriggered: root.resolved("granted") }

    Keys.onEscapePressed: root.notNow()
    Keys.onReturnPressed: if (state === "ask" || state === "unknown") root.allow(); else if (state === "denied") root.recheck()
    Component.onCompleted: Qt.callLater(() => { if (visible) forceActiveFocus() })

    opacity: 1
    scale: 1
    onVisibleChanged: if (visible && !Look.reducedMotion) arrive.restart()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: root; property: "opacity"; from: 0; to: 1; duration: Look.arrive }
        NumberAnimation { target: root; property: "scale"; from: Look.arriveScale; to: 1; duration: Look.pop; easing.type: Easing.OutCubic }
    }

    // ------------------------------------------------------------ card
    Rectangle {
        id: card
        width: parent.width
        implicitHeight: body.implicitHeight + 2 * Look.pad
        radius: Look.rCard
        gradient: Gradient {
            GradientStop { position: 0; color: Qt.tint(Look.cardTop, Qt.alpha(root.tint, root.state === "denied" || root.state === "unknown" ? 0.09 : 0.06)) }
            GradientStop { position: 1; color: Look.cardBottom }
        }
        border.width: 1
        border.color: root.state === "ask" ? Look.hairline : Qt.alpha(root.tint, 0.38)
        Behavior on border.color { enabled: !Look.reducedMotion; ColorAnimation { duration: Look.arrive } }

        ColumnLayout {
            id: body
            x: Look.pad; y: Look.pad; width: parent.width - 2 * Look.pad; spacing: Look.gap

            RowLayout {
                Layout.fillWidth: true
                spacing: 12
                Rectangle {
                    implicitWidth: 40; implicitHeight: 40; radius: Look.rTile
                    color: Qt.alpha(root.tint, 0.14)
                    Glyph {
                        anchors.centerIn: parent
                        name: root.state === "granted" ? "check" : root.copy.icon
                        size: 23
                        color: root.tint
                    }
                }
                Txt {
                    Layout.fillWidth: true
                    role: "title"
                    text: root.state === "granted" ? qsTr("Allowed") : root.copy.title
                }
            }

            // Reason and benefit, or (after a denial) what is off and what still works.
            Txt {
                id: bodyText
                Layout.fillWidth: true
                role: "body"
                textFormat: Text.StyledText
                text: root.state === "denied"
                      ? "<font color=\"" + Look.amber + "\">" + qsTr("This is off.") + "</font> " + root.copy.still
                    : root.state === "unknown"
                      ? qsTr("Nimbus cannot tell yet. ") + (root.how !== "" ? root.how : root.copy.reason)
                    : root.state === "granted" ? qsTr("Nimbus can use it now.")
                    : (root.forText !== "" ? root.copy.reason + " " + qsTr("You asked to ") + root.forText + "." : root.copy.reason)
            }

            // Linux fix: a command to read and copy. Nothing here ever runs it.
            Rectangle {
                visible: root.hasCommand && (root.state === "denied" || root.state === "unknown")
                Layout.fillWidth: true
                implicitHeight: cmdRow.implicitHeight + 2 * Look.gapSmall + 4
                radius: Look.rInput
                color: Look.input
                border.width: 1
                border.color: Look.hairline
                RowLayout {
                    id: cmdRow
                    anchors { fill: parent; margins: Look.gapSmall + 2 }
                    spacing: Look.gapSmall
                    TextEdit {
                        id: cmdText
                        Layout.fillWidth: true
                        readOnly: true; selectByMouse: true; wrapMode: TextEdit.WrapAnywhere
                        text: root.settings.target
                        color: Look.ink
                        font.family: Look.mono; font.pixelSize: Look.sizeDetail
                        Accessible.name: qsTr("Command to run")
                        Accessible.role: Accessible.StaticText
                    }
                    Btn {
                        iconName: "content_copy"
                        text: qsTr("Copy")
                        implicitHeight: 32
                        hint: qsTr("Copy the command")
                        onClicked: { cmdText.selectAll(); cmdText.copy(); cmdText.deselect() }
                    }
                }
            }

            RowLayout {
                visible: root.state !== "granted"
                Layout.fillWidth: true
                spacing: 10
                Txt {
                    Layout.fillWidth: true
                    role: "detail"
                    color: root.tint
                    text: root.state === "waiting" ? qsTr("Waiting for your answer…")
                        : root.checking ? qsTr("Checking…") : ""
                }
                Btn {
                    visible: root.state !== "granted"
                    selected: true; accent: Look.ink
                    text: qsTr("Not now")
                    onClicked: root.notNow()
                }
                Btn {
                    visible: root.state === "ask" || root.state === "waiting" || (root.state === "unknown" && !root.hasLink)
                    primary: true; accent: root.tint
                    enabled: root.state !== "waiting"
                    opacity: enabled ? 1 : 0.5
                    text: qsTr("Allow")
                    onClicked: root.allow()
                }
                // denied / unknown: the settings link on Windows, Check again everywhere
                Btn {
                    visible: (root.state === "denied" || root.state === "unknown") && root.hasLink
                    primary: true; accent: root.tint
                    iconName: "open_in_new"
                    text: qsTr("Open settings")
                    onClicked: root.openSettings()
                }
                Btn {
                    visible: root.state === "denied" || root.state === "unknown"
                    selected: true; accent: root.tint
                    primary: !root.hasLink
                    text: qsTr("Check again")
                    onClicked: root.recheck()
                }
            }
        }
    }
}
