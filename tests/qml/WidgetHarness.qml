// Test host for the shared widget components: the Nimbus palette plus one WidgetView, driven from Python.
import QtQuick
import "../../shell"

Item {
    id: host
    width: 360; height: 220
    property alias view: view
    QtObject {
        id: pal
        readonly property string sans: "sans-serif"
        readonly property color glass: "#f51b1d30"
        readonly property color glassHi: "#1b1d30"
        readonly property color hairline: "#24ffffff"
        readonly property color cyan: "#83e4fa"
        readonly property color violet: "#bdaaff"
        readonly property color ink: "#f5f5ff"
        readonly property color dim: "#b0b4ce"
        readonly property color danger: "#ff899c"
    }
    Rectangle { anchors.fill: parent; color: "#303040" }
    WidgetView { id: view; objectName: "view"; anchors.fill: parent; ui: pal }
}
