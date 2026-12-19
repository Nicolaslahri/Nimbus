import QtQuick
// A layer-shell window as a plain Item. shell.qml is rewritten by render_shell.py so that its `anchors { ... }` line
// becomes aTop/aBottom/full and `WlrLayershell.keyboardFocus` becomes `kbFocus`.
Item {
    id: win
    property var screen: null
    property color color: "transparent"
    property int exclusionMode: 0
    property var mask: null
    property bool aTop: false
    property bool aBottom: false
    property bool full: false
    property int kbFocus: 0
    property real mLeft: 0
    property real mTop: 0
    property real mBottom: 0
    readonly property QtObject margins: QtObject { property real left: win.mLeft; property real top: win.mTop; property real bottom: win.mBottom; property real right: 0 }
    width: full ? (screen ? screen.width : 1920) : implicitWidth
    height: full ? (screen ? screen.height : 1080) : implicitHeight
    x: full ? 0 : margins.left
    y: full ? 0 : (aTop ? margins.top : (screen ? screen.height : 1080) - margins.bottom - height)
}
