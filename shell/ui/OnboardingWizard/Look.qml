pragma Singleton
import QtQuick

// Onboarding design tokens. The shipped Nimbus language (nimbus-design-language.md), NOT the Theme.qml scale:
// dark navy glass, cyan accent, radii 24 / 22 / 14 / 12 / 11 / 10, one hairline, no blur, no new hues.
// Every onboarding file reads colour, size, radius and motion from here and nowhere else.
QtObject {
    id: look

    // ---- set by the host -------------------------------------------------
    property string sans: Qt.application.font.family     // the bar's ui.sans
    property real textScale: 1.0                          // 0.85 .. 1.5
    property bool reducedMotion: false                    // OS flag or NIMBUS_REDUCE_MOTION
    property bool tabular: true

    // ---- colour ----------------------------------------------------------
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color cyan: "#83e4fa"          // focus, done, selected, live
    readonly property color violet: "#bdaaff"        // working and busy only
    readonly property color danger: "#ff899c"        // errors, Deny
    readonly property color amber: "#ffca89"         // caution only (denied mic, conflicts)
    readonly property color hairline: "#24ffffff"
    readonly property color onAccent: "#121929"      // dark text on a bright fill
    readonly property color primaryInk: onAccent     // same token, the name the buttons use

    readonly property color cardTop: "#22243a"
    readonly property color cardBottom: "#171927"
    readonly property color input: "#101220"
    readonly property color tile: Qt.rgba(1, 1, 1, 0.06)
    readonly property color tileFill: tile           // alias
    readonly property color tileLine: Qt.rgba(1, 1, 1, 0.07)
    readonly property color hover: "#19ffffff"
    readonly property color track: "#20ffffff"
    readonly property color canvas: "#0d0e16"        // behind cards in renders and previews only

    // ---- radius ----------------------------------------------------------
    readonly property int rCard: 24
    readonly property int rResult: 22
    readonly property int rTile: 14                  // rows and tiles are 12 to 15
    readonly property int rTileSmall: 12
    readonly property int rInput: 11
    readonly property int rButton: 10                // primary is a pill: height / 2

    // ---- space -----------------------------------------------------------
    readonly property int pad: 20                    // card padding
    readonly property int padY: 18
    readonly property int cardWidth: 640
    readonly property int stack: 10                  // between stacked cards
    readonly property int gap: 14
    readonly property int gapSmall: 8
    readonly property int buttonH: 36
    readonly property int tileSize: 36

    // ---- type (px, scaled) -----------------------------------------------
    function px(n) { return Math.round(n * textScale) }
    readonly property int sizeTitle: px(19)          // card title, DemiBold
    readonly property int sizeBody: px(15)           // lead and body
    readonly property int sizeStep: px(15)           // step title, DemiBold
    readonly property int sizeDetail: px(13)         // detail, dim
    readonly property int sizeFine: px(12)           // fine print, dim
    readonly property int sizeButton: px(13)         // button label, Medium
    readonly property int sizeCode: px(28)           // pairing code, monospace
    readonly property real lineHeight: 1.22          // Devanagari needs the room
    readonly property string mono: "monospace"

    // ---- motion (ms) -----------------------------------------------------
    readonly property int tick: reducedMotion ? 0 : 60
    readonly property int press: reducedMotion ? 0 : 90
    readonly property int hoverMs: reducedMotion ? 0 : 120
    readonly property int arrive: reducedMotion ? 0 : 160
    readonly property int stepMs: reducedMotion ? 0 : 180
    readonly property int pop: reducedMotion ? 0 : 300
    readonly property real pressScale: 0.96
    readonly property real arriveScale: 0.95
    readonly property real stepFrom: 0.25

    // ---- icons -----------------------------------------------------------
    readonly property string iconFamily: "Material Symbols Rounded"
    readonly property bool iconFont: Qt.fontFamilies().indexOf(iconFamily) >= 0

    // ---- helpers ---------------------------------------------------------
    function alpha(c, a) { return Qt.alpha(c, a) }
    function toneColor(tone) {
        return tone === "ok" || tone === "live" ? cyan : tone === "busy" ? violet : tone === "danger" ? danger
             : tone === "caution" || tone === "warn" ? amber : dim
    }
}
