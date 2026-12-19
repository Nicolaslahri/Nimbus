import QtQuick
import ".."

// Sticky note tints: three neutral steps and one accent. Fill is opaque so text contrast is predictable.
QtObject {
    readonly property var names: ["neutral1", "neutral2", "neutral3", "accent"]
    function label(n) {
        return n === "neutral2" ? qsTr("Soft") : n === "neutral3" ? qsTr("Deep") : n === "accent" ? qsTr("Accent") : qsTr("Plain")
    }
    function fill(n) {
        var base = Theme.surfaceRaised
        return n === "neutral2" ? Theme.mix(base, Theme.text, 0.10)
            : n === "neutral3" ? Theme.mix(base, Theme.text, 0.20)
            : n === "accent" ? Theme.mix(Theme.surfaceBase, Theme.accent, 0.30)
            : base
    }
    function edge(n) { return n === "accent" ? Theme.accent : Theme.strokeStrong }
}
