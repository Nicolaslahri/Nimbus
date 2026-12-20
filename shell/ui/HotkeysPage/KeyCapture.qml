import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Key-capture field. Enter / Space / click starts capture; then press the combination.
// Esc cancels, Backspace clears, focus loss cancels. A combo needs a modifier or an F-key.
// chord: "Ctrl+Alt+Space" (modifier order Ctrl, Super, Alt, Shift). Emits committed(chord); "" = cleared.
FocusScope {
    id: root
    property string label: ""             // action name, used for the accessible name
    property string chord: ""
    property bool down: false             // the bound key is physically held (live indicator)
    property bool conflict: false
    property bool blocked: false          // the conflict is a hard refusal, not a warning
    property bool allowSuper: true        // false on Windows by default: Win combos are refused with a hint
    property bool capturing: false
    property string hint: ""              // inline reason a press was refused
    property var preview: []              // modifiers held while capturing
    signal committed(string chord)
    signal cleared()
    signal announce(string text, bool urgent)
    signal recordingChanged(bool on)      // the box starts / stops recording: the host frees Nimbus's own global hotkeys meanwhile

    readonly property var keys: chord === "" ? [] : chord.split("+")
    implicitWidth: 220
    implicitHeight: Math.max(Theme.hit, 36)
    activeFocusOnTab: true
    opacity: enabled ? 1 : 0.38

    Accessible.role: Accessible.Button
    Accessible.name: qsTr("%1 shortcut").arg(label)
    Accessible.description: capturing ? qsTr("Press the new key combination. Escape cancels, Backspace clears.")
        : (chord === "" ? qsTr("Not set. Press Enter to record a shortcut.") : spoken() + qsTr(". Press Enter to change."))
    Accessible.onPressAction: begin()

    function spoken() {
        var m = { "Ctrl": qsTr("Control"), "Super": qsTr("Super"), "Alt": qsTr("Alt"), "Shift": qsTr("Shift"),
                  "Up": qsTr("Up arrow"), "Down": qsTr("Down arrow"), "Left": qsTr("Left arrow"), "Right": qsTr("Right arrow") }
        return keys.map(function (k) { return m[k] !== undefined ? m[k] : k }).join(qsTr(" plus "))
    }
    function begin() {
        if (!enabled) return
        capturing = true; hint = ""; preview = []
        forceActiveFocus()
        announce(qsTr("Recording %1. Press the new key combination. Escape cancels, Backspace clears.").arg(label), true)
    }
    function cancel(msg) {
        if (!capturing) return
        capturing = false; hint = ""; preview = []
        if (msg !== false) announce(qsTr("Cancelled. %1 unchanged.").arg(label), false)
    }
    function _mods(m) {
        var r = []
        if (m & Qt.ControlModifier) r.push("Ctrl")
        if (m & Qt.MetaModifier) r.push("Super")
        if (m & Qt.AltModifier) r.push("Alt")
        if (m & Qt.ShiftModifier) r.push("Shift")
        return r
    }
    // Windows layouts with AltGr (English India, Polish, ...) turn Ctrl+Alt+<letter> into an accented character (Ctrl+Alt+S
    // is "ś", Qt.Key_Sacute), so the chord has no plain key name. The physical key is what RegisterHotKey binds: read it
    // from the scan code (set 1, US positions) when the key itself has no name.
    function _scanName(sc) {
        if (Qt.platform.os !== "windows") return ""
        var rows = [[0x02, "1234567890"], [0x10, "QWERTYUIOP"], [0x1E, "ASDFGHJKL"], [0x2C, "ZXCVBNM"]]
        for (var i = 0; i < rows.length; i++) {
            var o = sc - rows[i][0]
            if (o >= 0 && o < rows[i][1].length) return rows[i][1].charAt(o)
        }
        return ""
    }
    function _keyName(e) {
        var k = e.key
        var t = {}
        t[Qt.Key_Space] = "Space"; t[Qt.Key_Return] = "Enter"; t[Qt.Key_Enter] = "Enter"; t[Qt.Key_Tab] = "Tab"
        t[Qt.Key_Backspace] = "Backspace"; t[Qt.Key_Delete] = "Delete"; t[Qt.Key_Insert] = "Insert"
        t[Qt.Key_Home] = "Home"; t[Qt.Key_End] = "End"; t[Qt.Key_PageUp] = "PageUp"; t[Qt.Key_PageDown] = "PageDown"
        t[Qt.Key_Left] = "Left"; t[Qt.Key_Right] = "Right"; t[Qt.Key_Up] = "Up"; t[Qt.Key_Down] = "Down"
        t[Qt.Key_Print] = "Print"; t[Qt.Key_Minus] = "Minus"; t[Qt.Key_Equal] = "Equal"; t[Qt.Key_Comma] = "Comma"
        t[Qt.Key_Period] = "Period"; t[Qt.Key_Slash] = "Slash"; t[Qt.Key_Semicolon] = "Semicolon"
        t[Qt.Key_Apostrophe] = "Apostrophe"; t[Qt.Key_Backslash] = "Backslash"; t[Qt.Key_BracketLeft] = "BracketLeft"
        t[Qt.Key_BracketRight] = "BracketRight"; t[Qt.Key_QuoteLeft] = "Grave"
        if (t[k] !== undefined) return t[k]
        if (k >= Qt.Key_F1 && k <= Qt.Key_F24) return "F" + (k - Qt.Key_F1 + 1)
        if ((k >= 0x41 && k <= 0x5A) || (k >= 0x30 && k <= 0x39)) return String.fromCharCode(k)
        return ""
    }
    function _isModifier(k) {
        return k === Qt.Key_Control || k === Qt.Key_Shift || k === Qt.Key_Alt || k === Qt.Key_Meta
            || k === Qt.Key_AltGr || k === Qt.Key_Super_L || k === Qt.Key_Super_R
    }

    Keys.onPressed: function (e) {
        if (!capturing) {
            if (e.key === Qt.Key_Return || e.key === Qt.Key_Enter || e.key === Qt.Key_Space) { begin(); e.accepted = true }
            else if ((e.key === Qt.Key_Backspace || e.key === Qt.Key_Delete) && chord !== "") { clearIt(); e.accepted = true }
            return
        }
        if (e.key === Qt.Key_Escape) { cancel(); e.accepted = true; return }
        if (e.key === Qt.Key_Backspace && e.modifiers === Qt.NoModifier) { clearIt(); e.accepted = true; return }
        if (e.key === Qt.Key_Tab && e.modifiers === Qt.NoModifier) { cancel(); return }   // let focus move on
        e.accepted = true
        var mods = _mods(e.modifiers)
        if (_isModifier(e.key)) { preview = mods; hint = ""; return }
        var name = _keyName(e) || _scanName(e.nativeScanCode)
        if (name === "") { hint = qsTr("That key cannot be used"); return }
        var isF = /^F\d+$/.test(name)
        if (mods.length === 0 && !isF) { hint = qsTr("Add Ctrl, Alt, Shift or Super"); return }
        if (mods.length === 1 && mods[0] === "Shift" && !isF) { hint = qsTr("Shift alone types capitals: add Ctrl, Alt or Super"); return }
        if (!allowSuper && mods.indexOf("Super") >= 0) { hint = qsTr("Windows keeps most Win combos. Use Ctrl, Alt or Shift"); return }
        var c = mods.concat([name]).join("+")
        capturing = false; hint = ""; preview = []
        announce(qsTr("%1 set to %2").arg(label).arg(c.split("+").join(qsTr(" plus "))), false)
        committed(c)
    }
    Keys.onReleased: function (e) { if (capturing && _isModifier(e.key)) preview = _mods(e.modifiers) }
    function clearIt() {
        capturing = false; hint = ""; preview = []
        announce(qsTr("%1 shortcut cleared").arg(label), false)
        cleared()
    }
    onActiveFocusChanged: if (!activeFocus && capturing) cancel(false)
    onCapturingChanged: recordingChanged(capturing)
    Component.onDestruction: if (capturing) recordingChanged(false)

    Rectangle {
        id: box
        anchors.fill: parent
        radius: Theme.r.sm
        color: root.capturing ? Theme.tint(Theme.accent, 0.10) : Theme.surfaceInput
        border.width: root.capturing || root.activeFocus ? Theme.focusW : 1
        border.color: root.capturing ? Theme.accent : root.conflict ? (root.blocked ? Theme.danger : Theme.warning) : root.activeFocus ? Theme.accent : Theme.strokeStrong
        Behavior on color { ColorAnimation { duration: Motion.fast } }

        Row {
            anchors.verticalCenter: parent.verticalCenter
            x: Theme.sp.md
            spacing: Theme.sp.sm
            // live key-down dot: shape change (filled) plus colour
            Rectangle {
                visible: root.down && !root.capturing
                width: 8; height: 8; radius: 4; color: Theme.accent
                anchors.verticalCenter: parent.verticalCenter
                Accessible.ignored: true
            }
            KeyCap { visible: !root.capturing && root.keys.length > 0; keys: root.keys; anchors.verticalCenter: parent.verticalCenter
                Accessible.ignored: true }
            Label { visible: !root.capturing && root.keys.length === 0; text: qsTr("Not set"); dim: true; wrapMode: Text.NoWrap
                anchors.verticalCenter: parent.verticalCenter; Accessible.ignored: true }
            KeyCap { visible: root.capturing && root.preview.length > 0; keys: root.preview; anchors.verticalCenter: parent.verticalCenter
                Accessible.ignored: true }
            Label { visible: root.capturing; text: root.hint !== "" ? root.hint : qsTr("Press keys")
                color: root.hint !== "" ? Theme.warning : Theme.accentText; wrapMode: Text.NoWrap
                anchors.verticalCenter: parent.verticalCenter; Accessible.ignored: true }
        }
        Icon { visible: !root.capturing && root.activeFocus === false && hover.hovered; name: "edit"; size: 16; color: Theme.textFaint
            anchors { right: parent.right; rightMargin: Theme.sp.md; verticalCenter: parent.verticalCenter } }
    }
    FocusRing { target: root; radius: Theme.r.sm }
    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
    TapHandler { onTapped: { root.forceActiveFocus(); if (!root.capturing) root.begin() } }
}
