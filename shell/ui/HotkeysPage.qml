import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "HotkeysPage"

// Settings > Hotkeys. Daemon events: "hotkeys" (actions, supported, backend, error, canForce, note) and "ptt" (mode, state).
// Out: setHotkey(id, combo, force) = command hotkeys_set, resetHotkey(id), setPtt(mode) = command ptt.
// An action is {id, label, hint?, chord|combo, default, conflict, level?: "warn"|"block", command?}.
Item {
    id: root

    // ---- in ----
    property var actions: []
    property bool supported: true
    property string error: ""
    property bool canForce: false
    property bool canSwap: false                // the combination belongs to another Nimbus action: offer to swap the two
    property string swapWithLabel: ""
    property string swapChord: ""
    property string note: ""
    property string backend: "hyprland"        // hyprland | windows | manual
    property var ptt: ({ mode: "toggle", state: "up" })    // state: up | down; also enabled, key, hypr[] (config lines), error
    property bool loading: false
    property string appId: "nimbus"

    // ---- out ----
    signal setHotkey(string id, string combo, bool force)
    signal swapHotkey(string id, string combo)  // command hotkeys_set with swap: the other action takes this one's old key
    signal resetHotkey(string id)
    signal setPtt(string mode)
    signal setPttEnabled(bool on)
    signal setPttKey(string chord)
    signal copyText(string text)                // the Copy button next to the Hold to talk lines (the host puts it on the clipboard)
    signal dismissError()
    signal copied(string text)
    signal hotkeysRecord(bool on)               // command hotkeys_record: a key box is recording, so Nimbus's global hotkeys step aside

    property bool allowWinKeys: false
    property var _last: ({ id: "", combo: "" })
    readonly property bool win: backend === "windows"
    readonly property bool pttDown: !!ptt && ptt.state === "down"
    readonly property bool pttOn: !!ptt && ptt.enabled !== false
    readonly property string pttKey: ptt && ptt.key ? ptt.key : ""
    readonly property var pttLines: ptt && ptt.hypr ? ptt.hypr : []
    readonly property var clashes: actions.filter(function (a) { return (a.conflict || "") !== "" })
    implicitWidth: 680
    implicitHeight: flick.contentHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Hotkeys settings")

    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }

    // Every key box that records reports here; the global hotkeys are given back while any of them does (RegisterHotKey eats
    // the chord otherwise: recording Ctrl+Alt+S, the live Stop key, never showed it and the box sat on "Press keys").
    property int recCount: 0
    function boxRecording(on) {
        var was = recCount > 0
        recCount = Math.max(0, recCount + (on ? 1 : -1))
        if ((recCount > 0) !== was) hotkeysRecord(recCount > 0)
    }
    onVisibleChanged: if (!visible && recCount > 0) { recCount = 0; hotkeysRecord(false) }
    Component.onDestruction: if (recCount > 0) hotkeysRecord(false)
    Timer {   // a recording left open must not leave the keys off
        interval: 30000; running: root.recCount > 0; repeat: false
        onTriggered: { root.recCount = 0; root.hotkeysRecord(false) }
    }

    function _set(id, combo, force) { _last = { id: id, combo: combo }; setHotkey(id, combo, force === true) }
    function _label(id) {
        for (var i = 0; i < actions.length; ++i) if (actions[i].id === id) return actions[i].label || id
        return id
    }

    Announcer { id: live }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xl

            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.md
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 2
                    Label { Layout.fillWidth: true; text: qsTr("Hotkeys"); role: "title"; Accessible.role: Accessible.Heading }
                    Label { Layout.fillWidth: true; dim: true; role: "caption"
                        text: qsTr("Work anywhere, even when Nimbus is not in front. Select a key box, then press the new combination.") }
                }
                Badge { visible: !root.loading && root.supported; tone: "neutral"; icon: "keyboard"
                    Layout.alignment: Qt.AlignTop; Layout.topMargin: Theme.sp.xs
                    text: root.backend === "hyprland" ? qsTr("Hyprland") : root.win ? qsTr("Windows") : qsTr("Manual") }
                Spinner { visible: root.loading; Accessible.name: qsTr("Loading hotkeys") }
            }

            Banner {
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: root.canForce || root.canSwap ? "warning" : "danger"
                title: root.canSwap ? qsTr("Already used by another Nimbus key")
                       : root.canForce ? qsTr("Another program already uses this combination") : qsTr("Hotkeys were not changed")
                text: root.canSwap ? root.error + " " + (root.swapChord !== ""
                          ? qsTr("Swap them: %1 will use %2.").arg(root.swapWithLabel).arg(root.swapChord)
                          : qsTr("Swap them: %1 will have no key.").arg(root.swapWithLabel))
                                   : root.error
                actionText: root.canSwap ? qsTr("Swap") : root.canForce ? qsTr("Use anyway") : ""
                dismissible: true
                onAction: root.canSwap ? root.swapHotkey(root._last.id, root._last.combo) : root._set(root._last.id, root._last.combo, true)
                onDismissed: root.dismissError()
            }
            Banner {
                visible: root.error === "" && root.clashes.length > 0
                Layout.fillWidth: true
                severity: "warning"
                title: root.clashes.length === 1 ? qsTr("%1 clashes with another key").arg(root.clashes[0].label || root.clashes[0].id)
                                                 : qsTr("%1 combinations clash with other keys").arg(root.clashes.length)
                text: root.clashes.length === 1 ? root.clashes[0].conflict : qsTr("Change them below, or they may not fire.")
            }
            Banner {
                visible: root.note !== "" && root.supported
                Layout.fillWidth: true
                severity: "info"
                text: root.note
            }
            Banner {
                visible: root.win
                Layout.fillWidth: true
                severity: "info"
                text: root.allowWinKeys ? qsTr("Win combinations are allowed. Windows reserves many of them for itself.")
                                        : qsTr("Win-key combinations are avoided because Windows reserves most of them.")
                actionText: root.allowWinKeys ? qsTr("Avoid Win keys") : qsTr("Allow Win keys")
                onAction: root.allowWinKeys = !root.allowWinKeys
            }

            // ---- shortcuts ----
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.supported || root.actions.length === 0
                spacing: Theme.sp.sm
                SectionHeader { Layout.fillWidth: true; title: qsTr("Shortcuts"); description: qsTr("Backspace clears a combination. Esc stops recording.") }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: list.implicitHeight
                    radius: Theme.r.md
                    color: Theme.surface
                    border.width: 1
                    border.color: Theme.hc ? Theme.text : Theme.stroke
                    clip: true
                    Accessible.role: Accessible.List
                    Accessible.name: qsTr("Shortcuts")
                    ColumnLayout {
                        id: list
                        width: parent.width
                        spacing: 0
                        enabled: !root.loading
                        opacity: root.loading ? 0.5 : 1
                        Repeater {
                            model: root.loading && root.actions.length === 0 ? 4 : root.actions
                            HotkeyRow {
                                required property var modelData
                                required property int index
                                Layout.fillWidth: true
                                action: typeof modelData === "object" ? modelData : ({ id: "", label: "", hint: "" })
                                divider: index < (root.actions.length > 0 ? root.actions.length : 4) - 1
                                allowSuper: !root.win || root.allowWinKeys
                                down: false
                                onSetChord: function (id, combo) { root._set(id, combo, false) }
                                onResetRequested: function (id) { root.resetHotkey(id) }
                                onAnnounce: function (t, u) { live.announce(t, u) }
                                onRecordingChanged: function (on) { root.boxRecording(on) }
                            }
                        }
                        EmptyState {
                            visible: !root.loading && root.actions.length === 0
                            Layout.fillWidth: true; Layout.margins: Theme.sp.xxxl
                            icon: "keyboard"
                            title: qsTr("No hotkeys to show")
                            help: root.supported ? qsTr("Nimbus has not sent its shortcut list yet.") : qsTr("This desktop cannot bind global keys.")
                        }
                    }
                }
            }

            // ---- push to talk ----
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.supported
                spacing: Theme.sp.sm
                SectionHeader { Layout.fillWidth: true; title: qsTr("Hold to talk"); description: qsTr("A second, separate key: press and hold it while you speak. The Tap to talk shortcut above works by tapping.") }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: pttCol.implicitHeight + Theme.sp.lg * 2
                    radius: Theme.r.md
                    color: Theme.surface
                    border.width: 1
                    border.color: Theme.hc ? Theme.text : Theme.stroke
                    ColumnLayout {
                        id: pttCol
                        anchors { fill: parent; margins: Theme.sp.lg }
                        spacing: Theme.sp.md
                        enabled: !root.loading
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Theme.sp.lg
                            Label { Layout.fillWidth: true; text: qsTr("Hold to talk key"); role: "bodyStrong" }
                            KeyCapture {
                                visible: root.pttOn && root.pttKey !== ""
                                Layout.preferredWidth: 232
                                label: qsTr("Hold to talk")
                                chord: root.pttKey
                                allowSuper: !root.win || root.allowWinKeys
                                down: root.pttDown
                                onCommitted: function (c) { if (c !== "") root.setPttKey(c) }
                                onAnnounce: function (t, u) { live.announce(t, u) }
                                onRecordingChanged: function (on) { root.boxRecording(on) }
                            }
                            Toggle {
                                checked: root.pttOn
                                label: qsTr("Hold to talk key")
                                onToggled: root.setPttEnabled(checked)
                            }
                        }
                        Label {
                            visible: root.pttOn && !!root.ptt.error
                            Layout.fillWidth: true; role: "caption"; wrapMode: Text.Wrap; color: Theme.danger
                            text: root.ptt && root.ptt.error ? root.ptt.error : ""
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: Theme.sp.lg
                            enabled: root.pttOn
                            opacity: root.pttOn ? 1 : 0.5
                            ChipGroup {
                                id: modeChips
                                label: qsTr("Hold to talk mode")
                                options: [ { id: "hold", label: qsTr("Hold to talk") }, { id: "toggle", label: qsTr("Tap to start and stop") } ]
                                current: root.ptt && root.ptt.mode ? root.ptt.mode : "toggle"
                                Layout.fillWidth: true
                                onChanged: { root.setPtt(current); live.announce(qsTr("Hold to talk: %1").arg(current === "hold" ? qsTr("hold to talk") : qsTr("tap to start and stop")), false) }
                            }
                            // live key-down indicator, same state as the bar orb
                            RowLayout {
                                spacing: Theme.sp.sm
                                Orb { size: 28; status: root.pttDown ? "listening" : "idle"; level: root.pttDown ? 0.5 : 0; Accessible.ignored: true }
                                Label { text: root.pttDown ? qsTr("Key down") : qsTr("Key up"); role: "caption"; dim: !root.pttDown
                                    wrapMode: Text.NoWrap; Layout.minimumWidth: 56 }
                            }
                        }
                        RowLayout {
                            objectName: "pttCopyRow"
                            visible: root.pttOn && root.backend === "hyprland" && root.pttLines.length > 0
                            Layout.fillWidth: true
                            spacing: Theme.sp.lg
                            Label { Layout.fillWidth: true; dim: true; role: "caption"; wrapMode: Text.Wrap
                                text: qsTr("Add these lines to hyprland.conf to keep the key after a restart.") }
                            Button {
                                objectName: "pttCopy"
                                text: qsTr("Copy"); iconName: "content_copy"; variant: "secondary"
                                onClicked: { root.copyText(root.pttLines.join("\n")); live.announce(qsTr("Copied"), false) }
                            }
                        }
                        Label {
                            Layout.fillWidth: true; dim: true; role: "caption"
                            text: modeChips.current === "hold" ? qsTr("Hold the key while you speak. Nimbus sends your words when you let go.")
                                                                : qsTr("Tap once to start listening and tap again to send.")
                        }
                    }
                }
            }

            // ---- Hyprland lines / manual commands ----
            ColumnLayout {
                Layout.fillWidth: true
                visible: root.backend === "hyprland" && root.supported && root.actions.length > 0
                spacing: Theme.sp.sm
                SectionHeader { Layout.fillWidth: true; title: qsTr("Hyprland config")
                    description: qsTr("Nimbus writes these for you. Copy them if you keep your own config.") }
                HyprBinds { Layout.fillWidth: true; actions: root.actions; appId: root.appId; onCopied: function (t) { root.copied(t); live.announce(qsTr("Copied"), false) } }
            }
            ColumnLayout {
                Layout.fillWidth: true
                visible: !root.supported && root.actions.length > 0
                spacing: Theme.sp.sm
                SectionHeader { Layout.fillWidth: true; title: qsTr("Bind these by hand")
                    description: qsTr("This desktop cannot bind global keys for Nimbus. Point your own shortcut at these commands.") }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: cmds.implicitHeight + Theme.sp.lg * 2
                    radius: Theme.r.md; color: Theme.surfaceInput
                    border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
                    ColumnLayout {
                        id: cmds
                        anchors { fill: parent; margins: Theme.sp.lg }
                        spacing: Theme.sp.sm
                        Repeater {
                            model: root.actions
                            ColumnLayout {
                                required property var modelData
                                Layout.fillWidth: true; spacing: 2
                                visible: (modelData.command || "") !== ""
                                Label { text: modelData.label || modelData.id; role: "caption"; dim: true }
                                Text { Layout.fillWidth: true; text: modelData.command || ""; font: Type.font("mono"); color: Theme.text
                                    wrapMode: Text.WrapAnywhere; renderType: Text.NativeRendering }
                            }
                        }
                    }
                }
            }
        }
    }
}
