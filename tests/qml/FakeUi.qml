import QtQuick

// A stand-in for the shell root: the palette and the state the cards read.
QtObject {
    id: ui
    property bool expanded: false
    property bool heroOrb: true
    property bool alwaysShowBar: false
    readonly property bool heroCollapsed: heroOrb && !alwaysShowBar && !expanded
    property bool showResults: true
    property var card: null
    property var review: null
    property var reviewSuggest: null
    property var confirm: null
    property var setup: null
    property bool setupHidden: false
    property bool askConsent: false
    property bool showSettings: false
    property bool busy: false
    property bool listening: false
    property bool transcribing: false
    property bool trayShown: true
    property bool reducedMotion: false
    property string errorText: ""
    property string sayText: ""
    property string status: ""
    property var arcCtl: null
    property ListModel stepsModel: ListModel {}
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property string sans: "sans"
    property var actions: []
    function cardAction(what, arg) { actions.push(what) }
    function reviewAnswer(what) { actions.push("review:" + what) }
    function answerReviewSuggest(yes) { actions.push("suggest:" + yes) }
    function modelLabel() { return "Claude" }
    function toClient(o) {}
    function saveSettings() {}
}
