import QtQuick
import ".."
import "../c"

// Copy icon. Emits copy(text); swaps to a check for 1.4 s so the click is visible and readable.
IconButton {
    id: root
    property string value: ""
    property string what: qsTr("result")
    property bool copied: false
    signal copy(string text)
    iconName: copied ? "check" : "content_copy"
    tip: copied ? qsTr("Copied") : qsTr("Copy %1 (Ctrl+C)").arg(what)
    tone: copied ? "accent" : "neutral"
    enabled: value !== ""
    function trigger() { root.copy(root.value); root.copied = true; reset.restart() }
    onClicked: trigger()
    Timer { id: reset; interval: 1400; onTriggered: root.copied = false }
}
