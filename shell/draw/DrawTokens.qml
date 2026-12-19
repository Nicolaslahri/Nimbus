pragma Singleton
import QtQuick

// The only place drawing colours and motion numbers live (design language: nimbus-design-language.md).
// drawing/tokens.py reads the "token:" lines below so python (contrast checks, defaults) and QML never drift.
QtObject {
    // token: cyan #83e4fa
    readonly property color cyan: "#83e4fa"
    // token: violet #bdaaff
    readonly property color violet: "#bdaaff"
    // token: amber #ffca89
    readonly property color amber: "#ffca89"
    // token: danger #ff899c
    readonly property color danger: "#ff899c"
    // token: ink #f5f5ff
    readonly property color ink: "#f5f5ff"
    // token: dim #b0b4ce
    readonly property color dim: "#b0b4ce"
    // token: hairline #24ffffff
    readonly property color hairline: "#24ffffff"
    // token: glass #f51b1d30
    readonly property color glass: "#f51b1d30"
    // token: casing #99101322
    readonly property color casing: "#99101322"
    // token: scrim #99070914
    readonly property color scrim: "#99070914"

    readonly property real casingWidth: 1.5
    readonly property bool reducedMotion: false   // the host overrides this from the user's setting
    // motion, ms (150-320, OutCubic / OutQuint)
    readonly property int fadeMs: 200
    readonly property int popMs: 160
    readonly property int cardMs: 240
    readonly property int drawMsMin: 240
    readonly property int drawMsMax: 620
    readonly property real popFrom: 0.95
    readonly property string handFont: "Caveat"

    function color(name, fallback) {
        switch (name) {
        case "cyan": return cyan
        case "violet": return violet
        case "amber": return amber
        case "danger": return danger
        case "ink": return ink
        case "dim": return dim
        case "glass": return glass
        case "scrim": return scrim
        case "casing": return casing
        case "hairline": return hairline
        case "": case undefined: case null: return fallback === undefined ? cyan : color(fallback)
        }
        return name   // a hex string from the model
    }
    function drawMs(length) { return Math.round(Math.max(drawMsMin, Math.min(drawMsMax, drawMsMin + length * 0.9))) }
}
