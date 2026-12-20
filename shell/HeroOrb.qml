// HeroOrb: the one big orb. No pill, no ring, no disc: the arc animation is the object, bloom fading to nothing.
//
//   HeroOrb {
//       ui: root; arc: arc                       // shell root + ArcController
//       orbSize: root.orbSize                    // logical px, 80..160 (112 default)
//       expanded: root.expanded                  // true: fly into `avatarSlot` (the command bar's 50 px avatar square)
//       avatarSlot: bar.avatarSlot
//       cardsDown: panel.down                    // caption goes on the side away from the card stack
//       onClicked: root.expanded ? root.talkDown() : root.toggle()
//       onStopRequested: root.stop()
//       onDragMoved: (cx, cy) => ...             // live orb centre in window coordinates; draw the orb there (the window itself never moves mid-drag)
//       onDragReleased: (cx, cy) => ...          // final orb centre in window coordinates (also fired when the grab is cancelled); add the window origin
//       onResetRequested: { root.orbCX = -1; root.orbCY = -1; saveSettings() }
//   }
//
// The item itself is the orb's home rect (orbSize square). Everything else (glow canvas, caption, stop chip) overflows it,
// so place it in a window that leaves room around it. Masks: `hit` (ellipse, diameter 0.92 * orbSize * scale),
// `stopChip` (size 0 while hidden) and `caption` (size 0 while empty) are plain Items to feed a Region/QRegion.
//
// States
//   idle/working: the orb alone; hover = scale 1.04 + bloom +8 %; press = scale 0.96; busy/listening hover shows a stop chip.
//   expanded: the same canvas flies (340 ms OutQuint) to `avatarSlot` and shrinks to its size; collapse 300 ms OutCubic.
//   ghost: true makes a decoration copy (drag ghost): no mouse, no caption, no chip.
import QtQuick
import "arc"
import "HeroLogic.js" as HL

