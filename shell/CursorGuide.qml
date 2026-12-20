import QtQuick
import QtQuick.Shapes

// The tip stays at the task's logical target. Only the caption changes sides near a screen edge.
Item {
    id: guide
    required property var ui
    required property string family
    required property bool shown
    property bool showCaption: true
    property bool live: false   // following a fingertip: no easing, the position is already smoothed
    opacity: shown ? 1 : 0
    Behavior on x { enabled: !guide.live; NumberAnimation { duration: 420; easing.type: Easing.OutCubic } }
    Behavior on y { enabled: !guide.live; NumberAnimation { duration: 420; easing.type: Easing.OutCubic } }
    Behavior on opacity { NumberAnimation { duration: 170 } }

    Connections {
        target: guide.ui
        function onRippleChanged() { if (guide.shown) pulse.restart() }
        function onPointerLabelChanged() { reveal.restart() }
    }
    Rectangle {
        id: wave
        width: 78; height: 78; radius: 39; x: -39; y: -39
        color: "#197de7ff"; border.color: "#83e4fa"; border.width: 2
        opacity: 0
        ParallelAnimation {
            id: pulse
            NumberAnimation { target: wave; property: "scale"; from: 0.16; to: 1; duration: 560; easing.type: Easing.OutCubic }
            NumberAnimation { target: wave; property: "opacity"; from: 1; to: 0; duration: 560 }
        }
    }
    Rectangle {
        x: -17; y: -17; width: 34; height: 34; radius: 17
        color: "#2583e4fa"; border.color: "#8083e4fa"
        SequentialAnimation on scale {
            loops: Animation.Infinite; running: guide.shown
            NumberAnimation { from: 0.8; to: 1.12; duration: 950; easing.type: Easing.InOutSine }
            NumberAnimation { from: 1.12; to: 0.8; duration: 950; easing.type: Easing.InOutSine }
        }
    }
    Shape {
        width: 26; height: 30
        ShapePath {
            strokeColor: "#13192e"; strokeWidth: 1.8; joinStyle: ShapePath.RoundJoin
            fillGradient: LinearGradient {
                x1: 0; y1: 0; x2: 18; y2: 24
                GradientStop { position: 0; color: "#ecffff" }
                GradientStop { position: 0.5; color: "#82e5ff" }
                GradientStop { position: 1; color: "#c6a6ff" }
            }
            PathSvg { path: "M 0 0 L 4 25 L 10 16 L 21 14 Z" }
        }
    }
    Rectangle {
        visible: guide.showCaption && guide.ui.pointerLabel !== ""
        x: Math.max(6 - guide.x, Math.min(24, guide.parent.width - guide.x - width - 6))
        y: guide.y + height + 24 > guide.parent.height ? -height - 12 : 18
        width: Math.min(caption.implicitWidth + 43, 380, guide.parent.width - 12)
        height: 34; radius: 13; color: "#f515182a"; border.color: "#897ecefa"
        Behavior on width { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
        Rectangle { x: 12; y: 14; width: 6; height: 6; radius: 3; color: "#83e4fa" }
        Text {
            id: caption
            x: 26; width: Math.max(0, parent.width - 38); anchors.verticalCenter: parent.verticalCenter
            text: guide.ui.pointerLabel; textFormat: Text.PlainText; elide: Text.ElideRight
            font.family: guide.family; font.pixelSize: 13; font.weight: Font.Medium; color: "#f5f5ff"
            NumberAnimation { id: reveal; target: caption; property: "opacity"; from: 0.2; to: 1; duration: 220 }
        }
    }
}
