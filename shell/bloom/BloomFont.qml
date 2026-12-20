// The shell's own typeface: Google Sans Flex (SIL OFL 1.1, shell/fonts/OFL.txt). Falls back to Rubik, then Segoe UI, then sans-serif.
import QtQuick

QtObject {
    id: bf
    property string fallback: "Rubik"
    readonly property FontLoader loader: FontLoader { source: Qt.resolvedUrl("../fonts/GoogleSansFlex.ttf") }
    readonly property bool ready: loader.status === FontLoader.Ready
    readonly property string family: ready ? loader.font.family : fallback
}
