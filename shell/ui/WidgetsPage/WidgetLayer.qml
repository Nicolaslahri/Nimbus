pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// The pinned desktop layer: enabled widgets and pinned sticky notes at their positions on a transparent surface.
// Host: a full-screen layer-shell / frameless window with a transparent background. Everything outside the
// rectangles in `maskRects` must be click-through (set the window input region from maskRects).
//
// Keyboard (a frame focused): arrows move 10 px, Shift = 50 px, Alt+arrows resize, Esc leaves.
// Pointer: drag a body to move, drag the corner grip to resize.
Item {
    id: lyr
    property var widgets: []                 // [{id,type,enabled,pos:{x,y},size:{w,h},config}]
    property var stickies: []                // [{id,text,tint,checklist,pinned,pos?,size?}]
    property bool interactive: true
    property bool arrange: false             // keyboard arrange mode: outlines and grips always visible
    property Component bodyDelegate: null    // optional host QML for the widget body; gets `widget`
    readonly property var maskRects: _mask
    property var _mask: []
    property var live: ({})                  // optimistic geometry until the daemon echoes back
    readonly property int minW: 100
    readonly property int minH: 60
    readonly property int noteW: 240
    property string announceText: ""

    signal move(string id, var pos)
    signal resize(string id, var size)
    signal sticky(var op)
    signal editSticky(string id)
    signal leave()

    Tints { id: tints }
    onWidgetsChanged: live = ({})
    onStickiesChanged: live = ({})

    function focusFirst() {
        if (wrep.count > 0) wrep.itemAt(0).forceActiveFocus(Qt.TabFocusReason)
        else if (srep.count > 0) srep.itemAt(0).forceActiveFocus(Qt.TabFocusReason)
    }
    function _geo(id, base) {
        var l = live[id]
        return l ? { x: l.x !== undefined ? l.x : base.x, y: l.y !== undefined ? l.y : base.y,
                     w: l.w !== undefined ? l.w : base.w, h: l.h !== undefined ? l.h : base.h } : base
    }
    function _patch(id, p) {
        var n = {}
        for (var k in live) n[k] = live[k]
        var o = n[id] || {}
        for (var q in p) o[q] = p[q]
        n[id] = o
        live = n
    }
    function capFont(strike) { var f = Type.font("caption"); f.strikeout = strike; return f }
    function recompute() { maskTimer.restart() }
    Timer {
        id: maskTimer
        interval: 16
        onTriggered: {
            var r = []
            for (var i = 0; i < wrep.count; ++i) { var a = wrep.itemAt(i); if (a && a.visible) r.push({ x: a.x, y: a.y, width: a.width, height: a.height }) }
            for (var j = 0; j < srep.count; ++j) { var b = srep.itemAt(j); if (b && b.visible) r.push({ x: b.x, y: b.y, width: b.width, height: b.height }) }
            lyr._mask = r
        }
    }

    // ------------------------------------------------ widgets
    Repeater {
        id: wrep
        model: lyr.widgets
        delegate: Rectangle {
            id: wf
            required property var modelData
            required property int index
            readonly property var g: lyr._geo(modelData.id, { x: modelData.pos ? modelData.pos.x : 60, y: modelData.pos ? modelData.pos.y : 60,
                w: modelData.size ? modelData.size.w : 260, h: modelData.size ? modelData.size.h : 140 })
            readonly property string title: modelData.name || modelData.type
            visible: !!modelData.enabled
            x: g.x; y: g.y
            width: Math.max(lyr.minW, g.w); height: Math.max(lyr.minH, g.h)
            onXChanged: lyr.recompute(); onYChanged: lyr.recompute(); onWidthChanged: lyr.recompute(); onHeightChanged: lyr.recompute()
            onVisibleChanged: lyr.recompute()
            radius: Theme.r.lg
            color: Theme.surface
            border.width: 1
            border.color: wf.activeFocus || lyr.arrange ? Theme.focusRing : Theme.stroke
            activeFocusOnTab: lyr.interactive
            Accessible.role: Accessible.Pane
            Accessible.name: qsTr("%1 widget").arg(title)
            Accessible.description: qsTr("Arrow keys move it, Alt and arrow keys resize it")

            Loader {
                anchors.fill: parent; anchors.margins: Theme.sp.lg
                sourceComponent: lyr.bodyDelegate ? lyr.bodyDelegate : plain
                property var widget: wf.modelData
            }
            Component {
                id: plain
                WidgetPreview { type: wf.modelData.type || ""; color: "transparent"; border.width: 0 }
            }
            Rectangle {   // focus outline for keyboard users
                anchors.fill: parent; anchors.margins: -(Theme.focusW + 2)
                visible: wf.activeFocus
                color: "transparent"; radius: parent.radius + Theme.focusW + 2
                border.width: Theme.focusW; border.color: Theme.focusRing
            }
            Item { // resize grip: two diagonal strokes
                id: grip
                visible: lyr.interactive && (wf.activeFocus || lyr.arrange || bodyHover.hovered)
                anchors { right: parent.right; bottom: parent.bottom; margins: 4 }
                width: 16; height: 16
                Rectangle { width: 12; height: 2; radius: 1; color: Theme.textFaint; rotation: -45; x: 2; y: 8 }
                Rectangle { width: 6; height: 2; radius: 1; color: Theme.textFaint; rotation: -45; x: 8; y: 10 }
                DragHandler {
                    id: rz
                    target: null
                    cursorShape: Qt.SizeFDiagCursor
                    property real w0: 0; property real h0: 0
                    onActiveChanged: {
                        if (active) { w0 = wf.width; h0 = wf.height }
                        else lyr.resize(wf.modelData.id, { w: Math.round(wf.width), h: Math.round(wf.height) })
                    }
                    onTranslationChanged: if (active) lyr._patch(wf.modelData.id, { w: Math.max(lyr.minW, Math.round(w0 + translation.x)), h: Math.max(lyr.minH, Math.round(h0 + translation.y)) })
                }
            }
            HoverHandler { id: bodyHover }
            DragHandler {
                id: mv
                enabled: lyr.interactive && !rz.active
                target: null
                property real x0: 0; property real y0: 0
                onActiveChanged: {
                    if (active) { x0 = wf.x; y0 = wf.y; wf.forceActiveFocus(Qt.MouseFocusReason) }
                    else lyr.move(wf.modelData.id, { x: Math.round(wf.x), y: Math.round(wf.y) })
                }
                onTranslationChanged: if (active) lyr._patch(wf.modelData.id, { x: Math.round(x0 + translation.x), y: Math.round(y0 + translation.y) })
            }
            Keys.onPressed: function (e) {
                var dx = 0, dy = 0
                if (e.key === Qt.Key_Left) dx = -1; else if (e.key === Qt.Key_Right) dx = 1
                else if (e.key === Qt.Key_Up) dy = -1; else if (e.key === Qt.Key_Down) dy = 1
                else if (e.key === Qt.Key_Escape) { lyr.leave(); e.accepted = true; return }
                else return
                var step = (e.modifiers & Qt.ShiftModifier) ? 50 : 10
                if (e.modifiers & Qt.AltModifier) {
                    var w = Math.max(lyr.minW, Math.round(wf.width) + dx * step), h = Math.max(lyr.minH, Math.round(wf.height) + dy * step)
                    lyr._patch(wf.modelData.id, { w: w, h: h })
                    lyr.resize(wf.modelData.id, { w: w, h: h })
                    lyr.announceText = qsTr("%1, size %2 by %3").arg(wf.title).arg(w).arg(h)
                } else {
                    var nx = Math.round(wf.x) + dx * step, ny = Math.round(wf.y) + dy * step
                    lyr._patch(wf.modelData.id, { x: nx, y: ny })
                    lyr.move(wf.modelData.id, { x: nx, y: ny })
                    lyr.announceText = qsTr("%1, position %2, %3").arg(wf.title).arg(nx).arg(ny)
                }
                e.accepted = true
            }
        }
    }

    // ------------------------------------------------ pinned sticky notes
    Repeater {
        id: srep
        model: lyr.stickies.filter(function (n) { return n.pinned })
        delegate: Rectangle {
            id: sf
            required property var modelData
            required property int index
            readonly property var g: lyr._geo(modelData.id, { x: modelData.pos ? modelData.pos.x : lyr.width - lyr.noteW - 32,
                y: modelData.pos ? modelData.pos.y : 32 + index * 200, w: modelData.size ? modelData.size.w : lyr.noteW, h: modelData.size ? modelData.size.h : 148 })
            readonly property string head: (modelData.text || "").split("\n")[0]
            x: g.x; y: g.y; width: g.w; height: Math.min(184, Math.max(g.h, body.implicitHeight + Theme.sp.lg * 2))
            clip: true
            onXChanged: lyr.recompute(); onYChanged: lyr.recompute(); onWidthChanged: lyr.recompute(); onHeightChanged: lyr.recompute()
            radius: Theme.r.md
            color: tints.fill(modelData.tint || "neutral1")
            border.width: 1
            border.color: tints.edge(modelData.tint || "neutral1")
            activeFocusOnTab: lyr.interactive
            Accessible.role: Accessible.Pane
            Accessible.name: qsTr("Pinned note: %1").arg(head)
            Accessible.description: qsTr("Arrow keys move it, Enter edits it")
            Column {
                id: body
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.lg }
                spacing: Theme.sp.sm
                Label { width: parent.width; text: sf.modelData.text || ""; maximumLineCount: 5; elide: Text.ElideRight }
                Repeater {
                    model: sf.modelData.checklist || []
                    delegate: Row {
                        required property var modelData
                        spacing: Theme.sp.sm
                        Icon { name: modelData.done ? "check" : "radio_button_unchecked"; size: 16; color: modelData.done ? Theme.accentText : Theme.textDim }
                        Label { text: modelData.t; role: "caption"; dim: modelData.done; font: lyr.capFont(!!modelData.done); wrapMode: Text.NoWrap }
                    }
                }
            }
            Rectangle {
                anchors.fill: parent; anchors.margins: -(Theme.focusW + 2); visible: sf.activeFocus
                color: "transparent"; radius: parent.radius + Theme.focusW + 2
                border.width: Theme.focusW; border.color: Theme.focusRing
            }
            TapHandler { enabled: lyr.interactive; onDoubleTapped: lyr.editSticky(sf.modelData.id) }
            DragHandler {
                enabled: lyr.interactive
                target: null
                property real x0: 0; property real y0: 0
                onActiveChanged: {
                    if (active) { x0 = sf.x; y0 = sf.y; sf.forceActiveFocus(Qt.MouseFocusReason) }
                    else lyr.sticky({ op: "move", id: sf.modelData.id, pos: { x: Math.round(sf.x), y: Math.round(sf.y) } })
                }
                onTranslationChanged: if (active) lyr._patch(sf.modelData.id, { x: Math.round(x0 + translation.x), y: Math.round(y0 + translation.y) })
            }
            Keys.onPressed: function (e) {
                if (e.key === Qt.Key_Return || e.key === Qt.Key_Enter) { lyr.editSticky(sf.modelData.id); e.accepted = true; return }
                if (e.key === Qt.Key_Escape) { lyr.leave(); e.accepted = true; return }
                var dx = 0, dy = 0
                if (e.key === Qt.Key_Left) dx = -1; else if (e.key === Qt.Key_Right) dx = 1
                else if (e.key === Qt.Key_Up) dy = -1; else if (e.key === Qt.Key_Down) dy = 1
                else return
                var step = (e.modifiers & Qt.ShiftModifier) ? 50 : 10
                var nx = Math.round(sf.x) + dx * step, ny = Math.round(sf.y) + dy * step
                lyr._patch(sf.modelData.id, { x: nx, y: ny })
                lyr.sticky({ op: "move", id: sf.modelData.id, pos: { x: nx, y: ny } })
                lyr.announceText = qsTr("Note moved to %1, %2").arg(nx).arg(ny)
                e.accepted = true
            }
        }
    }

    Announcer { id: announcer }
    onAnnounceTextChanged: if (announceText !== "") announcer.announce(announceText, false)
}
