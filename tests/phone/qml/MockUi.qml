import QtQuick

// A stand-in for the shell root: the palette, the three phone states and a log of the commands sent to the daemon.
QtObject {
    id: ui
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    readonly property string sans: "Rubik"
    readonly property real fs: 1.0              // text scale: NimbusButton reads it
    readonly property bool iconFont: false      // NimbusButton asks the root once whether the symbol font is there
    readonly property bool reduceMotion: false
    property var phonePair: null
    property var phoneDevices: null
    property var phoneIndicator: null
    property bool showPhone: false
    property var sent: []
    property int dismissed: 0
    property int closed: 0
    function phoneCmd(what, extra) { sent = sent.concat([Object.assign({ what: what }, extra || {})]) }
    function phoneDismissPair() { dismissed++; phonePair = null }
    function closePhone() { closed++; showPhone = false }
}
