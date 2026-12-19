pragma Singleton
import QtQuick

// Motion tokens. Durations collapse to 0 when reduced. Every infinite loop in
// components must be gated on `!Motion.reduced` and on being visible.
QtObject {
    id: root
    // "auto" follows the OS flag, "on" forces reduced, "off" forces full motion.
    // The host sets `osReduced` (Windows SPI_GETCLIENTAREAANIMATION, Linux gsettings
    // enable-animations) and may set `mode` from NIMBUS_REDUCE_MOTION.
    property string mode: "auto"
    property bool osReduced: false
    readonly property bool reduced: mode === "on" || (mode === "auto" && osReduced)

    readonly property int instant: 0
    readonly property int fast: reduced ? 0 : 90
    readonly property int base: reduced ? 0 : 160
    readonly property int slow: reduced ? 0 : 260
    readonly property int deliberate: reduced ? 0 : 420
    function exit(ms) { return Math.round(ms * 0.8) }

    readonly property int enter: Easing.OutCubic
    readonly property int leave: Easing.InCubic
    readonly property int idle: Easing.InOutSine
    readonly property int spring: Easing.OutBack
    readonly property real overshoot: 1.2
    readonly property real pressScale: 0.97
    readonly property real popFrom: 0.95
    readonly property int rise: 8          // max translate in px
    readonly property int stagger: 28      // ms per item, max 4 items
}
