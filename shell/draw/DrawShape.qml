import QtQuick
import QtQuick.Shapes
import "DrawMap.js" as DM

// One drawing: renders the primitives drawing/layout.py computed (paths, cards, text, discs, dim, images).
// Geometry arrives in absolute layout points; DrawMap maps it to this window. Shared by the Linux shell and Windows.
Item {
    id: root
    required property var d          // payload from DrawEngine.payload()
    required property var mon        // { x, y, w, h, dpr } of the monitor this window covers
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    signal action(var o)             // {cmd:"draw_step", group, dir} from the step chip

    anchors.fill: parent
    readonly property string anim: reduced ? "none" : (d.animate || "fade")
    readonly property var prims: d.prims || []
    // the longest stroke sets how long the draw-on takes; heads and cards wait for it
    readonly property real longest: { let m = 0; for (const p of prims) if (p.role === "stroke") m = Math.max(m, p.len || 0); return m }
    readonly property int drawTotal: anim === "draw" && longest > 0 ? DrawTokens.drawMs(longest) : 0
    property bool leaving: false
    opacity: leaving ? 0 : 1
    Behavior on opacity { NumberAnimation { duration: DrawTokens.fadeMs; easing.type: Easing.OutCubic } }
    function fadeOut() { leaving = true }

    function fam(f) { return f === "mono" ? root.mono : f === "serif" ? "serif" : f === "hand" ? DrawTokens.handFont : root.family }
    function sz(v) { return DM.size(root.mon, v) }

    Repeater {
        model: root.prims
        delegate: Loader {
            required property var modelData
            sourceComponent: modelData.k === "path" ? pathC : modelData.k === "rect" ? rectC : modelData.k === "text" ? textC
                : modelData.k === "disc" ? discC : modelData.k === "dim" ? dimC : modelData.k === "image" ? imageC
                : modelData.k === "pulse" ? pulseC : null
        }
    }

    // ---- stroked path with a dark casing, drawn on with a dash offset (casing and stroke are two Shapes: the
    // curve renderer ignores the dash of a ShapePath that is not the last in its Shape)
    Component {
        id: pathC
        Item {
            id: pw
            width: root.width; height: root.height
            readonly property var p: modelData
            readonly property bool stroke: p.role === "stroke"
            readonly property real w: root.sz(p.w || 4)
            readonly property real cw: w + DrawTokens.casingWidth * 2
            readonly property real pat: Math.max(1, (p.len || 1) / Math.max(w, 1)) + 1     // dash units are stroke widths
            readonly property real patC: Math.max(1, (p.len || 1) / Math.max(cw, 1)) + 1
            readonly property real patG: Math.max(1, (p.len || 1) / Math.max(cw + root.sz(8), 1)) + 1
            readonly property string svg: DM.path(root.mon, p.d)
            property real prog: stroke && root.anim === "draw" ? 0 : 1
            opacity: stroke || root.anim === "none" ? 1 : 0
            NumberAnimation on prog {
                running: pw.stroke && root.anim === "draw"
                from: 0; to: 1; duration: DrawTokens.drawMs(pw.p.len || 0); easing.type: Easing.OutCubic
            }
            SequentialAnimation on opacity {
                running: !pw.stroke && root.anim !== "none"
                PauseAnimation { duration: root.drawTotal }
                NumberAnimation { to: 1; duration: DrawTokens.popMs; easing.type: Easing.OutCubic }
            }
            Shape {   // soft outer glow: the stroke's own colour, wide and faint, so it shows on light and dark
                anchors.fill: parent
                visible: pw.stroke
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    readonly property color glowCol: DrawTokens.color(pw.p.c)
                    strokeColor: Qt.rgba(glowCol.r, glowCol.g, glowCol.b, 0.30)
                    strokeWidth: pw.cw + root.sz(8)
                    fillColor: "transparent"
                    capStyle: pw.p.cap === "round" ? ShapePath.RoundCap : ShapePath.FlatCap
                    joinStyle: ShapePath.RoundJoin
                    strokeStyle: pw.prog >= 1 ? ShapePath.SolidLine : ShapePath.DashLine
                    dashPattern: [pw.patG, pw.patG]
                    dashOffset: (1 - pw.prog) * pw.patG
                    PathSvg { path: pw.svg }
                }
            }
            Shape {   // casing: keeps the stroke readable on any background
                anchors.fill: parent
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    strokeColor: DrawTokens.casing
                    strokeWidth: pw.cw
                    fillColor: "transparent"
                    capStyle: pw.p.cap === "round" ? ShapePath.RoundCap : ShapePath.FlatCap
                    joinStyle: ShapePath.RoundJoin
                    strokeStyle: pw.prog >= 1 ? ShapePath.SolidLine : ShapePath.DashLine
                    dashPattern: [pw.patC, pw.patC]
                    dashOffset: (1 - pw.prog) * pw.patC
                    PathSvg { path: pw.svg }
                }
            }
            Shape {
                anchors.fill: parent
                preferredRendererType: Shape.CurveRenderer
                ShapePath {
                    strokeColor: DrawTokens.color(pw.p.c)
                    strokeWidth: pw.w
                    fillColor: "transparent"
                    capStyle: pw.p.cap === "round" ? ShapePath.RoundCap : ShapePath.FlatCap
                    joinStyle: ShapePath.RoundJoin
                    strokeStyle: pw.prog >= 1 ? ShapePath.SolidLine : ShapePath.DashLine
                    dashPattern: [pw.pat, pw.pat]
                    dashOffset: (1 - pw.prog) * pw.pat
                    PathSvg { path: pw.svg }
                }
            }
        }
    }

    // ---- cards, fills, highlight sweep
    Component {
        id: rectC
        Item {
            id: ri
            readonly property var p: modelData
            readonly property var r: DM.rect(root.mon, [p.x, p.y, p.w, p.h])
            readonly property bool card: p.role === "card"
            readonly property bool wipe: p.role === "wipe"
            readonly property real a: p.alpha === undefined ? 1 : p.alpha
            x: r.x; y: r.y; width: r.width; height: r.height
            opacity: root.anim === "none" ? 1 : 0
            scale: card && root.anim !== "none" ? DrawTokens.popFrom : 1
            SequentialAnimation {
                running: root.anim !== "none"
                PauseAnimation { duration: ri.card ? Math.round(root.drawTotal * 0.6) : 0 }
                ParallelAnimation {
                    NumberAnimation { target: ri; property: "opacity"; to: 1; duration: DrawTokens.cardMs; easing.type: Easing.OutCubic }
                    NumberAnimation { target: ri; property: "scale"; to: 1; duration: DrawTokens.cardMs; easing.type: Easing.OutCubic }
                }
            }
            Rectangle {
                id: body
                width: ri.wipe && root.anim !== "none" ? 0 : parent.width; height: parent.height
                radius: root.sz(ri.p.r || 0)
                color: ri.card ? DrawTokens.color(ri.p.c) : Qt.alpha(DrawTokens.color(ri.p.c), ri.a)
                border.width: ri.card ? 1 : 0
                border.color: ri.card ? Qt.alpha(DrawTokens.color(ri.p.border || "hairline"), 0.5) : "transparent"
                NumberAnimation on width {
                    running: ri.wipe && root.anim !== "none"
                    from: 0; to: ri.width; duration: 320; easing.type: Easing.OutCubic
                }
            }
        }
    }

    Component {
        id: textC
        Item {
            id: ti
            readonly property var p: modelData
            readonly property var r: DM.rect(root.mon, [p.x, p.y, p.w, p.h])
            x: r.x; y: r.y; width: r.width; height: r.height
            opacity: root.anim === "none" ? 1 : 0
            SequentialAnimation {
                running: root.anim !== "none"
                PauseAnimation { duration: ti.p.outline ? 0 : Math.round(root.drawTotal * 0.6) }
                NumberAnimation { target: ti; property: "opacity"; to: 1; duration: DrawTokens.cardMs; easing.type: Easing.OutCubic }
            }
            Text {
                anchors.fill: parent
                text: ti.p.text; textFormat: Text.PlainText
                wrapMode: (ti.p.lines || 1) > 1 ? Text.Wrap : Text.NoWrap
                fontSizeMode: (ti.p.lines || 1) > 1 ? Text.FixedSize : Text.HorizontalFit; minimumPixelSize: 8   // a wider fallback font shrinks instead of wrapping
                horizontalAlignment: ti.p.align === "left" ? Text.AlignLeft : Text.AlignHCenter
                font.family: root.fam(ti.p.font)
                font.pixelSize: Math.max(8, root.sz(ti.p.size || 18))
                font.weight: ti.p.bold ? Font.Bold : Font.Medium
                color: DrawTokens.color(ti.p.c, "ink")
                style: ti.p.outline ? Text.Outline : Text.Normal
                styleColor: DrawTokens.glass
            }
        }
    }

    Component {
        id: discC
        Item {
            id: di
            readonly property var p: modelData
            readonly property var c: DM.local(root.mon, p.x, p.y)
            readonly property real rad: root.sz(p.r)
            x: c.x - rad; y: c.y - rad; width: rad * 2; height: rad * 2
            opacity: root.anim === "none" ? 1 : 0
            scale: root.anim === "none" ? 1 : DrawTokens.popFrom
            SequentialAnimation {
                running: root.anim !== "none"
                PauseAnimation { duration: Math.round(root.drawTotal * 0.9) }
                ParallelAnimation {
                    NumberAnimation { target: di; property: "opacity"; to: 1; duration: DrawTokens.popMs; easing.type: Easing.OutCubic }
                    NumberAnimation { target: di; property: "scale"; to: 1; duration: DrawTokens.popMs; easing.type: Easing.OutCubic }
                }
            }
            Rectangle {
                anchors.fill: parent; radius: width / 2
                color: DrawTokens.color(di.p.c)
                border.width: DrawTokens.casingWidth; border.color: DrawTokens.casing
            }
            Text {
                anchors.centerIn: parent; visible: !!di.p.text
                text: di.p.text; font.family: root.family; font.weight: Font.Bold
                font.pixelSize: di.rad * 1.15
                color: DrawTokens.color(di.p.tc || "glass")
            }
        }
    }

    // ---- spotlight: dim everything but the target. Never has a hit region.
    Component {
        id: dimC
        Shape {
            id: dm
            width: root.width; height: root.height
            preferredRendererType: Shape.CurveRenderer
            readonly property var p: modelData
            readonly property color base: DrawTokens.color(p.c)
            opacity: root.anim === "none" ? 1 : 0
            NumberAnimation on opacity { running: root.anim !== "none"; from: 0; to: 1; duration: DrawTokens.cardMs; easing.type: Easing.OutCubic }
            ShapePath {
                fillRule: ShapePath.OddEvenFill
                fillColor: dm.base   // the token's own alpha (60%): the page below stays readable
                strokeColor: "transparent"
                PathSvg { path: DM.path(root.mon, dm.p.d) }
            }
        }
    }

    Component {
        id: imageC
        Image {
            readonly property var p: modelData
            readonly property var r: DM.rect(root.mon, [p.x, p.y, p.w, p.h])
            x: r.x; y: r.y; width: r.width; height: r.height
            source: p.src; smooth: false; cache: false
        }
    }

    // ---- "find it" pulse: one ring that swells and fades, then settles
    Component {
        id: pulseC
        Rectangle {
            id: pu
            readonly property var p: modelData
            readonly property var c: DM.local(root.mon, p.x, p.y)
            x: c.x - root.sz(p.rx); y: c.y - root.sz(p.ry); width: root.sz(p.rx) * 2; height: root.sz(p.ry) * 2
            radius: Math.min(width, height) / 2
            color: "transparent"; border.width: 2; border.color: DrawTokens.color(p.c)
            opacity: 0
            SequentialAnimation {
                running: root.anim !== "none"
                PauseAnimation { duration: root.drawTotal }
                ParallelAnimation {
                    NumberAnimation { target: pu; property: "opacity"; from: 0.8; to: 0; duration: 700; easing.type: Easing.OutCubic }
                    NumberAnimation { target: pu; property: "scale"; from: 1; to: 1.5; duration: 700; easing.type: Easing.OutCubic }
                }
            }
        }
    }

    // ---- tutorial step chip: "2 / 5   Back   Next"
    Loader {
        active: !!root.d.chip && root.d.chip.x !== undefined
        sourceComponent: StepChip {
            chip: root.d.chip; family: root.family
            pos: DM.local(root.mon, root.d.chip.x, root.d.chip.y)
            onAction: (o) => root.action(o)
        }
    }
}
