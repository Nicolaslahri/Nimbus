import QtQuick

// LoopFeedback - transient "what Nimbus heard and did" layer for continuous loops.
//
// Inputs: `note` (snapshot note {text, id}), `event` ({kind:"start"|"end", text,
// why, name}), `running` (a loop is active), `micOpen`. Shows one toast at a time
// (2.2 s, newest replaces older), a "listening for" hint chip (first 4 s after a
// start, and while running with the mic open) and a heartbeat dot while running.
// Tones: info (cyan), warn (amber, "ends in 1 min"), ended (violet; danger for
// errors). Only QtQuick; colours from `theme` with defaults, so it loads in both
// shell.qml and windows/bar.qml. Click-through: no MouseArea.
Item {
    id: root

    property var note: null
    property var event: null
    property bool running: false
    property bool micOpen: false
    property bool reducedMotion: false
    property var theme: ({})
    property string hintText: "Listening for: stop, faster, slower"
    // Cycles sample notes (qml / qmlscene check).
    property bool demo: false

    readonly property int toastMs: 2200
    readonly property int hintMs: 4000

    function _t(key, fallback) {
        const v = theme ? theme[key] : undefined
        return v === undefined || v === null ? fallback : v
    }
    readonly property color cGlass: _t("glassHi", "#1b1d30")
    readonly property color cLine: _t("hairline", "#24ffffff")
    readonly property color cCyan: _t("cyan", "#83e4fa")
    readonly property color cViolet: _t("violet", "#bdaaff")
    readonly property color cAmber: _t("amber", "#ffca89")
    readonly property color cInk: _t("ink", "#f5f5ff")
    readonly property color cDim: _t("dim", "#b0b4ce")
    readonly property color cDanger: _t("danger", "#ff899c")
    readonly property string fontSans: _t("sans", "sans-serif")
    readonly property bool hasIcons: Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0

    // ---- classification --------------------------------------------------
    // tone: "info" | "warn" | "ended" | "error"
    function toneFor(text, kind) {
        const s = (text || "").toLowerCase()
        if (/ends in|stops soon|about to|1 min/.test(s)) return "warn"
        if (/couldn.t|failed|error|can.t/.test(s)) return "error"
        if (kind === "end" || /^(stopped|done)\b|stopped:|: done|finished/.test(s)) return "ended"
        return "info"
    }
    function iconFor(text, tone) {
        const s = (text || "").toLowerCase()
        if (tone === "warn") return "hourglass_top"
        if (tone === "error") return "error"
        if (tone === "ended") return /^done|finished/.test(s) ? "check_circle" : "stop_circle"
        if (/faster|speed|slower|\dx/.test(s)) return /slower/.test(s) ? "keyboard_double_arrow_down" : "keyboard_double_arrow_up"
        if (/pause/.test(s)) return "pause"
        if (/resum/.test(s)) return "play_arrow"
        if (/revers/.test(s)) return "swap_vert"
        if (/start/.test(s)) return "play_arrow"
        return "check"
    }
    function glyphFor(icon) {
        const m = { hourglass_top: "…", error: "×", check_circle: "✓", stop_circle: "■",
                    pause: "‖", play_arrow: "▶", check: "✓", swap_vert: "↔",
                    keyboard_double_arrow_up: "↑", keyboard_double_arrow_down: "↓" }
        return m[icon] || "·"
    }
    function accentFor(tone) {
        return tone === "warn" ? cAmber : tone === "ended" ? cViolet : tone === "error" ? cDanger : cCyan
    }

    // ---- toast state -----------------------------------------------------
    property string toastText: ""
    property string toastTone: "info"
    property bool toastOn: false
    property bool hintOn: false
    property string lastNoteKey: ""

    function showToast(text, tone) {
        if (!text) return
        toastText = text
        toastTone = tone
        toastOn = true
        toastTimer.restart()
    }

    onNoteChanged: {
        // The note leaves the snapshot after ~3 s; forget it then so the same
        // words later (e.g. "Faster" twice) show again.
        if (!note || !note.text) { lastNoteKey = ""; return }
        const key = (note.id || "") + "|" + note.text
        if (key === lastNoteKey) return
        lastNoteKey = key
        showToast(note.text, toneFor(note.text, ""))
    }

    onEventChanged: {
        if (!event) return
        const k = event.kind
        let text = event.text || ""
        if (!text && k === "start") text = "Started " + (event.name || "loop")
        if (!text && k === "end") text = (event.name || "Loop") + " stopped" + (event.why ? ": " + event.why : "")
        showToast(text, k === "end" ? toneFor(text, "end") : toneFor(text, "start"))
        if (k === "start") { hintOn = true; hintTimer.restart() }
        if (k === "end") hintOn = false
    }

    Timer { id: toastTimer; interval: root.toastMs; onTriggered: root.toastOn = false }
    Timer { id: hintTimer; interval: root.hintMs; onTriggered: root.hintOn = false }

    readonly property bool hintShown: running && (hintOn || micOpen)

    // ---- demo ------------------------------------------------------------
    property int _demoIdx: 0
    readonly property var _samples: [
        { text: "Started scrolling", kind: "start" },
        { text: "Faster - 1.4x" },
        { text: "Paused scrolling" },
        { text: "Scrolling ends in 1 min" },
        { text: "Stopped: you moved the mouse", kind: "end" },
        { text: "Done: download finished", kind: "end" }
    ]
    Timer {
        interval: 1800; repeat: true; running: root.demo && root.visible
        triggeredOnStart: true
        onTriggered: {
            const s = root._samples[root._demoIdx % root._samples.length]
            root._demoIdx++
            root.running = s.kind !== "end"
            if (s.kind) root.event = { kind: s.kind, text: s.text }
            else root.note = { text: s.text, id: "d" + root._demoIdx }
        }
    }

    // ---- layout ----------------------------------------------------------
    implicitWidth: col.implicitWidth
    implicitHeight: col.implicitHeight

    Column {
        id: col
        spacing: 8
        anchors.horizontalCenter: parent.horizontalCenter

        // toast
        Rectangle {
            id: toast
            anchors.horizontalCenter: parent.horizontalCenter
            readonly property color accent: root.accentFor(root.toastTone)
            width: toastRow.implicitWidth + 28
            height: 40
            radius: 14
            color: Qt.tint(root.cGlass, Qt.alpha(accent, 0.09))
            border.width: 1
            border.color: Qt.alpha(accent, 0.38)
            visible: opacity > 0.01
            opacity: root.toastOn ? 1 : 0
            scale: root.toastOn ? 1 : 0.95
            Behavior on opacity { NumberAnimation { duration: root.reducedMotion ? 0 : 170 } }
            Behavior on scale { NumberAnimation { duration: root.reducedMotion ? 0 : 240; easing.type: Easing.OutCubic } }
            Behavior on border.color { ColorAnimation { duration: 120 } }

            Accessible.role: Accessible.AlertMessage
            Accessible.name: root.toastText

            Row {
                id: toastRow
                anchors.centerIn: parent
                spacing: 9
                Text {
                    id: ico
                    anchors.verticalCenter: parent.verticalCenter
                    readonly property string name: root.iconFor(root.toastText, root.toastTone)
                    text: root.hasIcons ? name : root.glyphFor(name)
                    color: toast.accent
                    font.family: root.hasIcons ? "Material Symbols Rounded" : root.fontSans
                    font.pixelSize: root.hasIcons ? 18 : 15
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.toastText
                    color: root.cInk
                    elide: Text.ElideRight
                    width: Math.min(implicitWidth, 420)
                    textFormat: Text.PlainText
                    font.family: root.fontSans
                    font.pixelSize: 15
                    font.features: { "tnum": 1 }
                }
            }
        }

        // hint chip + heartbeat
        Rectangle {
            id: chip
            anchors.horizontalCenter: parent.horizontalCenter
            height: 28
            radius: 14
            width: chipRow.implicitWidth + 24
            color: Qt.tint(root.cGlass, Qt.alpha(root.cCyan, 0.06))
            border.width: 1
            border.color: root.cLine
            visible: opacity > 0.01
            opacity: root.hintShown ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: root.reducedMotion ? 0 : 170 } }

            Row {
                id: chipRow
                anchors.centerIn: parent
                spacing: 8

                Item {
                    width: 10; height: 10
                    anchors.verticalCenter: parent.verticalCenter
                    Rectangle {
                        id: halo
                        anchors.centerIn: parent
                        width: 10; height: 10; radius: 5
                        color: Qt.alpha(root.cCyan, 0.35)
                        opacity: 0
                        scale: 1
                    }
                    Rectangle {
                        anchors.centerIn: parent
                        width: 6; height: 6; radius: 3
                        color: root.cCyan
                    }
                    // Heartbeat: one soft ping every 1.6 s, only while a loop runs
                    // and the chip is visible; none at all with reducedMotion.
                    SequentialAnimation {
                        running: root.running && chip.visible && !root.reducedMotion
                        loops: Animation.Infinite
                        ParallelAnimation {
                            NumberAnimation { target: halo; property: "scale"; from: 1; to: 2.2; duration: 900; easing.type: Easing.OutCubic }
                            SequentialAnimation {
                                NumberAnimation { target: halo; property: "opacity"; from: 0.9; to: 0; duration: 900; easing.type: Easing.OutCubic }
                            }
                        }
                        PauseAnimation { duration: 700 }
                        onRunningChanged: if (!running) { halo.opacity = 0; halo.scale = 1 }
                    }
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text: root.hintText
                    color: root.cDim
                    font.family: root.fontSans
                    font.pixelSize: 13
                }
            }
        }
    }
}
