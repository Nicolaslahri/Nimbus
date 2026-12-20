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
    // token: casing #cc101322
    readonly property color casing: "#cc101322"
    // token: navy #101322
    readonly property color navy: "#101322"
    // token: scrim #99070914
    readonly property color scrim: "#99070914"

    readonly property real casingWidth: 2.0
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

    // WCAG contrast helpers: pick text/stroke colours that stay readable on whatever is behind them.
    function _lin(v) { return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }
    function luminance(c) { const k = Qt.color(c); return 0.2126 * _lin(k.r) + 0.7152 * _lin(k.g) + 0.0722 * _lin(k.b) }
    function contrast(a, b) {
        const la = luminance(a), lb = luminance(b)
        return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
    }
    // ink or glass, whichever reads better on bg
    function onColor(bg) { return contrast(ink, bg) >= contrast(glass, bg) ? ink : glass }
}
