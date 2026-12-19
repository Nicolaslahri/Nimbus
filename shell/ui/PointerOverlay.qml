import QtQuick
import "."
import "PointerOverlay"

// Click-through screen overlay, one instance per monitor, filling it. Four layers, back to front:
//   1. draws    daemon "draw" events (text, arrow, circle, box, line), expiring by `seconds`
//   2. marks    numbered element marks for voice click ("click 12")
//   3. guide    the cursor guide: one accent arrow + caption pill
//   4. edge     2 px accent screen-edge border while Nimbus controls input
//
// Host wiring (see ui.send):
//   shapes   <- every "draw" event (append {shape,...}; {do:"clear"} or an empty list clears)
//   guide    <- {x,y,caption,label?} or null            marks <- [{n,rect:{x,y,w,h}|[x,y,w,h],label}]
//   controlling <- TakeOverControl.controlling           snap  <- "snap" event: {x,y,w,h} region or true
//   cleared()    -> {cmd:"draw_cleared"}                 markPick(n) -> voice click resolver
// Click-through: this item has no input handlers. The HOST must also empty the window input region:
//   Quickshell PanelWindow { mask: Region {} }, layer "nimbus-pointer", KeyboardFocus None, exclusiveZone -1
//   Windows: WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE (Qt.WindowTransparentForInput)
// `active` is false when nothing is drawn, so the host can hide the window.
// A11y: whole overlay is ignored by AT; a guide or focused mark is announced "Pointing at <label>" through Announcer.
Item {
    id: root
    property var shapes: []
    property var guide: null
    property var marks: []
    property bool controlling: false
    property var snap: null
    property int focusMark: -1                 // mark being asked about (emphasised, label shown)

    signal cleared()
    signal markPick(int n)

    implicitWidth: 1280
    implicitHeight: 720
    readonly property size bounds: Qt.size(width, height)
    readonly property rect inputRegion: Qt.rect(0, 0, 0, 0)
    readonly property bool clickThrough: true
    readonly property bool hasGuide: guide !== null && guide !== undefined && guide.x !== undefined
    readonly property var visibleShapes: (shapes || []).filter(function (s) { return s && !dismissed[s.id || ""] })
    readonly property var markList: marks || []
    readonly property bool active: hasGuide || markList.length > 0 || visibleShapes.length > 0 || controlling || snapShow
    property var dismissed: ({})
    visible: active
    Accessible.ignored: true

    // ---- API for host / voice resolver ----
    function pick(n) {
        for (var i = 0; i < markList.length; i++)
            if (markList[i].n === n) {
                live.announce(qsTr("Clicking %1").arg(markList[i].label || n), false)
                markPick(n)
                return true
            }
        return false
    }
    function dismiss(id) {
        var d = Object.assign({}, dismissed); d[id] = true; dismissed = d
        if (visibleShapes.length === 0) cleared()
    }
    function clear() { dismissed = ({}); shapes = []; cleared() }

    onShapesChanged: dismissed = ({})

    Announcer { id: live }
    readonly property string guideLabel: hasGuide ? (guide.label || guide.caption || "") : ""
    onGuideLabelChanged: if (guideLabel !== "") live.announce(qsTr("Pointing at %1").arg(guideLabel), false)
    onFocusMarkChanged: {
        for (var i = 0; i < markList.length; i++)
            if (markList[i].n === focusMark) { live.announce(qsTr("Pointing at %1").arg(markList[i].label || focusMark), false); return }
    }

    // ---- snap flash ----
    property bool snapShow: false
    onSnapChanged: if (snap) { snapShow = true; snapTimer.restart() }
    Timer { id: snapTimer; interval: 700; onTriggered: root.snapShow = false }

    function _rect(r) {
        if (!r) return Qt.rect(0, 0, 0, 0)
        return r.length !== undefined ? Qt.rect(r[0], r[1], r[2], r[3]) : Qt.rect(r.x, r.y, r.w !== undefined ? r.w : r.width, r.h !== undefined ? r.h : r.height)
    }

    // 1. draws
    Repeater {
        model: root.visibleShapes
        DrawShape {
            required property var modelData
            d: modelData
            bounds: root.bounds
            onExpired: function (id) { root.dismiss(id) }
        }
    }

    // 2. marks
    Repeater {
        model: root.markList
        MarkBadge {
            required property var modelData
            n: modelData.n
            label: modelData.label || ""
            box: root._rect(modelData.rect)
            bounds: root.bounds
            emphasized: root.focusMark === modelData.n
            dimmed: root.focusMark >= 0 && root.focusMark !== modelData.n
        }
    }

    // snap region
    Rectangle {
        visible: opacity > 0
        opacity: root.snapShow ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Motion.slow } }
        readonly property rect r: root.snap && typeof root.snap === "object" ? root._rect(root.snap) : Qt.rect(8, 8, root.width - 16, root.height - 16)
        x: r.x; y: r.y; width: r.width; height: r.height
        color: Theme.tint(Theme.accent, 0.08)
        radius: Theme.r.sm
        border.width: 2
        border.color: Theme.accent
    }

    // 3. guide
    Item {
        id: g
        visible: root.hasGuide
        readonly property real tx: root.hasGuide ? Math.max(0, Math.min(root.width, root.guide.x)) : 0
        readonly property real ty: root.hasGuide ? Math.max(0, Math.min(root.height, root.guide.y)) : 0
        x: tx; y: ty
        Behavior on x { enabled: g.visible; NumberAnimation { duration: Motion.deliberate; easing.type: Motion.enter } }
        Behavior on y { enabled: g.visible; NumberAnimation { duration: Motion.deliberate; easing.type: Motion.enter } }
        GuideArrow { }
        CaptionPill {
            visible: root.hasGuide && !!root.guide.caption
            text: root.hasGuide ? (root.guide.caption || "") : ""
            readonly property bool flipX: g.tx + 30 + width > root.width - 8
            readonly property bool flipY: g.ty + 34 + height > root.height - 8
            x: flipX ? -width - 18 : 30
            y: flipY ? -height - 14 : 34
        }
    }

    // 4. take-over edge: accent line with a thin dark keyline inside so it reads on any wallpaper
    Rectangle {
        anchors.fill: parent
        visible: opacity > 0
        opacity: root.controlling ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Motion.base } }
        color: "transparent"
        border.width: 2
        border.color: Theme.accent
        Rectangle {
            anchors.fill: parent; anchors.margins: 2
            color: "transparent"
            border.width: 1
            border.color: Theme.hc ? Theme.accent : Theme.tint(Theme.surfaceBase, 0.55)
        }
    }

    // preview/test only: render_qml.py supplies `fixture`; absent in the real shell
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }
}
