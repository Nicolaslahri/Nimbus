pragma ComponentBehavior: Bound
// Windows has no island window, so the island's pills sit in the 640 px column: timers, reminders, now playing and
// jobs (the same pill recipe as shell/Island.qml: 44 px, radius 18, tint-washed #161827, tint border), and the
// background pills of shell/BgPill.qml for loops, schedules and background jobs. A click opens the pill's card above
// the strip: ResultCard for a timer, reminder or now playing, BackgroundList for background work. One design, two hosts.
import QtQuick
import QtQuick.Layouts

Item {
    id: strip
    required property var ui          // bar.qml root: palette, fonts, toClient(), liveRev
    required property ListModel items // {key, kind, json}: timers, reminders, now playing, jobs
    property var bg: []               // the daemon's `bg` list: loops, schedules, jobs
    property string open: ""          // key of the pill whose card is open ("bg:<id>" for background work)
    readonly property bool bgOpen: open.startsWith("bg:")
    readonly property bool atBottom: true     // the card opens upward from the strip, as the island does at the bottom
    property real now: Date.now() / 1000      // BgPill reads `host.now`, `host.open`, `host.atBottom`, `host.ui`

    readonly property int pillCount: bgItems.count + items.count   // what the strip is showing, for the host's `visible`

    Layout.fillWidth: true
    implicitWidth: 640
    implicitHeight: pills.height + (openCard.visible ? openCard.height + 10 : 0) + (bgCard.visible ? bgCard.height + 10 : 0)
    Behavior on implicitHeight { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }

    function clock(s) {
        s = Math.max(0, Math.floor(s))
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60
        const p = n => (n < 10 ? "0" : "") + n
        return h > 0 ? h + ":" + p(m) + ":" + p(r) : m + ":" + p(r)
    }
    function dataOf(key) {
        for (let i = 0; i < items.count; i++) if (items.get(i).key === key) return JSON.parse(items.get(i).json)
        return null
    }
    Timer { running: strip.visible; interval: 1000; repeat: true; triggeredOnStart: true; onTriggered: strip.now = Date.now() / 1000 }

    // background work: one pill per live loop, schedule or job that is not already a job pill
    ListModel { id: bgItems }
    function hasLive(id) { for (let i = 0; i < items.count; i++) if (items.get(i).key === id) return true; return false }
    function syncBg() {
        const want = {}, order = []
        for (const j of (bg || [])) {
            if (!j || !j.id || j.state === "done") continue
            if (j.kind === "job" && hasLive(j.id)) continue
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
    Component.onCompleted: syncBg()
    Connections {
        target: strip.items
        function onCountChanged() { strip.syncBg(); if (strip.open !== "" && !strip.bgOpen && !strip.hasLive(strip.open)) strip.open = "" }
    }

    // ---------------------------------------------------------------- the open pill's card, above the strip
    ResultCard {
        id: openCard
        ui: strip.ui
        solid: true
        width: parent.width
        y: 0
        visible: strip.open !== "" && !strip.bgOpen && d !== null
        d: strip.open !== "" && !strip.bgOpen && strip.ui.liveRev >= 0 ? strip.dataOf(strip.open) : null
        onAction: (what, arg) => { if (what === "dismiss") strip.open = ""; else strip.ui.cardAction(what, arg) }
        transformOrigin: Item.Bottom
    }
    BackgroundList {
        id: bgCard
        ui: strip.ui
        entries: strip.bg
        focusKey: strip.open
        visible: strip.bgOpen
        width: parent.width
        y: 0
        transformOrigin: Item.Bottom
    }

    Flickable {
        id: pills
        width: Math.min(parent.width, row.implicitWidth)
        height: 48
        y: strip.implicitHeight - height
        contentWidth: row.implicitWidth
        contentHeight: height
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.HorizontalFlick
        // a long strip scrolls with the wheel
        WheelHandler {
            acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
            onWheel: ev => { pills.contentX = Math.max(0, Math.min(Math.max(0, row.implicitWidth - pills.width), pills.contentX - (ev.angleDelta.y + ev.angleDelta.x) / 2)) }
        }
        Row {
            id: row
            y: 2; spacing: 8
            move: Transition { NumberAnimation { properties: "x"; duration: 240; easing.type: Easing.OutCubic } }
            Repeater {   // a failed background item goes first: it needs you (the island does the same)
                model: bgItems
                delegate: BgPill {
                    host: strip; visible: failed
                    onActivated: strip.open = isOpen ? "" : key
                }
            }
            Repeater {
                model: strip.items
                delegate: Rectangle {
                    id: pill
                    required property string key
                    required property string kind
                    required property string json
                    readonly property var d: JSON.parse(json)
                    readonly property real remain: (d.ends || d.at || 0) - strip.now
                    readonly property bool isOpen: strip.open === key
                    readonly property color tint: kind === "job" ? strip.ui.cyan : kind === "media" ? "#f5add9" : kind === "reminder" ? strip.ui.violet
                                               : remain < 60 ? "#ffca89" : strip.ui.cyan
                    height: 44; radius: 18
                    width: content.implicitWidth + 28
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
                        // timer and job: a small ring
                        Canvas {
                            visible: pill.kind === "timer" || pill.kind === "job"; width: 22; height: 22; anchors.verticalCenter: parent.verticalCenter
                            property real frac: pill.kind === "job" ? (pill.d.percent || 0) / 100 : Math.max(0, Math.min(1, pill.remain / Math.max(1, pill.d.total || 1)))
                            property color tint: pill.tint
                            onFracChanged: requestPaint()
                            onTintChanged: requestPaint()
                            onPaint: {
                                const c = getContext("2d"); c.reset(); c.lineWidth = 3; c.lineCap = "round"
                                c.strokeStyle = "rgba(255,255,255,0.15)"; c.beginPath(); c.arc(11, 11, 8.5, 0, Math.PI * 2); c.stroke()
                                c.strokeStyle = String(pill.tint); c.beginPath()
                                c.arc(11, 11, 8.5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); c.stroke()
                            }
                        }
                        Text {
                            visible: pill.kind === "reminder"; anchors.verticalCenter: parent.verticalCenter
                            text: "notifications"; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: strip.ui.violet
                        }
                        // media: album art + little bars when playing
                        Rectangle {
                            visible: pill.kind === "media"; width: 28; height: 28; radius: 9; clip: true
                            anchors.verticalCenter: parent.verticalCenter; color: Qt.rgba(1, 1, 1, 0.08)
                            Text { anchors.centerIn: parent; text: "music_note"; font.family: "Material Symbols Rounded"; font.pixelSize: 18; color: pill.tint }
                            Image { anchors.fill: parent; source: pill.d.art || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true }
                        }
                        Text {
                            anchors.verticalCenter: parent.verticalCenter; textFormat: Text.PlainText
                            text: pill.kind === "media" ? (pill.d.title || "") : (pill.d.label || (pill.kind === "timer" ? "Timer" : pill.kind === "job" ? "Job" : "Reminder"))
                            width: Math.min(implicitWidth, pill.kind === "media" ? 190 : 150); elide: Text.ElideRight
                            font.family: strip.ui.sans; font.pixelSize: 13; color: strip.ui.dim
                        }
                        Text {
                            visible: pill.kind !== "media"; anchors.verticalCenter: parent.verticalCenter; textFormat: Text.PlainText
                            text: pill.kind === "job" ? (pill.d.state === "running" && pill.d.percent ? pill.d.percent + "%" : (pill.d.stage || "")) : strip.clock(pill.remain)
                            font.family: strip.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; font.features: { "tnum": 1 }
                            color: pill.remain < 60 && pill.kind === "timer" ? "#ffb86b" : strip.ui.ink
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
                            anchors.verticalCenter: parent.verticalCenter
                            font.family: "Material Symbols Rounded"; font.pixelSize: 16
                            text: "expand_more"; color: pill.tint
                            rotation: pill.isOpen !== strip.atBottom ? 180 : 0
                            Behavior on rotation { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
                        }
                    }
                    MouseArea {
                        id: tap
                        anchors.fill: parent; cursorShape: Qt.PointingHandCursor; hoverEnabled: true
                        onClicked: strip.open = pill.isOpen ? "" : pill.key
                    }
                }
            }
            Repeater {   // the rest of the background work, after the timers and now playing
                model: bgItems
                delegate: BgPill {
                    host: strip; visible: !failed
                    onActivated: strip.open = isOpen ? "" : key
                }
            }
        }
    }
}
