import QtQuick
import ".."
import "../c"

// Status as glyph + text (never colour alone). Accepts the daemon words: ready, starting, error, off, idle, needs_secret.
Row {
    id: root
    property string status: "idle"
    property string text: ""                   // overrides the default wording
    readonly property var map: ({
        "ready": ["check_circle", qsTr("Connected"), "success"], "connected": ["check_circle", qsTr("Connected"), "success"],
        "ok": ["check_circle", qsTr("Connected"), "success"], "online": ["check_circle", qsTr("Connected"), "success"],
        "starting": ["", qsTr("Connecting"), "accent"], "connecting": ["", qsTr("Connecting"), "accent"],
        "testing": ["", qsTr("Testing"), "accent"], "pending": ["", qsTr("Connecting"), "accent"],
        "error": ["error", qsTr("Error"), "danger"], "failed": ["error", qsTr("Error"), "danger"],
        "needs_secret": ["warning", qsTr("Needs credentials"), "warning"], "needs_key": ["warning", qsTr("Needs credentials"), "warning"],
        "off": ["radio_button_unchecked", qsTr("Off"), "neutral"], "disabled": ["radio_button_unchecked", qsTr("Off"), "neutral"],
        "idle": ["radio_button_unchecked", qsTr("Not tested"), "neutral"], "untested": ["radio_button_unchecked", qsTr("Not tested"), "neutral"]
    })
    readonly property var m: map[status] || map["idle"]
    readonly property color ink: Theme.tone(m[2])
    readonly property bool busy: m[0] === ""
    readonly property string label: text !== "" ? text : m[1]
    spacing: 6
    Accessible.role: Accessible.StaticText
    Accessible.name: label
    Spinner { visible: root.busy; size: 16; color: root.ink; anchors.verticalCenter: parent.verticalCenter }
    Icon { visible: !root.busy; name: root.m[0]; size: 16; color: root.ink; anchors.verticalCenter: parent.verticalCenter }
    Label { text: root.label; role: "caption"; color: root.ink; wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter }
}
