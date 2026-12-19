import QtQuick

// One icon component. Material Symbols Rounded via ligature name, with a
// per-name fallback so a missing font never shows ligature text.
Item {
    id: root
    property string name: ""
    property int size: 20                 // 16 / 20 / 24
    property bool filled: false
    property color color: Theme.textDim
    implicitWidth: size
    implicitHeight: size
    Accessible.ignored: true

    // Fallbacks: one Unicode glyph or short text per name. Escapes only, no literal glyphs.
    readonly property var table: ({
        "check": "✓", "check_circle": "✓", "close": "✕", "cancel": "✕", "error": "!",
        "warning": "!", "info": "i", "chevron_right": "›", "chevron_left": "‹",
        "expand_more": "⌄", "expand_less": "⌃", "arrow_back": "←", "arrow_forward": "→",
        "search": "⌕", "add": "+", "remove": "−", "stop": "■", "stop_circle": "■",
        "play_arrow": "▶", "pause": "‖", "skip_next": "▶▶", "replay": "↻", "sync": "↻",
        "undo": "↶", "redo": "↷", "mic": "●", "mic_off": "○", "cloud_off": "☁",
        "radio_button_unchecked": "○", "circle": "●", "more_horiz": "…", "settings": "⚙",
        "content_copy": "❐", "visibility": "◉", "visibility_off": "◎", "delete": "✕",
        "lock": "•", "key": "•", "keyboard": "⌨", "schedule": "◷", "history": "↺",
        "volume_up": "♪", "music_note": "♪", "thumb_up": "+", "thumb_down": "−",
        "bolt": "ϟ", "language": "◌", "home": "⌂", "folder": "▤", "tune": "≡",
        "graphic_eq": "≡", "hourglass_empty": "⌛", "hearing": "◌", "front_hand": "★",
        "terminal": ">", "palette": "◐", "shield": "◇", "extension": "▣", "widgets": "▦",
        "person": "○", "mic_external_on": "●", "psychology": "◐", "movie": "▤",
        "download": "↓", "upload": "↑", "open_in_new": "↗", "star": "★", "block": "⊘",
        "pan_tool": "★", "smart_toy": "▣", "dashboard": "▦", "monitoring": "≡",
        "memory": "▣", "system_update": "↓", "edit": "✎", "notifications": "♪", "pin": "▲"
    })
    readonly property bool ligature: Theme.iconFont
    Text {
        anchors.centerIn: parent
        text: root.ligature ? root.name : (root.table[root.name] !== undefined ? root.table[root.name] : "•")
        color: root.color
        font.family: root.ligature ? "Material Symbols Rounded" : Type.families[0]
        font.pixelSize: root.ligature ? root.size : Math.round(root.size * 0.8)
        font.variableAxes: root.ligature
            ? ({ "FILL": root.filled ? 1 : 0, "wght": 400, "opsz": Math.max(20, Math.min(48, root.size)) })
            : ({})
        renderType: Text.NativeRendering
        Accessible.ignored: true
    }
}
