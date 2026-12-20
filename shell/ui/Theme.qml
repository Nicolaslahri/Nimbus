pragma Singleton
import QtQuick

// Semantic design tokens. Components never contain hex values.
// Host wiring (all optional):
//   Theme.scheme        "auto" | "dark" | "light" | "hc"
//   Theme.accentOS      Windows UISettings accent / portal accent-color / kdeglobals AccentColor
//   Theme.accentTheme   ~/.config/nimbus/theme.json accent (hot reload, matugen/pywal)
//   Theme.accentCustom  Appearance swatch
//   Theme.override({...}) the only way Appearance edits tokens
QtObject {
    id: root

    // ---------- inputs ----------
    property string scheme: "auto"
    property bool osDark: Application.styleHints ? Application.styleHints.colorScheme !== Qt.Light : true
    property bool osHighContrast: false
    property color accentOS: "transparent"       // alpha 0 = not provided
    property color accentTheme: "transparent"
    property color accentCustom: "transparent"
    property bool reduceTransparency: false
    property int rounding: 12                    // Hyprland decoration:rounding, clamped 8..16 for md
    property bool iconFont: Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0

    function override(p) {
        if (p.scheme !== undefined) scheme = p.scheme
        if (p.accent !== undefined) accentCustom = p.accent
        if (p.reduceTransparency !== undefined) reduceTransparency = p.reduceTransparency
        if (p.rounding !== undefined) rounding = p.rounding
        if (p.textScale !== undefined) Type.scale = p.textScale
        if (p.reduceMotion !== undefined) Motion.mode = p.reduceMotion
    }

    // ---------- mode ----------
    readonly property string mode: scheme === "hc" || (scheme === "auto" && osHighContrast) ? "hc"
        : scheme === "light" ? "light"
        : scheme === "dark" ? "dark"
        : (osDark ? "dark" : "light")
    readonly property bool hc: mode === "hc"
    readonly property bool dark: mode !== "light"
    function pick(d, l, h) { return mode === "hc" ? h : mode === "light" ? l : d }

    // ---------- colour math ----------
    function _lin(v) { return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }
    function luminance(c0) { var c = Qt.color(c0); return 0.2126 * _lin(c.r) + 0.7152 * _lin(c.g) + 0.0722 * _lin(c.b) }
    function contrast(a0, b0) {
        var a = Qt.color(a0), b = Qt.color(b0)
        var la = luminance(a), lb = luminance(b)
        return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
    }
    function mix(a, b, t) { return Qt.rgba(a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t, 1) }
    // nudge fg toward white/black until it reaches `ratio` against bg
    function ensure(fg, bg, ratio) {
        if (contrast(fg, bg) >= ratio) return fg
        var to = luminance(bg) < 0.5 ? "#ffffff" : "#000000"
        for (var i = 1; i <= 20; i++) {
            var c = mix(fg, Qt.color(to), i / 20)
            if (contrast(c, bg) >= ratio) return c
        }
        return Qt.color(to)
    }

    // ---------- neutral palette ----------
    readonly property color bg:            pick("#0a0b10", "#f4f5f9", "#000000")
    readonly property color surfaceBase:   pick("#10121a", "#ffffff", "#000000")
    readonly property real  surfaceAlpha:  (reduceTransparency || hc) ? 1.0 : 0.96
    readonly property color surface:       Qt.alpha(surfaceBase, surfaceAlpha)
    readonly property color surfaceRaised: pick("#1a1d29", "#eceef5", "#1a1a1a")
    readonly property color surfaceInput:  pick("#0b0c12", "#ffffff", "#000000")
    readonly property color stroke:        pick("#232736", "#d9dce8", "#ffffff")
    readonly property color strokeStrong:  pick("#6e7190", "#6b6f86", "#ffffff")
    readonly property color text:          pick("#f5f5ff", "#14161f", "#ffffff")
    readonly property color textDim:       pick("#aab0c6", "#4a4e63", "#ffffff")
    readonly property color textFaint:     pick("#8a91a8", "#62667c", "#e0e0e0")
    readonly property color success:       pick("#8fe3b5", "#1a6b43", "#3ff23f")
    readonly property color warning:       pick("#ffca89", "#8a5300", "#ffff00")
    readonly property color danger:        pick("#ff899c", "#b3202f", "#ff7f7f")
    readonly property color textOnDanger: readable(danger)
    // the bloom sheet: one dark glass pane with a hairline edge (settings window)
    readonly property color sheet:         pick(Qt.rgba(0.039, 0.043, 0.063, reduceTransparency ? 1 : 0.97), "#f4f5f9", "#000000")
    readonly property color sheetEdge:     pick(Qt.rgba(1, 1, 1, 0.09), "#d9dce8", "#ffffff")
    readonly property color scrim:         pick(Qt.rgba(0, 0, 0, 0.45), Qt.rgba(0, 0, 0, 0.25), Qt.rgba(0, 0, 0, 0.8))

    // ---------- accent (spent only on state) ----------
    readonly property color accentDefault: pick("#83e4fa", "#00677f", "#1aebff")
    readonly property color accent: {
        if (hc) return accentDefault
        if (accentCustom.a > 0) return accentCustom
        if (accentTheme.a > 0) return accentTheme
        // The system accent is not something the user picked in Nimbus, and Windows hands over its darker shades
        // (a deep blue measured 2.2 to 1 on the dark cards, under the 3 to 1 minimum for sliders and rings), so it is
        // lifted until shapes in it can be seen. A swatch (accentCustom) or theme.json colour is used exactly as chosen.
        if (accentOS.a > 0) return ensure(accentOS, surfaceBase, 3.2)
        return accentDefault
    }
    readonly property color accentText: ensure(accent, surfaceBase, 4.5)
    readonly property color accentFill: accent
    function readable(bg) { return contrast("#0b1020", bg) >= contrast("#ffffff", bg) ? "#0b1020" : "#ffffff" }
    readonly property color textOnAccent: readable(accentFill)
    readonly property color focusRing: dark ? ensure(accent, bg, 3.0) : text

    // ---------- geometry ----------
    readonly property QtObject sp: QtObject {
        readonly property int xxs: 2
        readonly property int xs: 4
        readonly property int sm: 8
        readonly property int md: 12
        readonly property int lg: 16
        readonly property int xl: 20
        readonly property int xxl: 24
        readonly property int xxxl: 32
    }
    readonly property QtObject r: QtObject {
        readonly property int xs: 4
        readonly property int sm: 8
        readonly property int md: Math.max(8, Math.min(16, root.rounding))
        readonly property int lg: 16
        readonly property int xl: 28           // the bloom sheet (settings window)
    }
    function pill(h) { return h / 2 }
    readonly property int hit: Type.scale >= 1.3 ? 44 : 32
    readonly property int rowH: Math.max(40, hit)
    readonly property int cardPad: 16
    readonly property int pagePad: 24
    readonly property int barH: 52
    readonly property int stackW: 640
    readonly property int focusW: hc ? 3 : 2
    readonly property int borderW: 1
    readonly property bool shadows: !hc && !reduceTransparency
    // elevation: [blur, y, alpha]
    readonly property var e2: [24, 8, dark ? 0.14 : 0.10]
    readonly property var e3: [32, 12, 0.24]

    // status tones -> colour (text/glyph colour; fills are tint(tone, 0.14))
    function tone(name) {
        return name === "accent" ? accentText : name === "success" ? success : name === "warning" ? warning
             : name === "danger" ? danger : textDim
    }
    function tint(c, a) { return Qt.alpha(c, a === undefined ? 0.14 : a) }
}
