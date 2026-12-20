// The island: running things (timers, reminders, now playing) live here as small pills once their card has been
// seen for a moment, out of the way of the work area. Click a pill to open its full card; click again to close.
// Where it sits is a setting (top centre, top right, bottom right).
import QtQuick
import QtQuick.Layouts
import Quickshell
import Quickshell.Wayland

PanelWindow {
    id: island
    required property var ui          // the shell root
    required property ListModel items // {key, kind, json}
    property string open: ""          // key of the pill whose card is open
    // --- background work (jobs, loops, schedules): the jobs array of the daemon's latest `bg` event ---
    property var bg: []
    readonly property bool bgOpen: open.startsWith("bg:")
    // Dragged somewhere (islandX >= 0): it stays there, laid out from its left edge. Otherwise the dock setting.
    readonly property bool free: ui.islandX >= 0
    readonly property bool atBottom: !free && ui.dockPos === "bottom-right"
    readonly property string align: free ? "left" : ui.dockPos === "top" ? "center" : "right"
    readonly property real sw: screen ? screen.width : 1920
    readonly property real sh: screen ? screen.height : 1080

    visible: items.count > 0 || bgItems.count > 0 || cameraPill.visible || gestureHud.visible || presencePill.visible  // the camera, gesture or presence pill alone can show the island
    anchors { top: !atBottom; bottom: atBottom; left: free; right: !free && align === "right" }
    margins {
        top: free ? Math.max(0, Math.min(ui.islandY, sh - 60)) : 10; bottom: 10
        left: free ? Math.max(0, Math.min(ui.islandX, sw - 120)) : 0
        right: align === "right" ? 16 : 0
    }
    implicitWidth: 680
    implicitHeight: 460
    color: "transparent"
    exclusionMode: ExclusionMode.Ignore
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "nimbus-island"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    // only what is on screen takes clicks: a hidden card's area must not swallow clicks meant for the window below
    mask: Region { item: pills
        Region { item: openCard.visible ? openCard : null } Region { item: bgCard.visible ? bgCard : null }
        Region { item: cameraCard.visible ? cameraCard : null } Region { item: presenceCard.visible ? presenceCard : null } }

    property real now: Date.now() / 1000
    Timer { running: island.visible; interval: 250; repeat: true; onTriggered: island.now = Date.now() / 1000 }

    function clock(s) {
        s = Math.max(0, Math.round(s))
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
        const pad = n => (n < 10 ? "0" : "") + n
        return h ? h + ":" + pad(m) + ":" + pad(x) : m + ":" + pad(x)
    }
    function dataOf(key) {
        for (let i = 0; i < items.count; i++) if (items.get(i).key === key) return JSON.parse(items.get(i).json)
        return null
    }
    onVisibleChanged: if (!visible) open = ""
    Connections {
        target: island.items
        function onCountChanged() {
            if (island.open && island.open !== "__camera" && island.open !== "__presence" && !island.bgOpen && !island.dataOf(island.open)) island.open = ""
            island.syncBg()
        }
    }

    // --- background work: one pill per live job, loop or schedule, only while it exists ---
    ListModel { id: bgItems }
    function hasLive(id) { for (let i = 0; i < items.count; i++) if (items.get(i).key === id) return true; return false }
    function syncBg() {
        const want = {}, order = []
        for (const j of (bg || [])) {
            if (!j || !j.id || j.state === "done") continue
            if (j.kind === "job" && hasLive(j.id)) continue   // the job card pill already shows it
            want["bg:" + j.id] = j; order.push(j)
        }
        for (let i = bgItems.count - 1; i >= 0; i--) if (!want[bgItems.get(i).key]) bgItems.remove(i)
        for (const j of order) {
            const key = "bg:" + j.id, json = JSON.stringify(j)
            let at = -1
            for (let i = 0; i < bgItems.count; i++) if (bgItems.get(i).key === key) { at = i; break }
            if (at < 0) bgItems.append({ key: key, kind: j.kind || "job", json: json })
            else if (bgItems.get(at).json !== json) { bgItems.setProperty(at, "kind", j.kind || "job"); bgItems.setProperty(at, "json", json) }
        }
        if (bgOpen && !want[open]) open = ""
    }
    onBgChanged: syncBg()

    // ---------------------------------------------------------------- pills
    Flickable {
        id: pills
        width: Math.min(parent.width, strip.implicitWidth)
        height: 48
        contentWidth: strip.implicitWidth
        contentHeight: height
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.HorizontalFlick
        y: island.atBottom ? parent.height - height : 0
        interactive: false  // dragging moves the island; the wheel scrolls a long strip
        anchors.left: island.align === "left" ? parent.left : undefined
        anchors.right: island.align === "right" ? parent.right : undefined
        anchors.horizontalCenter: island.align === "center" ? parent.horizontalCenter : undefined
        // Drag the strip to put the island anywhere; right-click to send it back to its dock.
        // The window stays put while dragging (moving a layer surface under the cursor lags a frame behind and
        // jitters); an outline follows the cursor in the full-screen pointer layer, and the island jumps there on release.
        DragHandler {
            target: null
            dragThreshold: 6
            property point press
            function winPos() {
                if (island.free) return Qt.point(island.margins.left, island.margins.top)
                const x = island.align === "center" ? (island.sw - island.implicitWidth) / 2 : island.sw - 16 - island.implicitWidth
                return Qt.point(x, island.atBottom ? island.sh - 10 - island.implicitHeight : 10)
            }
            onActiveChanged: {
                const w = winPos()
                if (active) {
                    press = centroid.scenePressPosition
                    const tl = pills.mapToItem(null, 0, 0)
                    island.ui.islandGW = pills.width; island.ui.islandGH = pills.height
                    island.ui.islandGX = w.x + tl.x; island.ui.islandGY = w.y + tl.y
                    island.ui.islandGhost = true
                } else {
                    island.ui.islandGhost = false
                    island.ui.islandX = Math.max(0, Math.min(island.ui.islandGX, island.sw - 120))
                    island.ui.islandY = Math.max(0, Math.min(island.ui.islandGY, island.sh - 60))
                    island.ui.saveSettings()
                }
            }
            onCentroidChanged: if (active) {
                const w = winPos(), tl = pills.mapToItem(null, 0, 0), p = centroid.scenePosition
                island.ui.islandGX = w.x + tl.x + p.x - press.x
                island.ui.islandGY = w.y + tl.y + p.y - press.y
            }
        }
        TapHandler {
            acceptedButtons: Qt.RightButton
            onTapped: { island.ui.islandX = -1; island.ui.islandY = -1; island.ui.saveSettings() }
        }
        WheelHandler {
            onWheel: event => {
                const delta = event.angleDelta.y || event.angleDelta.x
                pills.contentX = Math.max(0, Math.min(pills.contentWidth - pills.width, pills.contentX - delta))
            }
        }
        Row {
            id: strip
            y: 2; spacing: 8
            layoutDirection: island.align === "right" ? Qt.RightToLeft : Qt.LeftToRight
            move: Transition { NumberAnimation { properties: "x"; duration: 240; easing.type: Easing.OutCubic } }
            Repeater {   // a failed background item goes first: it needs you
                model: bgItems
                delegate: BgPill {
                    host: island; visible: failed
                    onActivated: island.open = isOpen ? "" : key
                }
            }
            // Camera on (a feature is reading frames): the dot, the feature and a Camera off button in its card.
            CameraDot {
                id: cameraPill
                ui: island.ui
                pillHeight: 44
                open: island.open === "__camera"
                onActivated: island.open = open ? "" : "__camera"
                onVisibleChanged: if (!visible && island.open === "__camera") island.open = ""
            }
            // Gestures: the armed pill, the hold ring and the caption after a sign fires (shell/GestureHud.qml).
            GestureHud {
                id: gestureHud
                ui: island.ui
                pillHeight: 44
            }
            // Presence: Nimbus is watching for you to step away. The toast card opens by itself when it pauses something.
            PresencePill {
                id: presencePill
                ui: island.ui
                pillHeight: 44
                open: island.open === "__presence"
                onActivated: island.open = open ? "" : "__presence"
                onVisibleChanged: if (!visible && island.open === "__presence") island.open = ""
                readonly property bool toast: island.ui.presence.toast === true && visible
                onToastChanged: if (toast) island.open = "__presence"
            }
            Repeater {
                model: island.items
                delegate: Rectangle {
                    id: pill
                    required property string key
                    required property string kind
                    required property string json
                    readonly property var d: JSON.parse(json)
                    readonly property real remain: (d.ends || d.at || 0) - island.now
                    readonly property bool isOpen: island.open === key
                    readonly property color tint: kind === "job" || kind === "airdraw" ? island.ui.cyan : kind === "media" ? "#f5add9" : kind === "reminder" ? island.ui.violet
                                               : kind === "posture" ? "#9debd0" : kind === "maker" ? "#ffd18c"
                                               : remain < 60 ? "#ffca89" : island.ui.cyan
                    height: 44; radius: 18
                    width: content.implicitWidth + 28
                    // Screen readers get the pill as a button. (The island never takes keyboard focus, so it can't
                    // sit in the Tab order; it must not steal focus from whatever the user is typing in.)
                    Accessible.role: Accessible.Button
                    Accessible.name: (kind === "media" ? (d.title || "Now playing") : (d.label || (kind === "timer" ? "Timer" : kind === "job" ? "Job" : "Reminder")))
                                     + (kind === "media" ? "" : ", " + (kind === "job" ? (d.state === "running" && d.percent ? d.percent + " percent" : d.stage || "") : island.clock(remain)))
                    Accessible.description: isOpen ? "Press to close" : "Press to open"
                    Accessible.onPressAction: island.open = isOpen ? "" : key
                    color: Qt.tint("#161827", Qt.alpha(tint, isOpen ? 0.18 : pillHover.hovered ? 0.13 : 0.06))
                    HoverHandler { id: pillHover }
                    Behavior on color { ColorAnimation { duration: 160 } }
                    border.color: Qt.alpha(tint, isOpen ? 0.74 : pillHover.hovered ? 0.55 : 0.25)
                    Behavior on border.color { ColorAnimation { duration: 180 } }
                    Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                    // the pill grows out of nothing when it arrives
                    scale: 0.8; opacity: 0
                    Component.onCompleted: { opacity = 1; scale = Qt.binding(() => tap.pressed ? 0.96 : 1) }
                    Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutBack } }
                    Behavior on opacity { NumberAnimation { duration: 200 } }

                    Row {
                        id: content
                        anchors.centerIn: parent
                        spacing: 9

                        // timer: a small ring
                        Canvas {
                            visible: pill.kind === "timer" || pill.kind === "job"; width: 22; height: 22; anchors.verticalCenter: parent.verticalCenter
                            property real frac: pill.kind === "job" ? (pill.d.percent || 0)/100 : Math.max(0, Math.min(1, pill.remain / Math.max(1, pill.d.total || 1)))
                            onFracChanged: requestPaint()
                            onPaint: {
                                const c = getContext("2d"); c.reset(); c.lineWidth = 3; c.lineCap = "round"
                                c.strokeStyle = "rgba(255,255,255,0.15)"; c.beginPath(); c.arc(11, 11, 8.5, 0, Math.PI * 2); c.stroke()
                                c.strokeStyle = String(pill.tint); c.beginPath()
                                c.arc(11, 11, 8.5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); c.stroke()
                            }
                        }
                        // air draw: a pen glyph, the name and the gesture hint (nothing to expand)
                        Text {
                            visible: pill.kind === "airdraw"; anchors.verticalCenter: parent.verticalCenter
                            text: "draw"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: pill.tint
                        }
                        Text {
                            visible: pill.kind === "maker"; anchors.verticalCenter: parent.verticalCenter
                            text: pill.d.icon || "build"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: pill.tint
                        }
                        Text {
                            visible: pill.kind === "reminder"; anchors.verticalCenter: parent.verticalCenter
                            text: "notifications"; font.family: "Material Symbols Rounded"; font.pixelSize: Math.round(19 * island.ui.fs); color: island.ui.violet
                        }
                        // posture coach: running, nothing to count down
                        Text {
                            visible: pill.kind === "posture"; anchors.verticalCenter: parent.verticalCenter
                            text: "self_improvement"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: pill.tint
                        }
                        // media: album art + little bars when playing
                        Rectangle {
                            visible: pill.kind === "media"; width: 28; height: 28; radius: 9; clip: true
                            anchors.verticalCenter: parent.verticalCenter; color: Qt.rgba(1, 1, 1, 0.08)
                            Text { anchors.centerIn: parent; text: "music_note"; font.family: "Material Symbols Rounded"; font.pixelSize: Math.round(18 * island.ui.fs); color: pill.tint }
                            Image { anchors.fill: parent; source: pill.d.art || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true }
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: pill.kind === "media" ? (pill.d.title || "") : (pill.d.label || (pill.kind === "timer" ? "Timer" : "Reminder"))
                            width: Math.min(implicitWidth, pill.kind === "media" ? 190 : 150); elide: Text.ElideRight
                            font.family: island.ui.sans; font.pixelSize: Math.round((pill.kind === "airdraw" ? 15 : 13) * island.ui.fs)
                            font.weight: pill.kind === "airdraw" ? Font.DemiBold : Font.Normal
                            color: (pill.kind === "airdraw" || pill.kind === "posture") ? island.ui.ink : island.ui.dim
                        }
                        Text {
                            visible: pill.kind === "airdraw"; anchors.verticalCenter: parent.verticalCenter
                            text: pill.d.caption || ""; font.family: island.ui.sans; font.pixelSize: Math.round(13 * island.ui.fs); color: island.ui.dim
                        }
                        Text {
                            visible: pill.kind !== "media" && pill.kind !== "airdraw" && pill.kind !== "posture"; anchors.verticalCenter: parent.verticalCenter
                            text: pill.kind === "job" ? (pill.d.state === "running" && pill.d.percent ? pill.d.percent + "%" : pill.d.stage) : pill.kind === "maker" ? (pill.d.value || "") : island.clock(pill.remain)
                            font.family: island.ui.sans; font.pixelSize: Math.round(15 * island.ui.fs); font.weight: Font.DemiBold; font.features: { "tnum": 1 }
                            color: pill.remain < 60 && pill.kind === "timer" ? "#ffb86b" : island.ui.ink
                        }
                        Row {
                            visible: pill.kind === "media"; height: 16; spacing: 2; anchors.verticalCenter: parent.verticalCenter
                            Repeater {
                                model: 3
                                Rectangle {
                                    required property int index
                                    width: 3; radius: 1.5; color: pill.tint; anchors.bottom: parent.bottom
                                    height: 6
                                    SequentialAnimation on height {
                                        running: pill.kind === "media" && pill.d.playing; loops: Animation.Infinite
                                        NumberAnimation { to: 14 - index * 3; duration: 260 + index * 90 }
                                        NumberAnimation { to: 5; duration: 300 + index * 70 }
                                    }
                                }
                            }
                        }
                        Text {
                            visible: pill.kind !== "airdraw"
                            anchors.verticalCenter: parent.verticalCenter
                            font.family: "Material Symbols Rounded"; font.pixelSize: Math.round(16 * island.ui.fs)
                            text: "expand_more"; color: pill.tint
                            rotation: pill.isOpen !== island.atBottom ? 180 : 0
                            Behavior on rotation { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
                        }
                    }
                    MouseArea {
                        id: tap
                        anchors.fill: parent; cursorShape: Qt.PointingHandCursor; hoverEnabled: true
                        onClicked: if (pill.kind !== "airdraw") island.open = pill.isOpen ? "" : pill.key
                    }
                }
            }
            Repeater {   // the rest of the background work, after the timers and now playing
                model: bgItems
                delegate: BgPill {
                    host: island; visible: !failed
                    onActivated: island.open = isOpen ? "" : key
                }
            }
        }
    }

    // ---------------------------------------------------------------- the camera card
    CameraCard {
        id: cameraCard
        ui: island.ui
        visible: island.open === "__camera" && cameraPill.visible
        x: island.align === "center" ? (parent.width - width) / 2 : island.align === "left" ? 0 : parent.width - width
        y: island.atBottom ? pills.y - height - 10 : pills.height + 10
        onDismissed: island.open = ""
        transformOrigin: island.atBottom ? Item.Bottom : Item.Top
    }

    // ---------------------------------------------------------------- the presence card (and its toast)
    PresenceCard {
        id: presenceCard
        ui: island.ui
        visible: island.open === "__presence" && presencePill.visible
        x: island.align === "center" ? (parent.width - width) / 2 : island.align === "left" ? 0 : parent.width - width
        y: island.atBottom ? pills.y - height - 10 : pills.height + 10
        onDismissed: island.open = ""
        transformOrigin: island.atBottom ? Item.Bottom : Item.Top
    }

    // ---------------------------------------------------------------- the open pill's full card
    ResultCard {
        id: openCard
        ui: island.ui
        solid: true
        visible: island.open !== "" && !island.bgOpen && d !== null
        d: island.open !== "" && !island.bgOpen && island.ui.liveRev >= 0 ? island.dataOf(island.open) : null
        width: 600
        x: island.align === "center" ? (parent.width - width) / 2 : island.align === "left" ? 0 : parent.width - width
        y: island.atBottom ? pills.y - height - 10 : pills.height + 10
        onAction: (what, arg) => { if (what === "dismiss") island.open = ""; else island.ui.cardAction(what, arg) }
        transformOrigin: island.atBottom ? Item.Bottom : Item.Top
    }

    // ---------------------------------------------------------------- the open background pill's list
    BackgroundList {
        id: bgCard
        ui: island.ui
        entries: island.bg
        focusKey: island.open
        visible: island.bgOpen
        width: 600
        x: island.align === "center" ? (parent.width - width) / 2 : island.align === "left" ? 0 : parent.width - width
        y: island.atBottom ? pills.y - height - 10 : pills.height + 10
        transformOrigin: island.atBottom ? Item.Bottom : Item.Top
    }
}
