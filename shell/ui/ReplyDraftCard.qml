import QtQuick
import QtQuick.Layouts
import "c"

// Editable reply / message draft (card type "reply").
//
// In:  recipients [string | {name, addr}], subject, text (the draft body; `body` is taken by Card), tones [{id,label}], tone, channel, state, error
// Out: send(draft), edit(text), cancel(), retone(tone), closed()
// `phase` (not `state`, reserved by Qt): drafting | retoning | sending | sent | failed.
// Sending is always two steps: Send (or Ctrl+Enter) opens an inline confirm, only "Send now" emits send().
// Esc: closes the confirm first, then cancel(); the host keeps the draft in History.
Card {
    id: root

    property var recipients: []
    property string subject: ""
    property string text: ""
    property var tones: []
    property string tone: ""
    property string channel: "email"
    property string phase: "drafting"
    property string error: ""

    signal send(var draft)
    signal edit(string text)
    signal cancel()
    signal retone(string tone)
    signal closed()

    readonly property bool confirming: _confirming && (phase === "drafting" || phase === "sending" || phase === "failed")
    property bool _confirming: false
    property bool _syncing: false
    readonly property int count: recipients ? recipients.length : 0
    readonly property bool hasSubject: subject !== ""
    readonly property bool locked: phase === "retoning" || phase === "sending" || phase === "sent"
    readonly property bool canSend: phase === "drafting" || phase === "failed"

    function _name(r) { return typeof r === "string" ? r : (r.name || r.addr || "") }
    function _addr(r) { return typeof r === "string" ? "" : (r.name && r.addr ? r.addr : "") }
    function _spoken(r) { var a = _addr(r); return _name(r) + (a !== "" ? ", " + a : "") }
    function _toLine() {
        var s = []
        for (var i = 0; i < count; ++i) s.push(_spoken(recipients[i]))
        return s.join("; ")
    }
    readonly property string channelLabel: channel === "email" ? qsTr("Email") : channel === "whatsapp" ? "WhatsApp"
        : channel === "slack" ? "Slack" : channel === "discord" ? "Discord" : channel === "telegram" ? "Telegram" : channel
    readonly property string recipientWord: count === 1 ? qsTr("1 recipient") : qsTr("%1 recipients").arg(count)
    function draft() { return { channel: channel, recipients: recipients, subject: subject, body: field.text, tone: tone } }
    function requestSend() { if (canSend && !_confirming && field.text.trim() !== "" && count > 0) { _confirming = true; confirmReveal.restart() } }
    function backToEdit() { _confirming = false; field.forceActiveFocus() }

    title: count > 0 ? qsTr("Reply to %1").arg(_name(recipients[0])) + (count > 1 ? qsTr(" and %1 more").arg(count - 1) : "") : qsTr("Reply draft")
    subtitle: channelLabel
    icon: channel === "email" ? "mail" : "chat"
    status: phase === "failed" ? "error" : phase === "sent" ? "done" : (phase === "sending" || phase === "retoning") ? "working" : "normal"
    urgency: "normal"
    summary: qsTr("Draft to %1. %2").arg(_toLine()).arg(text)
    activeFocusOnTab: false

    onTextChanged: if (field.text !== text) { _syncing = true; field.text = text; _syncing = false }
    onPhaseChanged: {
        if (phase === "sent") { _confirming = false; live.announce(qsTr("Sent to %1").arg(recipientWord), false) }
        else if (phase === "failed") live.announce(qsTr("Sending failed. %1").arg(error), true)
    }
    Component.onCompleted: { field.text = text; if (visible) field.forceActiveFocus(Qt.TabFocusReason) }

    Keys.onEscapePressed: function (e) { if (confirming) backToEdit(); else if (phase !== "sent") cancel(); else closed(); e.accepted = true }
    Shortcut { sequences: ["Ctrl+Return", "Ctrl+Enter"]; enabled: root.activeFocus && root.canSend; onActivated: root.requestSend() }

    Announcer { id: live }
    // --- recipients ---------------------------------------------------------------------------
    RowLayout {
        Layout.fillWidth: true
        spacing: 12
        Label { text: qsTr("To"); role: "caption"; dim: true; Layout.preferredWidth: 52; Layout.alignment: Qt.AlignTop; Layout.topMargin: 4 }
        Flow {
            id: toFlow
            Layout.fillWidth: true
            spacing: 6
            Accessible.role: Accessible.List
            Accessible.name: qsTr("Recipients")
            readonly property int shown: Math.min(root.count, 4)
            Repeater {
                model: toFlow.shown
                Rectangle {
                    required property int index
                    readonly property var r: root.recipients[index]
                    height: 24
                    width: Math.min(toFlow.width, chipRow.implicitWidth + 16)
                    radius: Theme.r.xs
                    color: Theme.surfaceRaised
                    border.width: Theme.hc ? 1 : 0
                    border.color: Theme.text
                    Accessible.role: Accessible.ListItem
                    Accessible.name: root._spoken(r)
                    Row {
                        id: chipRow
                        anchors.centerIn: parent
                        spacing: 6
                        Text { text: root._name(r); color: Theme.text; font: Type.font("caption"); renderType: Text.NativeRendering
                            anchors.verticalCenter: parent.verticalCenter; elide: Text.ElideRight; Accessible.ignored: true
                            width: Math.min(implicitWidth, toFlow.width - 16 - (addrT.visible ? addrT.width + 6 : 0)) }
                        Text { id: addrT; visible: text !== "" && toFlow.shown <= 2; text: root._addr(r); color: Theme.textDim
                            font: Type.font("caption"); renderType: Text.NativeRendering; anchors.verticalCenter: parent.verticalCenter; Accessible.ignored: true }
                    }
                }
            }
            Rectangle {
                visible: root.count > toFlow.shown
                height: 24; width: moreT.implicitWidth + 16; radius: Theme.r.xs
                color: "transparent"; border.width: 1; border.color: Theme.strokeStrong
                Text { id: moreT; anchors.centerIn: parent; text: qsTr("+%1 more").arg(root.count - toFlow.shown)
                    color: Theme.textDim; font: Type.font("caption"); renderType: Text.NativeRendering }
            }
            Label { visible: root.count === 0; text: qsTr("No recipient"); role: "caption"; color: Theme.danger }
        }
    }
    // --- subject ------------------------------------------------------------------------------
    RowLayout {
        visible: root.hasSubject
        Layout.fillWidth: true
        spacing: 12
        Label { text: qsTr("Subject"); role: "caption"; dim: true; Layout.preferredWidth: 52; Layout.alignment: Qt.AlignTop }
        Label { Layout.fillWidth: true; text: root.subject; role: "bodyStrong"; maximumLineCount: 2; elide: Text.ElideRight }
    }
    // --- message ------------------------------------------------------------------------------
    TextField {
        id: field
        Layout.fillWidth: true
        label: qsTr("Message")
        placeholder: qsTr("Write your reply")
        multiline: true
        lines: 5
        clearable: false
        readOnly: root.locked
        opacity: root.phase === "retoning" ? 0.6 : 1
        help: root.phase === "retoning" ? "" : qsTr("Edits are kept as you type.")
        error: root.canSend && root.text !== "" && field.text.trim() === "" ? qsTr("The message is empty.") : ""
        Behavior on opacity { NumberAnimation { duration: Motion.base } }
        inputField.onTextChanged: if (!root._syncing) editTimer.restart()
        KeyNavigation.tab: toneGroup
        Timer { id: editTimer; interval: 400; onTriggered: root.edit(field.text) }
    }
    // --- tone ---------------------------------------------------------------------------------
    ColumnLayout {
        visible: root.tones.length > 0 && root.phase !== "sent"
        Layout.fillWidth: true
        spacing: 6
        RowLayout {
            spacing: 8
            Label { text: qsTr("Tone"); role: "bodyStrong" }
            Spinner { visible: root.phase === "retoning"; size: 16 }
            Label { visible: root.phase === "retoning"; text: qsTr("Rewriting"); role: "caption"; dim: true }
        }
        ChipGroup {
            id: toneGroup
            Layout.fillWidth: true
            label: qsTr("Tone")
            options: root.tones
            current: root.tone
            enabled: root.phase === "drafting" || root.phase === "failed"
            onChanged: if (current !== root.tone) { root.tone = current; root.retone(current) }
            KeyNavigation.tab: cancelBtn
            KeyNavigation.backtab: field
        }
    }
    // --- result banners -------------------------------------------------------------------------
    Banner {
        visible: root.phase === "failed"
        Layout.fillWidth: true
        severity: "danger"
        title: qsTr("Could not send")
        text: root.error !== "" ? root.error : qsTr("Nothing was sent. Your draft is safe.")
        actionText: qsTr("Retry")
        onAction: root.requestSend()
    }
    Banner {
        visible: root.phase === "sent"
        Layout.fillWidth: true
        severity: "success"
        text: qsTr("Sent to %1.").arg(root.recipientWord)
        actionText: qsTr("Close")
        onAction: root.closed()
    }
    // --- inline confirm (medium risk) -----------------------------------------------------------
    Rectangle {
        id: confirm
        visible: root.confirming
        Layout.fillWidth: true
        implicitHeight: confirmCol.implicitHeight + 32
        radius: Theme.r.sm
        color: Theme.surfaceRaised
        border.width: Theme.hc ? 2 : 1
        border.color: Theme.hc ? Theme.text : Theme.tint(Theme.accent, 0.6)
        opacity: 1
        Accessible.role: Accessible.Grouping
        Accessible.name: root.count === 1 ? qsTr("Send to 1 recipient") : qsTr("Send to %1 recipients").arg(root.count)
        NumberAnimation on opacity { id: confirmReveal; running: false; from: 0; to: 1; duration: Motion.base }
        onVisibleChanged: if (visible) backBtn.forceActiveFocus(Qt.TabFocusReason)
        ColumnLayout {
            id: confirmCol
            anchors.fill: parent; anchors.margins: 16
            spacing: 12
            RowLayout {
                spacing: 8
                Icon { name: "send"; size: 20; color: Theme.accentText }
                Label { text: root.count === 1 ? qsTr("Send to 1 recipient") : qsTr("Send to %1 recipients").arg(root.count); role: "subtitle" }
            }
            Rectangle { Layout.fillWidth: true; height: 1; color: Theme.stroke }
            Label { Layout.fillWidth: true; text: root._toLine(); role: "caption"; dim: true; maximumLineCount: 2; elide: Text.ElideRight }
            Label { visible: root.hasSubject; Layout.fillWidth: true; text: root.subject; role: "bodyStrong"; maximumLineCount: 1; elide: Text.ElideRight }
            Label { Layout.fillWidth: true; text: field.text; role: "bodyLg"; maximumLineCount: 6; elide: Text.ElideRight }
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Label { Layout.fillWidth: true; Layout.alignment: Qt.AlignVCenter; text: qsTr("This sends now and cannot be recalled."); role: "caption"; faint: true }
                Button { id: backBtn; text: qsTr("Keep editing"); variant: "secondary"; enabled: root.phase !== "sending"; onClicked: root.backToEdit()
                    KeyNavigation.tab: sendNow; KeyNavigation.right: sendNow }
                Button { id: sendNow; text: root.phase === "sending" ? qsTr("Sending") : qsTr("Send now"); variant: "primary"; iconName: "send"; busy: root.phase === "sending"
                    onClicked: if (root.phase !== "sending") root.send(root.draft())
                    KeyNavigation.backtab: backBtn; KeyNavigation.left: backBtn }
            }
        }
    }
    // --- actions ----------------------------------------------------------------------------------
    RowLayout {
        visible: !root.confirming && root.phase !== "sent"
        Layout.fillWidth: true
        spacing: 8
        Label { Layout.fillWidth: true; Layout.alignment: Qt.AlignVCenter; text: root.phase === "retoning" ? "" : qsTr("Review before it goes out."); role: "caption"; faint: true }
        Button { id: cancelBtn; text: qsTr("Cancel"); variant: "subtle"; enabled: root.phase !== "sending"; onClicked: root.cancel()
            KeyNavigation.tab: sendBtn; KeyNavigation.backtab: toneGroup }
        Button {
            id: sendBtn
            text: qsTr("Send")
            variant: "primary"
            iconName: "send"
            enabled: root.canSend && field.text.trim() !== "" && root.count > 0
            reason: root.count === 0 ? qsTr("Add a recipient first") : field.text.trim() === "" ? qsTr("Write a message first")
                : root.phase === "retoning" ? qsTr("Wait for the rewrite to finish") : ""
            onClicked: root.requestSend()
            KeyNavigation.backtab: cancelBtn
        }
        KeyCap { keys: ["Ctrl", "Enter"]; visible: sendBtn.enabled; Layout.alignment: Qt.AlignVCenter }
    }
}
