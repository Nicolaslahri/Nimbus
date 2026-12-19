import QtQuick
import "../../ArcPalette.js" as P

// Danger dot at the top of the lens ring: the camera is physically on. Overlay for the card and full
// views (the host does not load marks on the 44 px orb). `arc` is set by ArcView.
Item {
    id: root
    function tok(n) { var c = P.rgb(n); return Qt.rgba(c[0] / 255, c[1] / 255, c[2] / 255, 1) }
    property var arc: null
    readonly property bool camOn: arc === null || arc.camActive === undefined || arc.camActive
    readonly property real u: Math.min(width, height) / 360
    visible: camOn
    // ring radius 0.8 * 162 = 129.6 above the centre
    Rectangle {
        id: halo
        width: 16 * root.u; height: width; radius: width / 2
        x: root.width / 2 - width / 2; y: root.height / 2 - 129.6 * root.u - height / 2
        color: tok("danger"); opacity: 0.22
    }
    Rectangle {
        id: dot
        width: 8 * root.u; height: width; radius: width / 2
        x: root.width / 2 - width / 2; y: root.height / 2 - 129.6 * root.u - height / 2
        color: tok("danger")
        SequentialAnimation on opacity {
            running: root.visible && !(root.arc && root.arc.reducedMotion)
            loops: Animation.Infinite
            NumberAnimation { to: 0.55; duration: 900; easing.type: Easing.InOutSine }
            NumberAnimation { to: 1.0; duration: 900; easing.type: Easing.InOutSine }
        }
    }
}
