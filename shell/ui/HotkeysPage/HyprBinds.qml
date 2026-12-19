import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Hyprland: the lines the user can paste into hyprland.conf. One line per action:
//   bind = SUPER ALT, X, global, nimbus:toggle
Rectangle {
    id: root
    property var actions: []
    property string appId: "nimbus"
    signal copied(string text)
    readonly property var modNames: ({ Ctrl: "CTRL", Super: "SUPER", Alt: "ALT", Shift: "SHIFT" })
    readonly property var keyNames: ({ Space: "space", Enter: "Return", Escape: "Escape", Backspace: "BackSpace", PageUp: "Prior",
        PageDown: "Next", Minus: "minus", Equal: "equal", Comma: "comma", Period: "period", Slash: "slash", Semicolon: "semicolon",
        Apostrophe: "apostrophe", Backslash: "backslash", BracketLeft: "bracketleft", BracketRight: "bracketright", Grave: "grave" })
    function line(a) {
        var c = a.chord !== undefined ? a.chord : (a.combo || "")
        if (c === "") return ""
        var p = c.split("+"); var key = p.pop()
        var mods = p.map(function (m) { return modNames[m] || m.toUpperCase() }).join(" ")
        var k = keyNames[key] !== undefined ? keyNames[key] : (key.length === 1 ? key.toLowerCase() : key)
        return "bind = " + mods + ", " + k + ", global, " + appId + ":" + a.id
    }
    readonly property var lines: actions.map(line).filter(function (l) { return l !== "" })
    readonly property string block: lines.join("\n")
    implicitWidth: 520
    implicitHeight: col.implicitHeight + Theme.sp.lg * 2
    radius: Theme.r.md
    color: Theme.surfaceInput
    border.width: 1
    border.color: Theme.hc ? Theme.text : Theme.stroke
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Hyprland config lines")
    TextEdit { id: clip; visible: false }
    function copyAll() { clip.text = block; clip.selectAll(); clip.copy(); copied(block) }

    ColumnLayout {
        id: col
        anchors { fill: parent; margins: Theme.sp.lg }
        spacing: Theme.sp.sm
        RowLayout {
            Layout.fillWidth: true
            Label { Layout.fillWidth: true; text: qsTr("Add to hyprland.conf"); role: "bodyStrong" }
            Button { text: qsTr("Copy all"); iconName: "content_copy"; variant: "secondary"; enabled: root.lines.length > 0
                onClicked: root.copyAll() }
        }
        Repeater {
            model: root.lines
            RowLayout {
                required property string modelData
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                Text {
                    Layout.fillWidth: true
                    text: parent.modelData
                    font: Type.font("mono")
                    color: Theme.text
                    wrapMode: Text.WrapAnywhere
                    renderType: Text.NativeRendering
                    textFormat: Text.PlainText
                    Accessible.role: Accessible.StaticText
                    Accessible.name: text
                }
                IconButton { iconName: "content_copy"; tip: qsTr("Copy this line")
                    onClicked: { clip.text = parent.modelData; clip.selectAll(); clip.copy(); root.copied(parent.modelData) } }
            }
        }
        Label { visible: root.lines.length === 0; text: qsTr("Set a key above to get its line."); dim: true; role: "caption" }
    }
}
