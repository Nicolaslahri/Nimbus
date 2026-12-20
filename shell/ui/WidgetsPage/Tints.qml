import QtQuick
import ".."

// Sticky note tints: the daemon's seven colours (stickies.PALETTE), shown as a tint over the page surface so text keeps
// its contrast. The names are the daemon's own; the old four (neutral1..3, accent) still resolve to grey, blue, purple, yellow.
QtObject {
    readonly property var names: ["yellow", "orange", "pink", "purple", "blue", "green", "grey"]
    readonly property var hex: ({ yellow: "#ffe27a", orange: "#ffb86b", pink: "#ff9ec4", purple: "#c4a4ff",
                                  blue: "#8fd0ff", green: "#9fe5b0", grey: "#d3d8e6" })
    readonly property var legacy: ({ neutral1: "grey", neutral2: "blue", neutral3: "purple", accent: "yellow" })
    function norm(n) { var k = legacy[n] || n; return hex[k] ? k : "yellow" }
    function label(n) {
        n = norm(n)
        return n === "yellow" ? qsTr("Yellow") : n === "orange" ? qsTr("Orange") : n === "pink" ? qsTr("Pink") : n === "purple" ? qsTr("Purple")
             : n === "blue" ? qsTr("Blue") : n === "green" ? qsTr("Green") : qsTr("Grey")
    }
    function fill(n) { return Theme.mix(Theme.surfaceRaised, hex[norm(n)], 0.30) }
    function edge(n) { return Theme.mix(Theme.strokeStrong, hex[norm(n)], 0.55) }
}
