import QtQuick
// Test copy of the shell root mock (design-reference harness Ui.qml) plus the repo-setup bits.
// Mock of the shell root ("ui"): same property names and palette as shell/shell.qml:564-572. Data is sample data only.
Item {
    id: ui
    FontLoader { id: sansFont; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }
    readonly property string sans: sansFont.status === FontLoader.Ready ? sansFont.font.family : "Rubik"
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    // accessibility + icon-font bits the shared buttons now read from the root
    property real fs: 1.0
    property bool hc: false
    property bool iconFont: false
    property bool listening: false
    property bool transcribing: false
    property bool busy: false
    property bool hearing: false
    property real level: 0
    property string mode: "drive"
    property bool askConsent: false
    property var confirm: null
    property string status: ""
    property string partial: ""
    property bool voiceReady: true
    property bool showSettings: false
    property int page: 0
    property var models: [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-opus-5-5", "neurology", "Opus 5.5"], ["claude-haiku-5-5", "bolt", "Haiku 5.5"], ["srv:home", "dns", "Qwen3.8 27B (home server)"]]
    property string model: "claude-sonnet-5-5"
    property bool expanded: true
    property string errorText: ""
    property string sayText: ""
    property var card: null
    property bool trayShown: true
    property bool showResults: true
    property var setup: null
    property bool setupHidden: false
    property bool bridgeUp: false
    property bool alwaysOn: true
    property bool askDeletes: false
    property real islandX: -1
    property real islandY: -1
    property string dockPos: "top"
    property var keys: []
    property string keyMsg: ""
    property string connectMsg: ""
    property string pendingText: ""
    property bool driveConsent: false
    property var input: null
    // repo setup: the stack of cards registers itself here; every message to the daemon is recorded in `sent`
    property var repo: null
    property var sent: []
    function toClient(o) { sent = sent.concat([JSON.parse(JSON.stringify(o))]) }
    function modelLabel() { const m = models.find(m => m[0] === model); return m ? m[2] : model }
    function send(t) {} function stop() {} function talkDown() {} function pressEsc() {}
    function saveSettings() {} function setAlwaysOn(on) { alwaysOn = on }
    function setMode(m) { mode = m } function chooseModel(id) { model = id } function answer(a) {}
}