Item {
    id: root

    required property var ui
    required property var arc
    property real orbSize: 112
    property bool expanded: false
    property Item avatarSlot: null
    property bool stay: false                  // true: the orb keeps its place and size while the bar is open (the bar grows out of it)
    property bool ghost: false
    property bool cardsDown: false             // true: cards stack below the orb, so the caption sits above it
    property real glow: 1.0                    // 0..1 bloom intensity
    property real shade: (ui && ui.orbShade !== undefined) ? ui.orbShade : 0.4   // faint dark vignette, 0..1 (adaptive input)
    readonly property bool brightBack: shade > 0.45      // a bright wallpaper behind: the caption turns to dark ink with a pale halo
    property int idleFps: 60
    // offline rendering (tools and tests): software canvas, fixed time step, no vsync clock
    property bool forceImage: false
    property real fixedDt: 0
    property bool paused: false

    readonly property Item hit: hitItem
    readonly property Item stopChip: chipItem
    readonly property Item caption: capItem
    readonly property real radius: orbSize / 2
    readonly property bool hovered: orbHover || chipHover
    readonly property bool dragging: mouse.dragging
    readonly property point dragCenter: mouse.dragCenter     // where the orb would land, window coordinates
    readonly property real fly: _fly                          // 0 home .. 1 in the avatar slot
    readonly property real visualScale: 1 + (slotScale - 1) * _fly
    readonly property var result: !expanded && HL.dialVisible(ui, arc, ui.card) ? ui.card : null
    readonly property bool working: !!(ui && (ui.busy || ui.listening))

    signal clicked()
    signal dragStarted()
    signal dragMoved(real cx, real cy)          // where the orb centre is now (grab offset kept), window coordinates, while dragging
    signal dragReleased(real cx, real cy)       // new orb centre in window coordinates
    signal resetRequested()                      // right-click: back to the default spot
    signal stopRequested()

    width: orbSize; height: orbSize
    implicitWidth: orbSize; implicitHeight: orbSize
    focus: false
    activeFocusOnTab: false

    // ---------------------------------------------------------------- flight to the avatar slot
    property real _fly: expanded && !stay ? 1 : 0
    property point slotPt: Qt.point(width / 2, height / 2)
    readonly property real slotScale: (avatarSlot && avatarSlot.width > 0) ? avatarSlot.width / orbSize : 0.45
    readonly property bool reduced: !!(ui && ui.reducedMotion)
    Behavior on _fly {
        enabled: !root.reduced
        NumberAnimation { duration: root.expanded ? 340 : 300; easing.type: root.expanded ? Easing.OutQuint : Easing.OutCubic }
    }
    function syncSlot() {
        if (!avatarSlot) { slotPt = Qt.point(width / 2, height / 2); return }
        const p = avatarSlot.mapToItem(root, avatarSlot.width / 2, avatarSlot.height / 2)
        if (Math.abs(p.x - slotPt.x) > 0.01 || Math.abs(p.y - slotPt.y) > 0.01) slotPt = p
    }
    onExpandedChanged: {
        settling = true; settleTimer.restart()
        syncSlot()
        if (reduced) xfade.restart()
        if (expanded) { orbHover = false; chipHover = false }
        refresh()
    }
    onAvatarSlotChanged: syncSlot()
    // the bar is still settling (arrive scale) while the orb lands: follow the slot every frame, only then
    // Every frame only while the orb is flying or the bar is still settling (about 0.6 s). A FrameAnimation that keeps
    // running ticks at the display rate (240 Hz on some panels) and keeps the whole window repainting; once the bar has
    // settled a slow timer is enough to follow the slot.
    property bool settling: false
    Timer { id: settleTimer; interval: 700; onTriggered: root.settling = false }
    FrameAnimation { running: root.settling || (root._fly > 0.001 && root._fly < 0.999); onTriggered: root.syncSlot() }
    Timer { interval: 120; repeat: true; running: root.expanded && !root.settling; onTriggered: root.syncSlot() }

    // ---------------------------------------------------------------- hover, press, chip timing
    property bool orbHover: false
    property bool chipHover: false
    property bool hoverOn: false                // debounced: chip appears 150 ms after the pointer arrives
    onHoveredChanged: {
        if (hovered) { offTimer.stop(); onTimer.restart(); if (!expanded && !ghost && !(ui && ui.input && ui.input.activeFocus)) root.forceActiveFocus() }   // never takes the keyboard from a field with a draft
        else { onTimer.stop(); offTimer.restart() }
    }
    Timer { id: onTimer; interval: 150; onTriggered: root.hoverOn = true }
    Timer { id: offTimer; interval: 260; onTriggered: root.hoverOn = false }
    readonly property bool chipWanted: hoverOn && working && !expanded && !ghost && !mouse.dragging
    property real hoverAmt: (hovered && !expanded && !ghost && !mouse.dragging) ? 1 : 0
    Behavior on hoverAmt { enabled: !root.reduced; NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }
    property real pressAmt: mouse.pressed && !mouse.dragging && !expanded ? 1 : 0
    Behavior on pressAmt { enabled: !root.reduced; NumberAnimation { duration: 90; easing.type: Easing.OutCubic } }

    Keys.onEscapePressed: e => {
        if (working && !expanded) { root.stopRequested(); e.accepted = true } else e.accepted = false
    }

    // ---------------------------------------------------------------- the orb
    Item {
        id: body
        width: root.orbSize; height: root.orbSize
        x: root._fly * (root.slotPt.x - root.width / 2)
        y: root._fly * (root.slotPt.y - root.height / 2)
        scale: root.visualScale * (1 + 0.04 * root.hoverAmt - 0.04 * root.pressAmt)
        // while dragged, the live copy in the full-screen pointer window is the orb the user sees; this one fades out
        // under the pointer's grab (its window must not move or change, or the compositor may end the grab)
        opacity: root.dragging ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: 140 } }
        transformOrigin: Item.Center

        // reduced motion: no flight, a 120 ms opacity dip instead
        SequentialAnimation {
            id: xfade
            NumberAnimation { target: body; property: "opacity"; to: 0; duration: 60 }
            NumberAnimation { target: body; property: "opacity"; to: 1; duration: 60 }
        }

        ArcView {
            id: view
            objectName: "heroView"
            opacity: 1 - resultFace.opacity
            visible: opacity > 0
            forceImage: root.forceImage
            fixedDt: root.fixedDt
            anchors.centerIn: parent
            width: root.orbSize; height: width        // the canvas (1.75x) overflows and centres itself: light bleeds past the beads
            hero: true
            orbD: root.orbSize
            // bloom pulls in while the orb sits in the bar so it does not wash over the text; the vignette goes away
            glow: voiceActive ? 0 : root.glow * (1 - 0.25 * root._fly)
            glowRadius: 1 - 0.4 * root._fly
            readonly property bool voiceActive: scene === "listening" || scene === "userspeaking" || scene === "speaking"
            shade: voiceActive ? 0 : root.shade * (1 - root._fly)
            hover: root.hoverAmt
            idleFps: root.idleFps
            showFace: false
            showTitle: false
            animate: visible && root.visible && !root.paused && !(root.ui && root.ui.idleHidden === true)
            reducedMotion: root.reduced
            scene: root.arc.scene; seq: root.arc.seq
            extra: root.arc.extra
            micLevel: root.arc.micLevel; speakLevel: root.arc.speakLevel
            aimX: root.arc.aimX; aimY: root.arc.aimY; scrollDir: root.arc.scrollDir; keyCount: root.arc.keyCount
            progress: root.arc.progress; muted: root.arc.muted
        }

        ResultDial {
            id: resultFace
            anchors.fill: parent
            objectName: "heroResult"
            interactive: !!root.result && !root.ghost
            payload: root.result || retained
            property var retained: null
            onPayloadChanged: if (root.result) retained = root.result
            reduced: root.reduced
            family: root.ui.sans || "sans"
            visible: opacity > 0
            opacity: root.result ? 1 : 0
            scale: .84 + .16 * opacity
            Behavior on opacity { enabled: !root.reduced; NumberAnimation { duration: 220; easing.type: Easing.InOutSine } }
        }
    }

    // ---------------------------------------------------------------- hit area: an ellipse smaller than the beads
    Item {
        id: hitItem
        readonly property real d: root.orbSize * 0.92 * root.visualScale
        width: d; height: d
        x: body.x + root.width / 2 - d / 2
        y: body.y + root.height / 2 - d / 2

        MouseArea {
            id: mouse
            anchors.fill: parent
            enabled: !root.ghost
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
            preventStealing: true
            cursorShape: dragging ? Qt.ClosedHandCursor : Qt.PointingHandCursor

            property point start                  // press point, window coordinates
            property point home: Qt.point(0, 0)   // orb centre at press, window coordinates (the collapsed spot, not the avatar slot)
            property point dragCenter: Qt.point(0, 0)
            property bool dragging: false
            property bool dragFired: false        // a drag happened since the press: the release must not count as a click
            property bool longFired: false
            property bool onOrb: false
            property var pressedResult: null

            function inside(mx, my) {
                const r = width / 2, dx = mx - r, dy = my - r
                return dx * dx + dy * dy <= r * r
            }
            function homeCenter() {                  // the orb's own spot (not the avatar slot it flies to), window coordinates
                return root.mapToItem(null, root.width / 2, root.height / 2)
            }
            // The window holding this orb stays put for the whole grab: pointer coordinates are stable, so the orb centre is
            // the press-time centre plus the pointer's travel. Nothing is mapped, unmapped or resized while the button is down.
            onPositionChanged: m => {
                if (!dragging) root.orbHover = inside(m.x, m.y)
                if (!(m.buttons & Qt.LeftButton) || !pressed || root.expanded || root.ghost) return
                const q = mapToItem(null, m.x, m.y)
                if (!dragging && Math.abs(q.x - start.x) + Math.abs(q.y - start.y) < 6) return
                if (!dragging) { dragging = true; dragFired = true; longPress.stop(); root.dragStarted() }
                dragCenter = Qt.point(home.x + q.x - start.x, home.y + q.y - start.y)
                root.dragMoved(dragCenter.x, dragCenter.y)
            }
            onEntered: root.orbHover = true
            onExited: if (!dragging) root.orbHover = false
            onPressed: m => {
                if (!inside(m.x, m.y)) { m.accepted = false; return }
                pressedResult = root.result
                start = mapToItem(null, m.x, m.y)
                home = homeCenter()
                dragging = false; dragFired = false; longFired = false
                if (m.button === Qt.LeftButton && root.working && !root.expanded) longPress.restart()
            }
            // the compositor took the grab away (focus change, layer re-arranged): keep the orb where it was last drawn
            onCanceled: {
                longPress.stop()
                if (dragging) { dragging = false; root.dragReleased(dragCenter.x, dragCenter.y) }
            }
            onReleased: m => {
                longPress.stop()
                if (dragging) {
                    dragging = false
                    root.dragReleased(dragCenter.x, dragCenter.y)
                    root.orbHover = containsMouse && inside(m.x, m.y)
                }
            }
            onClicked: m => {
                if (dragging || dragFired || longFired || !inside(m.x, m.y)) return
                if (m.button === Qt.MiddleButton) { if (root.ui && root.ui.arcOpen !== undefined) root.ui.arcOpen = !root.ui.arcOpen; return }
                if (m.button === Qt.RightButton) { root.resetRequested(); return }
                // Use the existing drag threshold and circular hit mask. A result
                // arriving or expiring during a press must never trigger an action.
                if (pressedResult !== root.result) return
                if (root.result && m.button === Qt.LeftButton) {
                    const local = mouse.mapToItem(resultFace, m.x, m.y)
                    const action = resultFace.actionAt(local.x,local.y)
                    if (action) {
                        root.ui.cardAction(action[0],action[1])
                        return
                    }
                }
                root.clicked()
            }
            // touch and quiet pointers: hold to stop
            Timer { id: longPress; interval: 500; onTriggered: { if (!mouse.dragging && root.working) { mouse.longFired = true; root.stopRequested() } } }
        }
    }

    // ---------------------------------------------------------------- stop chip (hover, only while working)
    Item {
        id: chipItem
        // size 0 while hidden so the input mask never includes an invisible chip
        width: root.chipWanted ? 34 : 0; height: width
        readonly property real off: (root.orbSize / 2) * root.visualScale + 10 + 17
        x: body.x + root.width / 2 + off * 0.7071 - 17
        y: body.y + root.height / 2 + off * 0.7071 - 17

        Item {
            id: chipVis
            width: 34; height: 34
            opacity: root.chipWanted ? 1 : 0
            scale: root.chipWanted ? 1 : 0.8
            visible: opacity > 0.01
            Behavior on opacity { NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }
            Behavior on scale { NumberAnimation { duration: 180; easing.type: Easing.OutBack } }
            // soft shadow: stacked translucent discs, no hard edge
            Repeater {
                model: 5
                Rectangle {
                    required property int index
                    anchors.centerIn: parent
                    anchors.verticalCenterOffset: 2
                    width: 34 + (index + 1) * 4; height: width; radius: width / 2
                    color: Qt.rgba(0.03, 0.04, 0.09, 0.09)
                }
            }
            Rectangle {
                anchors.fill: parent; radius: 17
                color: Qt.rgba(0.106, 0.114, 0.188, 0.92)
                // the stop glyph is drawn, not a font glyph: always crisp, no icon font needed
                Rectangle {
                    anchors.centerIn: parent
                    width: 12; height: 12; radius: 3
                    color: root.ui ? root.ui.danger : "#ff899c"
                }
            }
        }
        MouseArea {
            anchors.fill: parent
            enabled: root.chipWanted && !root.ghost
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onEntered: root.chipHover = true
            onExited: root.chipHover = false
            onClicked: root.stopRequested()
        }
    }

    // ---------------------------------------------------------------- caption: one dim line, no box
    readonly property var toolText: ({
        screenshot: "Taking a screenshot", click: "Clicking", type: "Typing", shortcut: "Pressing keys",
        scroll: "Scrolling", applaunch: "Opening an app", powershell: "Running a command",
        desktop: "Working on your desktop"
    })
    property string capText: ""
    property bool capDanger: false
    property bool capOn: false
    property string _capSrc: ""
    property real _capSince: 0
    property real _errUntil: 0
    property real _doneUntil: 0

    function clip(s, tail) {
        s = String(s || "").replace(/\s+/g, " ").trim()
        if (s.length <= 36) return s
        return tail ? "…" + s.slice(s.length - 34) : s.slice(0, 35) + "…"
    }
    // what should be shown right now: { src, text, danger }
    function wantNow() {
        const none = { src: "", text: "", danger: false }
        if (ghost || expanded || !ui || !arc) return none
        const now = Date.now()
        if (ui.listening && ui.partial) return { src: "partial", text: clip(ui.partial, true), danger: false }
        if (_errUntil > now && ui.errorText) return { src: "error", text: clip(ui.errorText, false), danger: true }
        if (arc.demoCaption) return { src: "demo", text: clip(arc.demoCaption, false), danger: false }   // ArcDemo: the scene's name
        const sc = arc.scene
        if (toolText[sc] !== undefined) return { src: "tool", text: clip(arc.toolLabel || toolText[sc], false), danger: false }
        if (root.result) return none
        if (_doneUntil > now) return { src: "done", text: "Done", danger: false }
        return none
    }
    function refresh() {
        const w = wantNow()
        const now = Date.now()
        if (w.text === "") { capOn = false; _capSrc = ""; return }
        if (capOn && w.text === capText && w.danger === capDanger) return
        // keep each message up for at least 900 ms so steps do not strobe (live transcript updates go straight through)
        const live = w.src === "partial" && _capSrc === "partial"
        if (capOn && capText !== "" && !live && now - _capSince < 900) { holdTimer.interval = 900 - (now - _capSince) + 20; holdTimer.restart(); return }
        _capSince = now
        _capSrc = w.src
        capText = w.text; capDanger = w.danger; capOn = true
        // schedule the end of timed messages
        const ends = [_errUntil, _doneUntil].filter(t => t > now)
        if (ends.length) { expireTimer.interval = Math.max(30, Math.min.apply(null, ends) - now + 20); expireTimer.restart() }
    }
    Timer { id: holdTimer; onTriggered: root.refresh() }
    Timer { id: expireTimer; onTriggered: root.refresh() }
    Connections {
        target: root.ui
        ignoreUnknownSignals: true
        function onSayTextChanged() {
            if (root.ui.sayText === "Copied") resultFace.showCopied()
        }
        function onPartialChanged() { root.refresh() }
        function onListeningChanged() { root.refresh() }
        function onErrorTextChanged() { if (root.ui.errorText) root._errUntil = Date.now() + 4000; root.refresh() }
    }
    Connections {
        target: root.arc
        ignoreUnknownSignals: true
        function onSceneChanged() { if (root.arc.scene === "complete") root._doneUntil = Date.now() + 1200; root.refresh() }
        function onToolLabelChanged() { root.refresh() }
        function onDemoCaptionChanged() { root.refresh() }
    }
    Component.onCompleted: { syncSlot(); refresh() }

    Item {
        id: capItem
        // the caption sits on the side away from the card stack; it follows the orb's home spot, not the flight
        width: capOn ? capLabel.width + 8 : 0
        height: capOn ? capLabel.height : 0
        x: (root.width - width) / 2
        y: root.cardsDown ? -height - 8 - 2 * root.hoverAmt : root.height + 8 + 2 * root.hoverAmt
        visible: opacity > 0.01
        opacity: root.capOn ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: root.capOn ? 160 : 240; easing.type: Easing.OutCubic } }

        // text-only shadow: ring of dark copies, soft on any wallpaper, no plate behind
        Repeater {
            model: 12
            Text {
                required property int index
                readonly property real r: index < 8 ? 2.2 : 1.1
                readonly property real a: index * (index < 8 ? Math.PI / 4 : Math.PI / 2)
                anchors.horizontalCenter: capLabel.horizontalCenter
                anchors.verticalCenter: capLabel.verticalCenter
                anchors.horizontalCenterOffset: Math.cos(a) * r
                anchors.verticalCenterOffset: Math.sin(a) * r + 0.6
                text: capLabel.text; font: capLabel.font
                color: root.brightBack ? Qt.rgba(1, 1, 1, index < 8 ? 0.22 : 0.34) : Qt.rgba(0.03, 0.04, 0.09, index < 8 ? 0.13 : 0.2)
            }
        }
        Text {
            id: capLabel
            anchors.centerIn: parent
            text: root.capText
            // on bright wallpapers (adaptive shade high) the caption steps up from dim to ink so it keeps its contrast
            color: root.capDanger ? (root.brightBack ? "#c4143a" : (root.ui ? root.ui.danger : "#ff899c"))
                                  : (root.brightBack ? "#151a2e" : (root.ui ? root.ui.dim : "#b0b4ce"))
            font.family: root.ui ? root.ui.sans : "sans"
            font.pixelSize: 13
            font.weight: Font.Medium
            font.letterSpacing: 0.2
            maximumLineCount: 1
        }
    }
}
