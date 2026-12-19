import QtQuick
import QtQuick.Layouts

// StepHotkey (part 5): "Choose your shortcut". Shows the real current keys, lets the person press new ones, checks them on
// key release and never hides a conflict. The step is shown only when the default key fails to register (the daemon's
// CHECKS['hotkeys'] decides) or when the person taps Change.
//
// Step contract (plan section 9): FocusScope with ob, setup, live, osName, busy, send(), advance(), skip(), back(),
// onShown(), onHidden().
// Daemon in:  live.hypr_binds {kind: windows|hyprland|manual, actions[{id,label,chord,default}], diff, path, short_path, lines[],
//                              changed, applied?{ok,changed,backup?,code?,detail?}}
//             live.hotkey_result {combo, ok, conflict_with?, alternative?, unknown?, note?, code?, detail?}
// Daemon out: hypr_bind_preview {combo?, action}   read only
//             hotkey_probe {combo, action}         on every key release
//             hypr_bind_apply {confirm: true, combo?, action}   only after "Add"
//             hotkeys_set {action, chord}          Continue, on Windows and desktops where Nimbus writes nothing itself
// Look tokens only.
FocusScope {
    id: root

    // ---- step contract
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
        combo = ""; hasNew = false; decision = ""; checking = false; probedDefault = false; applying = false
        send("hypr_bind_preview", { action: root.target })
        frame.focusHeading()
    }
    function onHidden() { applying = false }

    readonly property string target: "talk"            // the action the capture box changes
    readonly property var prev: live.hypr_binds || ({})
    readonly property string kind: prev.kind || (osName === "windows" ? "windows" : "")
    readonly property var actions: prev.actions || []
    readonly property var applied: prev.applied || null
    readonly property string defaultChord: {
        for (var i = 0; i < actions.length; ++i) if (actions[i].id === target) return actions[i].chord || actions[i].default || ""
        return ""
    }

    property string combo: ""                          // the combo being judged: a new one, else the current one
    property bool hasNew: false
    property bool checking: false
    property bool probedDefault: false
    property bool applying: false
    property string decision: ""                       // "" | added | declined | error
    readonly property string judged: combo !== "" ? combo : defaultChord
    readonly property var res: live.hotkey_result && live.hotkey_result.combo === judged ? live.hotkey_result : null
    readonly property string verdict: res ? (res.ok ? "ok" : (res.code === "hotkey_register_failed" ? "danger" : "caution"))
                                          : (checking ? "checking" : "")

    function probe(chord) {
        combo = chord
        hasNew = chord !== defaultChord
        checking = true
        decision = ""
        send("hotkey_probe", { combo: chord, action: target })
    }
    function useNew(chord) {
        probe(chord)
        if (kind === "hyprland" || kind === "manual") send("hypr_bind_preview", { combo: chord, action: target })
    }
    function revert() {
        combo = ""; hasNew = false; checking = false; decision = ""
        send("hypr_bind_preview", { action: target })
        if (defaultChord !== "") { checking = true; send("hotkey_probe", { combo: defaultChord, action: target }) }
    }

    // First time the preview lands, judge the current key so a clash shows up without any action from the person.
    // Runs after the bindings that depend on `prev` have settled.
    function settle() {
        if (!probedDefault && defaultChord !== "") { probedDefault = true; checking = true; send("hotkey_probe", { combo: defaultChord, action: target }) }
        if (applying && applied) {
            applying = false
            decision = applied.ok ? "added" : "error"
        }
    }
    onPrevChanged: Qt.callLater(settle)
    onResChanged: if (res) checking = false

    // A new key must be judged free (and, on Hyprland, added or declined) before Continue appears.
    readonly property bool clash: verdict === "caution" || verdict === "danger"
    readonly property bool showDiff: kind === "hyprland" ? (prev.changed === true || decision !== "") : kind === "manual"
    readonly property bool diffUsable: prev.diff !== undefined && (prev.diff !== "" || decision === "added")
    // Never offer to write a key that is taken. On Hyprland the lines the person was shown are answered (Add or Not now) before Continue.
    readonly property bool diffShown: showDiff && !clash && (kind === "manual" || diffUsable)
    readonly property bool resolved: (!hasNew || verdict === "ok") && !(kind === "hyprland" && diffShown && decision === "")

    function finish() {
        if (hasNew && verdict === "ok" && kind !== "hyprland") send("hotkeys_set", { action: target, chord: combo })
        advance()
    }

    implicitWidth: Look.cardWidth
    implicitHeight: frame.implicitHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Choose your shortcut")

    StepFrame {
        id: frame
        anchors { left: parent.left; right: parent.right; top: parent.top }
        ob: root.ob
        stepId: "hotkey"
        title: qsTr("Choose your shortcut")
        lead: qsTr("Hold the talk shortcut in any app, say what you want, then let go.")
        maxCardHeight: root.maxCardHeight
        primaryText: qsTr("Continue")
        primaryEnabled: root.resolved && root.verdict !== "checking"
        skipText: qsTr("Keep the default")
        onPrimary: root.finish()
        onSkip: root.skip()
        onBack: root.back()

        // the keys Nimbus listens for right now (always the saved ones: a new key shows in the box below until it is accepted)
        Rectangle {
            Layout.fillWidth: true
            visible: root.actions.length > 0
            implicitHeight: rows.implicitHeight
            radius: Look.rTile
            color: Look.tile
            border.width: 1
            border.color: Look.tileLine
            Column {
                id: rows
                width: parent.width
                Repeater {
                    model: root.actions
                    Item {
                        required property var modelData
                        required property int index
                        width: rows.width
                        height: 44
                        Accessible.role: Accessible.StaticText
                        Accessible.name: modelData.label + ": " + (modelData.chord || "")
                        Rectangle {
                            visible: parent.index > 0
                            anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: 14; rightMargin: 14 }
                            height: 1; color: Look.tileLine
                        }
                        RowLayout {
                            anchors { fill: parent; leftMargin: 14; rightMargin: 14 }
                            spacing: 12
                            Txt { Layout.fillWidth: true; role: "body"; text: modelData.label; Accessible.ignored: true }
                            HotkeyCapture.Caps {
                                keys: (modelData.chord || "").split("+").filter(function (k) { return k !== "" })
                                win: root.osName === "windows"
                                Layout.alignment: Qt.AlignVCenter
                            }
                        }
                    }
                }
            }
        }

        // change it
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 6
            Txt { Layout.fillWidth: true; role: "detail"; text: qsTr("Change the talk shortcut") }
            HotkeyCapture {
                id: capture
                objectName: "capture"
                Layout.fillWidth: true
                osName: root.osName
                label: qsTr("Talk shortcut")
                chord: root.hasNew ? root.combo : ""
                state: root.hasNew ? (root.verdict === "checking" ? "" : root.verdict) : ""
                onCommitted: function (c) { root.useNew(c) }
                onCleared: root.revert()
            }
        }

        // the verdict, never silent
        Txt {
            Layout.fillWidth: true
            visible: root.verdict === "checking"
            role: "detail"
            text: qsTr("Checking %1…").arg(root.judged)
        }
        RowLayout {
            Layout.fillWidth: true
            visible: root.verdict === "ok"
            spacing: 8
            Glyph { name: "check_circle"; size: 20; color: Look.cyan; Layout.alignment: Qt.AlignTop }
            Txt {
                Layout.fillWidth: true
                role: "body"
                text: root.res && root.res.unknown ? qsTr("%1 may work. Nimbus cannot check this desktop's shortcuts.").arg(root.judged)
                                                    : qsTr("%1 is free.").arg(root.judged)
            }
        }
        Txt {
            Layout.fillWidth: true
            visible: root.verdict === "ok" && root.res && root.res.note !== undefined && root.res.note !== "" && !root.res.unknown
            role: "detail"
            text: root.res && root.res.note ? root.res.note : ""
        }
        ConflictNote {
            Layout.fillWidth: true
            visible: root.verdict === "caution" || root.verdict === "danger"
            osName: root.osName
            combo: root.res ? root.res.combo : ""
            conflictWith: root.res && root.res.conflict_with ? root.res.conflict_with : ""
            detail: root.res && root.res.detail ? root.res.detail : ""
            alternative: root.res && root.res.alternative ? root.res.alternative : ""
            code: root.res && root.res.code ? root.res.code : "hotkey_conflict"
            onPick: function (c) { root.useNew(c) }
        }

        // what would change, shown before anything is written
        BindDiff {
            Layout.fillWidth: true
            visible: root.diffShown
            mode: root.kind === "hyprland" ? "diff" : "copy"
            path: root.prev.path || ""
            shortPath: root.prev.short_path || root.prev.path || ""
            diff: root.prev.diff || ""
            lines: root.prev.lines || []
            backup: root.applied && root.applied.backup ? root.applied.backup : ""
            state: root.applying ? "working" : root.decision === "" ? "ask" : root.decision
            errorText: root.applied && root.applied.detail ? root.applied.detail : ""
            onAdd: {
                root.applying = true
                root.decision = ""
                root.send("hypr_bind_apply", { confirm: true, combo: root.hasNew ? root.combo : "", action: root.target })
            }
            onNotNow: root.decision = "declined"
        }
    }
}
