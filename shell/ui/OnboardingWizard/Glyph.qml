import QtQuick

// One icon: Material Symbols Rounded by ligature name, a plain Unicode glyph when the font is missing.
Item {
    id: root
    property string name: ""
    property int size: 18
    property bool filled: false
    property color color: Look.dim
    implicitWidth: size
    implicitHeight: size
    Accessible.ignored: true

    // Fallbacks as escapes only.
    readonly property var table: ({
        "check": "✓", "check_circle": "✓", "close": "✕", "error": "!", "warning": "!", "info": "i",
        "arrow_back": "←", "arrow_forward": "→", "chevron_right": "›", "expand_more": "▾",
        "mic": "●", "mic_off": "○", "keyboard": "⌨", "volume_up": "♪", "language": "◌",
        "extension": "▣", "movie": "▤", "neurology": "◐", "lock": "•", "shield": "◇",
        "key": "•", "content_copy": "❐", "open_in_new": "↗", "download": "↓", "sync": "↻",
        "progress_activity": "◌", "visibility": "◉", "visibility_off": "◎", "hearing": "◌",
        "play_arrow": "▶", "bolt": "ϟ", "schedule": "◷", "remove": "−", "add": "+",
        "settings": "⚙", "tune": "≡", "dns": "▤", "terminal": ">", "waving_hand": "★"
    })
    readonly property bool ligature: Look.iconFont
    Text {
        anchors.centerIn: parent
        text: root.ligature ? root.name : (root.table[root.name] !== undefined ? root.table[root.name] : "•")
        color: root.color
        font.family: root.ligature ? Look.iconFamily : Look.sans
        font.pixelSize: root.ligature ? root.size : Math.round(root.size * 0.8)
        font.variableAxes: root.ligature ? ({ "FILL": root.filled ? 1 : 0, "wght": 400, "opsz": Math.max(20, Math.min(48, root.size)) }) : ({})
        renderType: Text.NativeRendering
        Accessible.ignored: true
    }
}
