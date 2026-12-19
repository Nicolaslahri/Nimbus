import QtQuick
import QtQuick.Controls

// LoopPill - compact "what is running" pill for continuous loops.
//
// Fed by the core 'loops' event: `loops` is an array of
//   {id, name, kind, label, state, speed, elapsed_s, remaining_s, why, icon}
// Hidden when empty. One loop: icon, name, label, speed, time left, pause/resume
// and stop. Two or more: "N running" badge, stop-all, click to open a list.
//
// Standalone on purpose: only QtQuick + QtQuick.Controls, colours from `theme`
// (keys: glassHi, hairline, cyan, violet, ink, dim, danger, sans), so it loads
// unchanged in shell/shell.qml and windows/bar.qml. The parent places it; use
// `anchorsEdge` ("bottom" opens the list upward, "top" downward) and
// `alignment` ("center", "left", "right") for the in-item alignment.
//
// Keys: Esc stops the most recent loop, Space/Enter opens or closes the list,
// Tab moves between the buttons.
Item {
    id: root

    // ---- inputs ----------------------------------------------------------
    property var loops: []
    property var theme: ({})
    property string anchorsEdge: "bottom"
    property string alignment: "center"
    property bool expanded: false
    // Fill with sample loops (qml / qmlscene check); controls then act locally.
    property bool demo: false

    signal stopRequested(string id)
    signal pauseRequested(string id)
    signal resumeRequested(string id)
    signal stopAllRequested()

    // ---- theme with safe defaults ----------------------------------------
    function _t(key, fallback) {
        const v = theme ? theme[key] : undefined
        return v === undefined || v === null ? fallback : v
    }
    readonly property color cGlass: _t("glassHi", "#1b1d30")
    readonly property color cLine: _t("hairline", "#24ffffff")
    readonly property color cCyan: _t("cyan", "#83e4fa")
    readonly property color cViolet: _t("violet", "#bdaaff")
    readonly property color cInk: _t("ink", "#f5f5ff")
    readonly property color cDim: _t("dim", "#b0b4ce")
    readonly property color cDanger: _t("danger", "#ff899c")
    readonly property string fontSans: _t("sans", "sans-serif")

    // ---- data ------------------------------------------------------------
    property var _demoData: []
    readonly property var items: demo ? _demoData : (loops || [])
    readonly property int count: items.length
    readonly property bool multi: count > 1
    readonly property var first: count > 0 ? items[0] : null
    readonly property bool listOpen: multi && expanded
    readonly property bool shown: count > 0
    readonly property bool hasIcons: Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0
    readonly property real gap: 10

    onItemsChanged: if (count < 2) expanded = false

    function isPaused(l) { return !!l && l.state === "paused" }

    function iconFor(l) {
        if (l && l.icon) return l.icon
        const k = l ? l.kind : ""
        const m = { scroll: "swap_vert", skip_ads: "skip_next", click: "ads_click",
                    refresh: "refresh", watch: "visibility", keep_awake: "coffee",
                    hold_volume: "volume_up", readalong: "menu_book" }
        return m[k] || "repeat"
    }

    function clock(s) {
        s = Math.max(0, Math.round(s))
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60
        const two = n => (n < 10 ? "0" : "") + n
        return h > 0 ? h + ":" + two(m) + ":" + two(r) : m + ":" + two(r)
    }

    function timeText(l) {
        if (!l) return ""
        if (l.remaining_s !== undefined && l.remaining_s !== null && !isNaN(Number(l.remaining_s)))
            return clock(Number(l.remaining_s)) + " left"
        if (l.elapsed_s !== undefined && l.elapsed_s !== null && !isNaN(Number(l.elapsed_s)))
            return clock(Number(l.elapsed_s))
        return ""
    }

    function speedText(l) {
        if (!l || l.speed === undefined || l.speed === null || l.speed === "") return ""
        if (typeof l.speed !== "number") return String(l.speed)
        if (l.speed <= 0) return ""
        return (Math.round(l.speed * 100) / 100) + "x"
    }

    function detailText(l) {
        if (!l) return ""
        const parts = []
        if (isPaused(l)) parts.push(l.why ? "paused, " + l.why : "paused")
        else if (l.label) parts.push(l.label)
        const sp = speedText(l)
        if (sp !== "") parts.push(sp)
        const t = timeText(l)
        if (t !== "") parts.push(t)
        return parts.join("  ·  ")
    }

    // ---- actions (demo mutates its own copy) -----------------------------
    function _demoPatch(id, fn) {
        const out = []
        for (const l of _demoData) {
            if (l.id !== id) { out.push(l); continue }
            const r = fn(l)
            if (r) out.push(r)
        }
        _demoData = out
    }
    function doStop(id) {
        if (demo) _demoPatch(id, l => null)
        stopRequested(id)
    }
    function doToggle(l) {
        if (!l) return
        if (isPaused(l)) {
            if (demo) _demoPatch(l.id, x => Object.assign({}, x, { state: "running", why: "" }))
            resumeRequested(l.id)
        } else {
            if (demo) _demoPatch(l.id, x => Object.assign({}, x, { state: "paused", why: "" }))
            pauseRequested(l.id)
        }
    }
    function doStopAll() {
        if (demo) _demoData = []
        stopAllRequested()
    }
    function stopMostRecent() {
        if (count > 0) doStop(items[count - 1].id)
    }

    function _seedDemo() {
        _demoData = [
            { id: "a1", name: "Scroll", kind: "scroll", label: "Reading page", state: "running",
              speed: 0.7, elapsed_s: 95, remaining_s: 750, why: "", icon: "swap_vert" },
            { id: "b2", name: "Refresh", kind: "refresh", label: "Every 30 s", state: "running",
              speed: 0, elapsed_s: 640, remaining_s: 27000, why: "", icon: "refresh" },
            { id: "c3", name: "Skip ads", kind: "skip_ads", label: "YouTube", state: "paused",
              speed: 0, elapsed_s: 30, remaining_s: 3500, why: "you took the mouse", icon: "skip_next" }
        ]
    }
    onDemoChanged: if (demo) _seedDemo()
    Component.onCompleted: if (demo) _seedDemo()

    Timer {
        interval: 1000; repeat: true
        running: root.demo && root.shown && root.visible
        onTriggered: {
            const out = []
            for (const l of root._demoData) {
                const run = l.state !== "paused"
                const n = Object.assign({}, l)
                if (run) {
                    n.elapsed_s = (l.elapsed_s || 0) + 1
                    if (l.remaining_s !== undefined && l.remaining_s !== null)
                        n.remaining_s = Math.max(0, l.remaining_s - 1)
                }
                out.push(n)
            }
            root._demoData = out
        }
    }

    // ---- geometry --------------------------------------------------------
    readonly property bool upward: anchorsEdge === "bottom"
    implicitWidth: Math.max(pill.width, listCard.visible ? listCard.width : 0)
    implicitHeight: pill.height + (listCard.visible ? gap + listCard.height : 0)
    width: implicitWidth
    height: implicitHeight
    visible: opacity > 0.01
    opacity: shown ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: 150 } }
    Behavior on implicitHeight { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }

    activeFocusOnTab: true
    Accessible.role: Accessible.Pane
    Accessible.name: multi ? count + " tasks running" : (first ? (first.name || "Task") + " running" : "No tasks")
    Keys.onEscapePressed: event => { if (root.shown) { root.stopMostRecent(); event.accepted = true } }
    Keys.onSpacePressed: event => { if (root.multi) { root.expanded = !root.expanded; event.accepted = true } }
    Keys.onReturnPressed: event => { if (root.multi) { root.expanded = !root.expanded; event.accepted = true } }

    function _xFor(w) {
        return alignment === "left" ? 0 : alignment === "right" ? root.width - w : (root.width - w) / 2
    }

    // ---- round icon button ------------------------------------------------
    component RoundBtn: Rectangle {
        id: btn
        property string glyph: ""
        property string fallback: ""
        property color tone: root.cDim
        property string hint: ""
        signal clicked()
        width: 28; height: 28; radius: 14
        color: tap.pressed ? Qt.alpha(tone, 0.28) : hov.hovered ? Qt.alpha(tone, 0.2) : Qt.alpha(tone, 0.1)
        border.width: 1
        border.color: btn.activeFocus ? root.cInk : Qt.alpha(tone, 0.32)
        scale: tap.pressed ? 0.96 : 1
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: hint
        Accessible.onPressAction: btn.clicked()
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on scale { NumberAnimation { duration: 90 } }
        HoverHandler { id: hov; cursorShape: Qt.PointingHandCursor }
        TapHandler { id: tap; onTapped: btn.clicked() }
        Keys.onReturnPressed: event => { btn.clicked(); event.accepted = true }
        Keys.onSpacePressed: event => { btn.clicked(); event.accepted = true }
        Text {
            anchors.centerIn: parent
            text: root.hasIcons ? btn.glyph : btn.fallback
            font.family: root.hasIcons ? "Material Symbols Rounded" : root.fontSans
            font.pixelSize: root.hasIcons ? 18 : 12
            color: btn.tone
        }
        ToolTip.visible: hov.hovered && btn.hint !== ""
        ToolTip.delay: 550
        ToolTip.text: btn.hint
    }

    // ---- the pill ----------------------------------------------------------
    Rectangle {
        id: pill
        y: root.upward && listCard.visible ? listCard.height + root.gap : 0
        x: root._xFor(width)
        height: 44
        radius: 18
        readonly property color tint: root.multi ? root.cViolet : (root.isPaused(root.first) ? root.cDim : root.cCyan)
        width: Math.min(row.implicitWidth + 24, 560)
        color: Qt.tint("#161827", Qt.alpha(tint, pillHover.hovered && root.multi ? 0.13 : 0.06))
        border.width: 1
        border.color: root.activeFocus ? root.cInk : Qt.alpha(tint, root.listOpen ? 0.55 : 0.25)
        Behavior on width { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
        Behavior on y { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
        Behavior on color { ColorAnimation { duration: 160 } }
        Behavior on border.color { ColorAnimation { duration: 160 } }
        clip: true

        HoverHandler { id: pillHover }
        // Toggles the list, but never when the tap landed on a round button: both
        // handlers would fire and "Stop all" would also open or close the list.
        TapHandler {
            enabled: root.multi
            onTapped: eventPoint => {
                const c = row.childAt(eventPoint.position.x - row.x, eventPoint.position.y - row.y)
                if (c && c.hint !== undefined) return
                root.forceActiveFocus(); root.expanded = !root.expanded
            }
        }

        Row {
            id: row
            anchors.verticalCenter: parent.verticalCenter
            x: 12
            spacing: 9
            opacity: root.isPaused(root.first) && !root.multi ? 0.6 : 1
            Behavior on opacity { NumberAnimation { duration: 150 } }

            // leading icon
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text: root.hasIcons ? (root.multi ? "repeat" : root.iconFor(root.first)) : "↻"
                font.family: root.hasIcons ? "Material Symbols Rounded" : root.fontSans
                font.pixelSize: 19
                color: pill.tint
            }

            // single loop: name . label . speed . time
            Text {
                visible: !root.multi
                anchors.verticalCenter: parent.verticalCenter
                text: root.first ? (root.first.name || "Task") : ""
                width: Math.min(implicitWidth, 120); elide: Text.ElideRight
                font.family: root.fontSans; font.pixelSize: 15; font.weight: Font.DemiBold
                color: root.cInk
            }
            Text {
                visible: !root.multi && text !== ""
                anchors.verticalCenter: parent.verticalCenter
                text: root.detailText(root.first)
                width: Math.min(implicitWidth, 300); elide: Text.ElideRight
                font.family: root.fontSans; font.pixelSize: 13; font.features: { "tnum": 1 }
                color: root.cDim
            }

            // several loops: count badge
            Text {
                visible: root.multi
                anchors.verticalCenter: parent.verticalCenter
                text: root.count + " running"
                font.family: root.fontSans; font.pixelSize: 15; font.weight: Font.DemiBold
                color: root.cInk
            }
            Text {
                visible: root.multi
                anchors.verticalCenter: parent.verticalCenter
                text: root.hasIcons ? "expand_more" : "▾"
                font.family: root.hasIcons ? "Material Symbols Rounded" : root.fontSans
                font.pixelSize: 16
                color: root.cDim
                rotation: root.listOpen ? (root.upward ? 0 : 180) : (root.upward ? 180 : 0)
                Behavior on rotation { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
            }

            // controls
            RoundBtn {
                visible: !root.multi
                anchors.verticalCenter: parent.verticalCenter
                glyph: root.isPaused(root.first) ? "play_arrow" : "pause"
                fallback: root.isPaused(root.first) ? "▶" : "II"
                tone: root.cViolet
                hint: root.isPaused(root.first) ? "Resume" : "Pause"
                onClicked: root.doToggle(root.first)
            }
            RoundBtn {
                anchors.verticalCenter: parent.verticalCenter
                glyph: "stop"
                fallback: "■"
                tone: root.cDanger
                hint: root.multi ? "Stop all" : "Stop"
                onClicked: root.multi ? root.doStopAll() : root.doStop(root.first.id)
            }
        }
    }

    // ---- expanded list -----------------------------------------------------
    Rectangle {
        id: listCard
        visible: root.listOpen || opacity > 0.01
        opacity: root.listOpen ? 1 : 0
        width: Math.max(pill.width, 380)
        height: col.implicitHeight + 16
        x: root._xFor(width)
        y: root.upward ? 0 : pill.height + root.gap
        radius: 20
        color: root.cGlass
        border.width: 1
        border.color: root.cLine
        clip: true
        Behavior on opacity { NumberAnimation { duration: 150 } }

        Column {
            id: col
            x: 8; y: 8
            width: parent.width - 16
            spacing: 2

            Repeater {
                // Model is the count, not the data: a new snapshot every second must
                // update the rows in place, not rebuild them (a rebuild between press
                // and release swallows the click on Stop).
                model: root.count
                delegate: Rectangle {
                    id: item
                    required property int index
                    readonly property var d: root.items[index] || ({})
                    readonly property bool paused: root.isPaused(d)
                    width: col.width
                    height: 44
                    radius: 14
                    color: rowHover.hovered ? "#19ffffff" : "transparent"
                    Behavior on color { ColorAnimation { duration: 120 } }
                    HoverHandler { id: rowHover }

                    Row {
                        anchors.verticalCenter: parent.verticalCenter
                        x: 10
                        spacing: 10
                        opacity: item.paused ? 0.55 : 1
                        Behavior on opacity { NumberAnimation { duration: 150 } }

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            width: 20
                            horizontalAlignment: Text.AlignHCenter
                            text: root.hasIcons ? root.iconFor(item.d) : "↻"
                            font.family: root.hasIcons ? "Material Symbols Rounded" : root.fontSans
                            font.pixelSize: 18
                            color: item.paused ? root.cDim : root.cCyan
                        }
                        Column {
                            anchors.verticalCenter: parent.verticalCenter
                            width: item.width - 10 - 20 - 10 - 10 - 28 - 6 - 28 - 10 - 10
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: item.d.name || "Task"
                                font.family: root.fontSans; font.pixelSize: 14; font.weight: Font.Medium
                                color: root.cInk
                            }
                            Text {
                                width: parent.width; elide: Text.ElideRight
                                text: root.detailText(item.d)
                                font.family: root.fontSans; font.pixelSize: 12; font.features: { "tnum": 1 }
                                color: root.cDim
                            }
                        }
                    }

                    Row {
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.right: parent.right
                        anchors.rightMargin: 10
                        spacing: 6
                        RoundBtn {
                            glyph: item.paused ? "play_arrow" : "pause"
                            fallback: item.paused ? "▶" : "II"
                            tone: root.cViolet
                            hint: item.paused ? "Resume " + (item.d.name || "") : "Pause " + (item.d.name || "")
                            onClicked: root.doToggle(item.d)
                        }
                        RoundBtn {
                            glyph: "stop"
                            fallback: "■"
                            tone: root.cDanger
                            hint: "Stop " + (item.d.name || "")
                            onClicked: root.doStop(item.d.id)
                        }
                    }
                }
            }
        }
    }
}
