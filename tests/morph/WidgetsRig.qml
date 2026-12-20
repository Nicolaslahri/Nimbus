// The desktop widgets as bloom tiles: the real WidgetView (shell/WidgetView.qml) fed real frames from widgets.py, on a dark
// stand-in desktop. tests/morph/widgets_stills.py drives it. Positions are the daemon's (x, y, w, h).
import QtQuick
import "../../shell"

Item {
    id: rig
    width: 1280; height: 760
    property var list: []         // widgets.Engine summaries
    property var frames: ({})     // id -> frame
    property bool allHidden: false
    function load(l, f) { list = l; frames = f }
    Rectangle { anchors.fill: parent; color: "#0b0d14" }
    QtObject {
        id: pal
        property color glass: "#f51b1d30"; property color glassHi: "#1b1d30"; property color hairline: "#24ffffff"
        property color cyan: "#83e4fa"; property color violet: "#b69cff"; property color ink: "#ffffff"; property color dim: "#9aa1b8"
        property color danger: "#ff7d8e"; property string sans: "sans-serif"; property bool hc: false; property bool reducedMotion: true
        property bool iconFont: false
    }
    Repeater {
        model: rig.allHidden ? [] : rig.list.filter(w => w.visible)
        delegate: Item {
            id: slot
            required property var modelData
            x: modelData.x; y: modelData.y; width: modelData.w; height: modelData.h
            WidgetView {
                id: wv
                objectName: "view_" + slot.modelData.id
                anchors.fill: parent
                ui: pal
                widgetId: slot.modelData.id
                title: slot.modelData.name
                frame: rig.frames[slot.modelData.id] || null
                onMoveBy: (dx, dy) => { slot.x += dx; slot.y += dy }
            }
        }
    }
}
