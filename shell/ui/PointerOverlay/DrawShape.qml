import QtQuick
import QtQuick.Shapes
import ".."
import "../c"

// One daemon "draw" event: text | arrow | circle | box | line. Geometry accepts both event shapes:
//   {shape, at:[x,y], to:[x,y], size2:[w,h], r, text, size, box, align, color, width, fill, seconds, id}   (voice click, Linux bar)
//   {shape, x, y, x2, y2, w, h, ...}                                                                         (nimbusd "do":"draw")
// Colour comes from the event when given (the model picks it), else the accent.
Item {
    id: root
    property var d: ({})
    property size bounds: Qt.size(0, 0)
    signal expired(string id)
    anchors.fill: parent
    Accessible.ignored: true

    readonly property string kind: d.shape || ""
    readonly property real ax: d.at ? d.at[0] : (d.x || 0)
    readonly property real ay: d.at ? d.at[1] : (d.y || 0)
    readonly property bool hasTo: d.to !== undefined || d.x2 !== undefined
    readonly property real bx: d.to ? d.to[0] : (d.x2 !== undefined ? d.x2 : ax)
    readonly property real by: d.to ? d.to[1] : (d.y2 !== undefined ? d.y2 : ay)
    readonly property real bw: d.size2 ? d.size2[0] : (d.w || 0)
    readonly property real bh: d.size2 ? d.size2[1] : (d.h || 0)
    readonly property color ink: d.color ? Qt.color(d.color) : Theme.accent
    readonly property real pen: d.width || 4
    property real progress: Motion.reduced ? 1 : 0

    NumberAnimation on progress {
        running: !Motion.reduced && root.visible
        from: 0; to: 1; duration: Motion.slow; easing.type: Motion.enter
    }
    Timer {
        running: !!root.d.seconds && root.d.seconds > 0 && root.visible
        interval: Math.round((root.d.seconds || 0) * 1000)
        onTriggered: root.expired(root.d.id || "")
    }

    function _path() {
        var k = kind
        if ((k === "line" || k === "arrow") && hasTo) {
            var tx = ax + (bx - ax) * progress, ty = ay + (by - ay) * progress
            var p = "M " + ax + " " + ay + " L " + tx + " " + ty
            if (k === "arrow" && progress >= 1) {
                var ang = Math.atan2(by - ay, bx - ax), L = 14 + pen * 3
                for (var s = -1; s <= 1; s += 2)
                    p += " M " + bx + " " + by + " L " + (bx - L * Math.cos(ang + s * 0.5)) + " " + (by - L * Math.sin(ang + s * 0.5))
            }
            return p
        }
        if (k === "circle") {
            var r = (d.r || 40) * progress
            return "M " + (ax - r) + " " + ay + " A " + r + " " + r + " 0 1 0 " + (ax + r) + " " + ay + " A " + r + " " + r + " 0 1 0 " + (ax - r) + " " + ay
        }
        if (k === "box")
            return "M " + ax + " " + ay + " h " + (bw * progress) + " v " + (bh * progress) + " h " + (-bw * progress) + " Z"
        return ""
    }

    // soft keyline underneath so a stroke reads on any backdrop
    Shape {
        anchors.fill: parent
        visible: root.kind !== "text" && root.kind !== ""
        antialiasing: true
        ShapePath {
            strokeColor: Theme.tint(Theme.surfaceBase, 0.65)
            strokeWidth: root.pen + 3
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
            PathSvg { path: root._path() }
        }
        ShapePath {
            strokeColor: root.ink
            strokeWidth: root.pen
            fillColor: root.kind === "box" && root.d.fill ? Theme.tint(root.ink, 0.22) : "transparent"
            capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
            PathSvg { path: root._path() }
        }
    }

    // text, or the label on an arrow / line
    CaptionPill {
        id: tag
        readonly property bool onText: root.kind === "text"
        visible: (onText || ((root.kind === "arrow" || root.kind === "line") && !!root.d.text)) && !!root.d.text
        text: root.d.text || ""
        maxTextWidth: Math.max(120, Math.min(420, root.bounds.width - 40))
        maxLines: onText ? 4 : 2
        opacity: root.progress
        readonly property real wantX: onText ? (root.d.align === "left" ? root.ax : root.ax - width / 2) : root.ax - width / 2
        // arrow/line label goes on the side of the start point away from the stroke so it never sits on it
        readonly property bool below: root.by < root.ay
        readonly property real wantY: onText ? root.ay - height / 2 : (below ? root.ay + 10 : root.ay - height - 10)
        x: Math.max(4, Math.min(Math.max(4, root.bounds.width - width - 4), wantX))
        y: Math.max(4, Math.min(Math.max(4, root.bounds.height - height - 4), wantY))
    }
}
