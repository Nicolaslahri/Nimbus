// Stand-in for the shell root, just the properties the card/bar components read. Used by render_shell.py.
import QtQuick

QtObject {
    id: ui
    property string sans: "Sans"
    property real fs: 1.0
    property bool hc: false
    property bool offline: false
    property int offlineQueued: 0
    property string offlineHint: ""
    property var usage: null
    property bool showUsage: false
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color panelTop: "#22243a"
    readonly property color panelBot: "#171927"
    readonly property color barTop: "#272940"
    readonly property color barBot: "#161725"
    readonly property color well: "#24263c"
    readonly property color field: "#101220"
    readonly property color edge: "#43455d"
    readonly property color toggleOff: "#46495d"
    readonly property color onAccent: "#121929"
    readonly property string assistantName: "Nimbus"
    readonly property string wakeName: "Nimbus"
    property var quickPalette: QtObject {
        property bool open: false
        property bool hasItems: false
        function toggle() {}
        function search(t) {}
        function runSelected() {}
        function close() {}
    }
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    readonly property color wash: Qt.rgba(1, 1, 1, 0.06)
    readonly property color washLine: Qt.rgba(1, 1, 1, 0.08)
    property bool expanded: true
    property bool iconFont: false
    property bool showResults: true
    property bool trayShown: true
    property bool listening: false
    property bool transcribing: false
    property bool busy: false
    property bool hearing: false
    property real level: 0
    property string partial: ""
    property string status: ""
    property string sayText: ""
    property string errorText: ""
    property var card: null
    property string mode: "drive"
    property bool askConsent: false
    property var confirm: null
    property bool paused: false
    property string pauseReason: ""
    property var stepWait: null
    property bool stepMode: false
    property bool showSettings: false
    property int page: 0
    property bool voiceReady: true
    property var log: []
    property var mentionItems: []        // @-mentions the command bar offers
    property string mentionQuery: ""
    property int schedCount: 0           // scheduled jobs
    property bool showJobs: false
    function applyMention(m) { log.push("mention:" + m) }
    function modelLabel() { return "Sonnet 5.5" }
    function send(t) { log.push("send:" + t) }
    function stop() { log.push("stop") }
    function talkDown() { log.push("talk") }
    function pressEsc() { log.push("esc") }
    function setStepMode(on) { stepMode = on; log.push("step_mode:" + on) }
    function toClient(m) { log.push("client:" + JSON.stringify(m)) }
}
