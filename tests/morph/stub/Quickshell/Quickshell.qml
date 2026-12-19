pragma Singleton
import QtQuick
// Test stand-in for the Quickshell singleton: one 1920x1080 screen.
QtObject {
    property var screens: [{ name: "DP-1", x: 0, y: 0, width: 1920, height: 1080 }]
    property string shellDir: ""
    property bool reduced: false
    function env(n) { return n === "HOME" ? "/tmp/nimbus-morph-home" : n === "NIMBUS_REDUCED_MOTION" ? (reduced ? "1" : "") : "" }
}
