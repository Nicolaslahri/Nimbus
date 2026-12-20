import QtQuick
import QtQuick.Layouts

// HotkeyCapture: the focus box "Press the keys you want". Click it, or press Enter or Space on it, then press the
// combination. It records the modifiers plus one key and commits when the key comes up, so the daemon check starts on
// release. Esc cancels, Backspace clears, Tab moves on. A combo needs a modifier or an F-key.
//
// chord format: "Ctrl+Alt+Space", modifier order Ctrl, Super, Alt, Shift (the format hotkeys.py and the daemon use).
// Emits committed(chord) and cleared(). The accessible name speaks the keys as words ("Control plus Alt plus Space").
// Look tokens only. `HotkeyCapture.Caps` (an inline component) is the key-cap row the step reuses for the default keys.
FocusScope {
    id: root

    property string chord: ""                 // the combo shown (a captured one, or "" for none)
    property string label: qsTr("Talk shortcut")
    property string state: ""                 // "" | checking | ok | caution | danger  (tints the border, adds a glyph)
    property string osName: "linux"
    property bool capturing: false
    property string hint: ""                  // why the last press was refused
    property var preview: []                  // modifiers held right now
    property string pending: ""               // recorded, waiting for the key to come up
    property int pendingKey: 0
    signal committed(string chord)
    signal cleared()

    readonly property bool win: osName === "windows"
    readonly property var keys: chord === "" ? [] : chord.split("+")
    readonly property color tone: state === "caution" ? Look.amber : state === "danger" ? Look.danger : Look.cyan

    implicitWidth: 360
    implicitHeight: 44
    activeFocusOnTab: true
    Accessible.role: Accessible.Button
    Accessible.name: label
    Accessible.description: capturing ? qsTr("Press the new key combination. Escape cancels, Backspace clears.")
        : chord === "" ? qsTr("Not changed. Press Enter, then the keys you want.")
        : spoken(keys) + qsTr(". Press Enter to change.")
    Accessible.focusable: true
    Accessible.onPressAction: begin()

    // ---- inline: a row of key caps -----------------------------------------------------------------------
    component Caps: Row {
        id: caps
        property var keys: []
        property bool win: false
        property bool bright: true
        spacing: 4
        function shown(k) { return k === "Super" && win ? "Win" : k }
        function words(k) {
            var m = { "Ctrl": qsTr("Control"), "Super": win ? qsTr("Windows") : qsTr("Super"), "Up": qsTr("Up arrow"),
                      "Down": qsTr("Down arrow"), "Left": qsTr("Left arrow"), "Right": qsTr("Right arrow") }
            return m[k] !== undefined ? m[k] : k
        }
        Accessible.role: Accessible.StaticText
        Accessible.name: keys.map(words).join(qsTr(" plus "))
        Repeater {
            model: caps.keys
            Rectangle {
                required property var modelData
                implicitHeight: 26
                implicitWidth: Math.max(26, capText.implicitWidth + 16)
                radius: 8
                color: Look.tile
                border.width: 1
                border.color: Look.hairline
                Text {
                    id: capText
                    anchors.centerIn: parent
                    text: caps.shown(parent.modelData)
                    color: caps.bright ? Look.ink : Look.dim
                    font.family: Look.sans
                    font.pixelSize: Look.sizeDetail
                    font.weight: Font.Medium
                    renderType: Text.NativeRendering
                    Accessible.ignored: true
                }
            }
        }
    }

    // ---- words for assistive tech --------------------------------------------------------------------------
    function spokenKeys(ks, isWin) {
        var m = { "Ctrl": qsTr("Control"), "Alt": qsTr("Alt"), "Shift": qsTr("Shift"), "Super": isWin ? qsTr("Windows") : qsTr("Super"),
                  "Up": qsTr("Up arrow"), "Down": qsTr("Down arrow"), "Left": qsTr("Left arrow"), "Right": qsTr("Right arrow"),
                  "Space": qsTr("Space"), "Enter": qsTr("Enter"), "Escape": qsTr("Escape") }
        return ks.map(function (k) { return m[k] !== undefined ? m[k] : k }).join(qsTr(" plus "))
    }
    function spoken(ks) { return spokenKeys(ks, win) }

    // ---- capture --------------------------------------------------------------------------------------------
    function begin() {
        if (!enabled) return
        capturing = true; hint = ""; preview = []; pending = ""; pendingKey = 0
        forceActiveFocus()
    }
    function cancel() { capturing = false; hint = ""; preview = []; pending = ""; pendingKey = 0 }
    function clearIt() { cancel(); cleared() }
    function _mods(m) {
        var r = []
        if (m & Qt.ControlModifier) r.push("Ctrl")
        if (m & Qt.MetaModifier) r.push("Super")
        if (m & Qt.AltModifier) r.push("Alt")
        if (m & Qt.ShiftModifier) r.push("Shift")
        return r
    }
    function _isModifier(k) {
        return k === Qt.Key_Control || k === Qt.Key_Shift || k === Qt.Key_Alt || k === Qt.Key_Meta
            || k === Qt.Key_AltGr || k === Qt.Key_Super_L || k === Qt.Key_Super_R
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
    function _keyName(k) {
        var t = {}
        t[Qt.Key_Space] = "Space"; t[Qt.Key_Return] = "Enter"; t[Qt.Key_Enter] = "Enter"; t[Qt.Key_Tab] = "Tab"
        t[Qt.Key_Delete] = "Delete"; t[Qt.Key_Insert] = "Insert"; t[Qt.Key_Home] = "Home"; t[Qt.Key_End] = "End"
        t[Qt.Key_PageUp] = "PageUp"; t[Qt.Key_PageDown] = "PageDown"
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

    Keys.onPressed: function (e) {
        if (!capturing) {
            if (e.key === Qt.Key_Return || e.key === Qt.Key_Enter || e.key === Qt.Key_Space) { begin(); e.accepted = true }
            else if ((e.key === Qt.Key_Backspace || e.key === Qt.Key_Delete) && chord !== "") { clearIt(); e.accepted = true }
            else e.accepted = false
            return
        }
        if (e.key === Qt.Key_Escape) { cancel(); e.accepted = true; return }
        if (e.key === Qt.Key_Backspace && e.modifiers === Qt.NoModifier) { clearIt(); e.accepted = true; return }
        if (e.key === Qt.Key_Tab && e.modifiers === Qt.NoModifier) { cancel(); e.accepted = false; return }
        e.accepted = true
        if (e.isAutoRepeat) return
        var mods = _mods(e.modifiers)
        if (_isModifier(e.key)) { preview = mods; hint = ""; return }
        var name = _keyName(e.key) || _scanName(e.nativeScanCode)
        if (name === "") { hint = qsTr("That key cannot be used."); return }
        var isF = /^F\d+$/.test(name)
        if (mods.length === 0 && !isF) { hint = qsTr("Add Ctrl, Alt, Shift or Super."); return }
        if (mods.length === 1 && mods[0] === "Shift" && !isF) { hint = qsTr("Shift alone types capitals. Add Ctrl, Alt or Super."); return }
        hint = ""
        preview = mods
        pending = mods.concat([name]).join("+")
        pendingKey = e.key
    }
    Keys.onReleased: function (e) {
        if (!capturing || e.isAutoRepeat) return
        if (pending !== "" && e.key === pendingKey) {
            var c = pending
            cancel()
            committed(c)
            e.accepted = true
        } else if (_isModifier(e.key) && pending === "") {
            preview = _mods(e.modifiers)
        }
    }
    onActiveFocusChanged: if (!activeFocus && capturing) cancel()

    // ---- the box ---------------------------------------------------------------------------------------------
    Rectangle {
        id: box
        anchors.fill: parent
        radius: Look.rInput
        color: root.capturing ? Qt.tint(Look.input, Qt.alpha(Look.cyan, 0.08)) : Look.input
        border.width: root.capturing || root.activeFocus ? 2 : 1
        border.color: root.capturing ? Look.cyan : root.activeFocus ? Look.cyan
                    : root.state === "caution" ? Qt.alpha(Look.amber, 0.55) : root.state === "danger" ? Qt.alpha(Look.danger, 0.55)
                    : Look.hairline
        Behavior on color { ColorAnimation { duration: Look.hoverMs } }

        RowLayout {
            anchors { fill: parent; leftMargin: 14; rightMargin: 14 }
            spacing: 10
            Glyph { name: "keyboard"; size: 20; color: root.capturing ? Look.cyan : Look.dim; Layout.alignment: Qt.AlignVCenter }

            Caps {
                visible: root.capturing ? root.pending !== "" || root.preview.length > 0 : root.keys.length > 0
                keys: root.capturing ? (root.pending !== "" ? root.pending.split("+") : root.preview) : root.keys
                win: root.win
                Layout.alignment: Qt.AlignVCenter
            }
            Txt {
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignVCenter
                visible: root.capturing ? root.pending === "" : root.keys.length === 0
                role: "body"
                wrapMode: Text.NoWrap
                elide: Text.ElideRight
                text: root.hint !== "" ? root.hint : qsTr("Press the keys you want")
                color: root.hint !== "" ? Look.amber : root.capturing ? Look.ink : Look.dim
                Accessible.ignored: true
            }
            Item { Layout.fillWidth: true; visible: !(root.capturing ? root.pending === "" : root.keys.length === 0) }

            Glyph {
                visible: !root.capturing && root.state === "ok"
                name: "check_circle"; size: 20; color: Look.cyan
                Layout.alignment: Qt.AlignVCenter
            }
            Glyph {
                visible: !root.capturing && (root.state === "caution" || root.state === "danger")
                name: "warning"; size: 20; color: root.tone
                Layout.alignment: Qt.AlignVCenter
            }
            Glyph {
                visible: !root.capturing && root.state === "" && root.activeFocus === false
                name: "edit"; size: 18; color: Look.dim
                Layout.alignment: Qt.AlignVCenter
            }
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    TapHandler { onTapped: { root.forceActiveFocus(); if (!root.capturing) root.begin() } }
}
