pragma Singleton
import QtQuick

// Typography tokens. Sizes = base px x scale, never below 11.
QtObject {
    id: root
    readonly property bool win: Qt.platform.os === "windows"
    property var scales: [0.85, 1.0, 1.15, 1.3, 1.5]
    property real scale: 1.0               // host sets from OS text scale; Appearance can override
    readonly property int minPx: 11

    readonly property string sans: win ? "Segoe UI Variable Text" : "Google Sans Flex"
    readonly property var families: win
        ? ["Segoe UI Variable Text", "Segoe UI", "Noto Sans Devanagari UI", "Noto Sans Devanagari", "Mukta", "Nirmala UI"]
        : ["Google Sans Flex", "Inter", "Noto Sans", "Noto Sans Devanagari UI", "Noto Sans Devanagari", "Mukta", "Nirmala UI"]
    readonly property var monoFamilies: ["JetBrains Mono", "Cascadia Mono", "DejaVu Sans Mono", "monospace"]

    // role -> [px, line, weight, mono]
    readonly property var roles: ({
        "caption":    [12, 16, Font.Normal,   false],
        "body":       [win ? 14 : 13, win ? 20 : 18, Font.Normal, false],
        "bodyStrong": [win ? 14 : 13, win ? 20 : 18, Font.DemiBold, false],
        "bodyLg":     [15, 21, Font.Normal,   false],
        "subtitle":   [17, 24, Font.DemiBold, false],
        "title":      [20, 28, Font.DemiBold, false],
        "hero":       [28, 36, Font.DemiBold, false],
        "numeral":    [44, 48, Font.DemiBold, false],
        "mono":       [12, 16, Font.Normal,   true]
    })
    function r(role) { return roles[role] || roles["body"] }
    function px(role) { return Math.max(minPx, Math.round(r(role)[0] * scale)) }
    function line(role) { return Math.round(r(role)[1] * scale) }
    // proportional line height, so wrapped text never clips at any scale
    function ratio(role) { return r(role)[1] / r(role)[0] }
    function font(role) {
        var d = r(role)
        return Qt.font({ families: d[3] ? monoFamilies : families, pixelSize: px(role), weight: d[2] })
    }
    // one text line at this role, used for single-line control heights
    function oneLine(role) { return Math.ceil(px(role) * ratio(role)) }
}
