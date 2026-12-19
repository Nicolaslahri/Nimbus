import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "ConfirmSheet"

// ConfirmSheet: the one confirmation surface for baseline `confirm`, guard verdicts and drive consent.
//
// Daemon events in : confirm {id, summary, countdown_s}, guard {verdict, rule, why, action}, risk {...}
//                    -> host maps them to the properties below and sets shown = true.
// Command out      : decide(promptId, allow, scope)  ->  ui.send("confirm", {id, ok: allow, scope})
//
// Safety contract
//  - Default focus is Deny. Esc denies. Return on Deny denies.
//  - Allow is reachable by Tab, then Return (low/medium) or by holding Return/Space/pointer for holdMs (high).
//  - Y/N shortcuts exist for low and medium only (and are ignored for the first guardMs after showing,
//    so a key typed while the sheet appears cannot approve anything).
//  - The countdown can only deny. It never allows.
//  - Tab and Shift+Tab cycle inside the sheet. Focus returns to where it was when the sheet closes.
//  - Host: while `exclusiveFocus` is true, request wlr KeyboardFocus.Exclusive; release when it turns false.
FocusScope {
    id: root

    // ---- in ----
    property string promptId: ""                 // QML reserves `id`; maps to the event's "id"
    property string risk: "medium"               // low | medium | high
    property string title: ""
    property string summary: ""
    property string preview: ""                  // exact text/command/paths the action will touch
    property string rule: ""                     // guard rule id, e.g. "delete-click"
    property string why: ""                      // guard reason, plain sentence
    property bool untrusted: false               // action text derived from page/file/message content
    property int countdownS: 60                  // 0 = no auto-deny
    property var scopeOptions: ["once"]          // subset of once | task | always
    property string verb: ""                     // Allow button label, e.g. "Delete 14 files"
    property bool shown: false
    property int holdMs: 1000                    // high risk only
    property int guardMs: 500                    // ignore approval input right after showing
    property int dialogWidth: 460

    // ---- out ----
    signal decide(string promptId, bool allow, string scope)

    // ---- state ----
    readonly property bool exclusiveFocus: shown && !_resolved
    property bool _resolved: false
    property int remaining: countdownS
    property string scope: "once"
    property Item _restore: null
    property double _endMs: 0
    property double _shownMs: 0
    readonly property bool holds: risk === "high"
    readonly property bool shortcuts: risk === "low" || risk === "medium"
    readonly property color riskInk: risk === "high" ? Theme.danger : risk === "medium" ? Theme.warning : Theme.accentText
    readonly property string riskGlyph: risk === "high" ? "error" : risk === "medium" ? "warning" : "info"
    readonly property string riskName: risk === "high" ? qsTr("High risk") : risk === "medium" ? qsTr("Medium risk") : qsTr("Low risk")
    readonly property string allowText: verb !== "" ? verb : qsTr("Allow")
    readonly property var scopeModel: {
        var names = { "once": qsTr("Just this once"), "task": qsTr("For this task"), "always": qsTr("Always for this") }
        var out = []
        for (var i = 0; i < scopeOptions.length; ++i) {
            var s = scopeOptions[i]
            if (names[s] === undefined) continue
            if (s === "always" && risk === "high") continue          // never offer a blanket yes for high risk
            out.push({ id: s, label: names[s] })
        }
        return out
    }

    anchors.fill: parent
    visible: shown
    focus: shown
    Accessible.role: Accessible.Dialog
    Accessible.name: title
    Accessible.description: summary + (rule !== "" ? ". " + qsTr("Rule %1").arg(rule) : "") + (why !== "" ? ". " + why : "")

    function open() { shown = true }
    function _guardOpen() { return Date.now() - _shownMs >= guardMs }
    function _resolve(allow, sc) {
        if (_resolved) return
        _resolved = true
        holdAnim.stop(); allowBtn.hold = 0
        var id = promptId
        shown = false
        if (_restore) _restore.forceActiveFocus(Qt.OtherFocusReason)
        decide(id, allow, allow ? sc : "once")
    }
    function _deny() { _resolve(false, "once") }
    function _allow() { if (_guardOpen()) _resolve(true, scope) }

    onShownChanged: {
        if (!shown) return
        _resolved = false
        _restore = Window.window ? Window.window.activeFocusItem : null
        scope = scopeModel.length > 0 ? scopeModel[0].id : "once"
        remaining = countdownS
        _endMs = Date.now() + countdownS * 1000
        _shownMs = Date.now()
        allowBtn.hold = 0
        denyBtn.forceActiveFocus(Qt.TabFocusReason)
        announcer.announce(qsTr("%1. %2. %3").arg(riskName).arg(title).arg(summary), true)
    }

    Keys.onPressed: function (e) {
         if (e.key === Qt.Key_Escape) { _deny(); e.accepted = true }
        else if (shortcuts && !e.modifiers && e.key === Qt.Key_Y) { _allow(); e.accepted = true }
        else if (shortcuts && !e.modifiers && e.key === Qt.Key_N) { _deny(); e.accepted = true }
    }

    // Key release bubbles up from the focused button (a Keys.onReleased on the Button itself never fired in testing).
    Keys.onReleased: function (e) {
        if (holds && !e.isAutoRepeat && (e.key === Qt.Key_Return || e.key === Qt.Key_Enter)) { allowBtn._end(); e.accepted = true }
    }

    Announcer { id: announcer }

    // ---- countdown (deny only) ----
    Timer {
        interval: 250; repeat: true
        running: root.shown && !root._resolved && root.countdownS > 0
        onTriggered: {
            var left = Math.max(0, Math.ceil((root._endMs - Date.now()) / 1000))
            if (left === root.remaining) return
            root.remaining = left
            if (left === 30 || left === 10)
                announcer.announce(qsTr("%1 seconds left, then Nimbus will deny").arg(left), left === 10)
            if (left <= 0) root._deny()
        }
    }

    // ---- scrim ----
    Rectangle {
        anchors.fill: parent
        color: Theme.scrim
        opacity: root.shown ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Motion.base } }
        MouseArea { anchors.fill: parent }      // never dismisses a risky prompt
    }

    // ---- sheet ----
    Item {
        id: sheet
        width: Math.min(root.dialogWidth, root.width - 32)
        height: Math.min(col.implicitHeight + 2 * Theme.sp.xxl, root.height * 0.9)
        anchors.centerIn: parent
        scale: root.shown || Motion.reduced ? 1 : Motion.popFrom
        opacity: root.shown ? 1 : 0
        Behavior on scale { NumberAnimation { duration: Motion.slow; easing.type: Motion.enter } }
        Behavior on opacity { NumberAnimation { duration: Motion.base } }

        Elevation { level: 3; radius: Theme.r.lg }
        Rectangle {
            anchors.fill: parent
            radius: Theme.r.lg
            color: Theme.surfaceBase
            border.width: Theme.hc ? 2 : 1
            border.color: Theme.hc ? Theme.text : Theme.stroke
        }
        // risk edge: glyph + text carry the meaning, the bar only reinforces it
        Rectangle {
            visible: root.risk !== "low"
            x: 1; y: Theme.r.lg; width: 3; height: parent.height - 2 * Theme.r.lg
            color: root.riskInk
        }

        ColumnLayout {
            id: col
            anchors.fill: parent
            anchors.margins: Theme.sp.xxl
            spacing: Theme.sp.md

            // header
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Rectangle {
                    Layout.alignment: Qt.AlignTop
                    implicitWidth: 40; implicitHeight: 40
                    radius: Theme.r.sm
                    color: Theme.tint(root.riskInk, 0.14)
                    border.width: Theme.hc ? 1 : 0
                    border.color: Theme.text
                    Icon { anchors.centerIn: parent; name: root.riskGlyph; size: 24; color: root.riskInk; filled: true }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.xs          // 4: Devanagari matras need headroom under the caption
                    Label { text: root.riskName; role: "caption"; color: root.riskInk; Layout.fillWidth: true }
                    Label {
                        text: root.title
                        role: "subtitle"
                        Layout.fillWidth: true
                        maximumLineCount: 3
                        elide: Text.ElideRight
                        Accessible.ignored: true
                    }
                }
                CountdownRing {
                    visible: root.countdownS > 0
                    Layout.alignment: Qt.AlignTop
                    total: root.countdownS
                    remaining: root.remaining
                }
            }

            Label {
                visible: root.summary !== ""
                Layout.fillWidth: true
                text: root.summary
                maximumLineCount: 6
                elide: Text.ElideRight
                Accessible.ignored: true
            }

            Banner {
                visible: root.untrusted
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("This came from content, not from you")
                text: qsTr("A page, file or message asked for this. Check it before you allow.")
            }

            // exact thing being touched
            Rectangle {
                id: previewBox
                visible: root.preview !== ""
                Layout.fillWidth: true
                implicitHeight: Math.min(pvText.implicitHeight + 2 * Theme.sp.md, pvMax)
                readonly property int pvMax: Math.round(Type.line("mono") * 7) + 2 * Theme.sp.md
                radius: Theme.r.sm
                color: Theme.surfaceInput
                border.width: 1
                border.color: Theme.hc ? Theme.text : Theme.stroke
                clip: true
                Accessible.role: Accessible.StaticText
                Accessible.name: qsTr("Exactly what will happen: %1").arg(root.preview)
                T.ScrollView {
                    id: pvScroll
                    anchors.fill: parent
                    anchors.margins: Theme.sp.md
                    contentWidth: availableWidth
                    T.ScrollBar.vertical: Scroller {}
                    Text {
                        id: pvText
                        width: pvScroll.availableWidth
                        text: root.preview
                        color: Theme.text
                        font: Type.font("mono")
                        wrapMode: Text.WrapAnywhere
                        textFormat: Text.PlainText
                        renderType: Text.NativeRendering
                        Accessible.ignored: true
                    }
                }
            }

            // why + rule
            RowLayout {
                visible: root.why !== "" || root.rule !== ""
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                Icon { name: "shield"; size: 16; color: Theme.textDim; Layout.alignment: Qt.AlignTop; Layout.topMargin: 1 }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Label { visible: root.why !== ""; text: root.why; dim: true; Layout.fillWidth: true; Accessible.ignored: true }
                    Label {
                        visible: root.rule !== ""
                        text: qsTr("Rule: %1").arg(root.rule)
                        role: "mono"; faint: true
                        Layout.fillWidth: true
                        Accessible.ignored: true
                    }
                }
            }

            // scope
            ColumnLayout {
                visible: root.scopeModel.length > 1
                Layout.fillWidth: true
                Layout.topMargin: Theme.sp.xs
                spacing: Theme.sp.sm
                Label { text: qsTr("If you allow, apply to"); role: "caption"; faint: true }
                ChipGroup {
                    id: scopeGroup
                    Layout.fillWidth: true
                    label: qsTr("Allow scope")
                    options: root.scopeModel
                    current: root.scope
                    onChanged: root.scope = current
                    KeyNavigation.tab: denyBtn
                    KeyNavigation.backtab: allowBtn
                }
            }

            // actions
            RowLayout {
                Layout.fillWidth: true
                Layout.topMargin: Theme.sp.sm
                spacing: Theme.sp.sm
                Button {
                    id: denyBtn
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    large: true
                    variant: "secondary"
                    text: qsTr("Deny")
                    KeyNavigation.tab: allowBtn
                    KeyNavigation.backtab: scopeGroup.visible ? scopeGroup : allowBtn
                    onClicked: root._deny()
                }
                Button {
                    id: allowBtn
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    large: true
                    variant: root.risk === "high" ? "dangerSolid" : "primary"
                    text: root.allowText
                    property real hold: 0
                    Accessible.description: root.holds ? qsTr("Hold Enter or Space for one second to allow") : ""
                    KeyNavigation.tab: scopeGroup.visible ? scopeGroup : denyBtn
                    KeyNavigation.backtab: denyBtn
                    onClicked: if (!root.holds) root._allow()
                    onPressedChanged: if (root.holds) { pressed ? _begin() : _end() }
                    function _begin() { if (root._guardOpen()) holdAnim.restart() }
                    function _end() { holdAnim.stop(); hold = 0 }
                    onActiveFocusChanged: if (!activeFocus) _end()
                    Keys.onReturnPressed: function (e) { _key(e) }
                    Keys.onEnterPressed: function (e) { _key(e) }
                    function _key(e) {
                        e.accepted = true
                        if (!root.holds) clicked()
                        else if (!e.isAutoRepeat) _begin()
                    }
                    NumberAnimation {
                        id: holdAnim
                        target: allowBtn; property: "hold"; from: 0; to: 1; duration: root.holdMs
                        onFinished: { allowBtn.hold = 0; root._allow() }
                    }
                    // ring fill: progress sweeps across the button while held
                    Rectangle {
                        z: -0.5
                        visible: allowBtn.hold > 0
                        anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom
                        width: parent.width * allowBtn.hold
                        radius: Theme.r.sm
                        color: Qt.alpha(Theme.textOnDanger, 0.32)
                    }
                }
            }

            // key hints
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.lg
                Item { Layout.fillWidth: true }
                RowLayout {
                    visible: root.shortcuts
                    spacing: Theme.sp.xs
                    KeyCap { keys: ["Y"]; dim: true; Layout.alignment: Qt.AlignVCenter }
                    Label { text: qsTr("allow"); role: "caption"; faint: true; wrapMode: Text.NoWrap; lineHeight: 1; Layout.alignment: Qt.AlignVCenter }
                }
                RowLayout {
                    visible: root.shortcuts
                    spacing: Theme.sp.xs
                    KeyCap { keys: ["N"]; dim: true; Layout.alignment: Qt.AlignVCenter }
                    Label { text: qsTr("deny"); role: "caption"; faint: true; wrapMode: Text.NoWrap; lineHeight: 1; Layout.alignment: Qt.AlignVCenter }
                }
                RowLayout {
                    visible: root.holds
                    spacing: Theme.sp.xs
                    Label { text: qsTr("Hold"); role: "caption"; faint: true; wrapMode: Text.NoWrap; lineHeight: 1; Layout.alignment: Qt.AlignVCenter }
                    KeyCap { keys: ["Enter"]; dim: true; Layout.alignment: Qt.AlignVCenter }
                    Label { text: qsTr("to allow"); role: "caption"; faint: true; wrapMode: Text.NoWrap; lineHeight: 1; Layout.alignment: Qt.AlignVCenter }
                }
                RowLayout {
                    spacing: Theme.sp.xs
                    KeyCap { keys: ["Esc"]; dim: true; Layout.alignment: Qt.AlignVCenter }
                    Label { text: qsTr("deny"); role: "caption"; faint: true; wrapMode: Text.NoWrap; lineHeight: 1; Layout.alignment: Qt.AlignVCenter }
                }
                Item { Layout.fillWidth: true }
            }
        }
    }
}
