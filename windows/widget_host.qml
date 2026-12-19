// One desktop widget window on Windows: the shared WidgetView on the Nimbus palette. windows/widgets_win.py sets the
// properties below and listens to the signals; build_qml() puts this file next to WidgetView.qml and WidgetNode.qml.
import QtQuick

Item {
    id: host
    property string widgetId: ""
    property string title: ""
    property var frame: null
    property string qmlSource: ""
    property var qmlData: ({})
    property var qmlStyle: ({ background: "glass", radius: 22, padding: 14 })
    property var confirm: null
    property bool draggable: true
    property bool resizable: true
    signal act(string name, var args)
    signal answer(string token, bool ok)
    signal hideRequested()
    signal moveBegin()
    signal moveEnd()
    signal resizeBegin()
    signal resizeEnd()

    QtObject {
        id: pal
        readonly property string sans: "Segoe UI"
        readonly property color glass: "#f51b1d30"
        readonly property color glassHi: "#1b1d30"
        readonly property color hairline: "#24ffffff"
        readonly property color cyan: "#83e4fa"
        readonly property color violet: "#bdaaff"
        readonly property color ink: "#f5f5ff"
        readonly property color dim: "#b0b4ce"
        readonly property color danger: "#ff899c"
    }
    WidgetView {
        anchors.fill: parent
        ui: pal
        widgetId: host.widgetId; title: host.title; frame: host.frame
        qmlSource: host.qmlSource; qmlData: host.qmlData; qmlStyle: host.qmlStyle
        confirm: host.confirm; draggable: host.draggable; resizable: host.resizable
        onAct: (n, a) => host.act(n, a)
        onAnswer: (t, ok) => host.answer(t, ok)
        onHideRequested: host.hideRequested()
        // Windows tells us where the cursor is, so the manager follows it itself (like the bar's startMove).
        onMoveBegin: host.moveBegin()
        onMoveEnd: host.moveEnd()
        onResizeBegin: host.resizeBegin()
        onResizeEnd: host.resizeEnd()
    }
}
