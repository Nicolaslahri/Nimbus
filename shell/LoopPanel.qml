import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Detail panel opened from the loops pill. One card per running loop.
// Self-contained: colours come from `theme` (defaults = Nimbus palette), no shell root needed.
// Feed it the `loops` array from the {"ev":"loops"} snapshot; it only emits signals, the host
// forwards them to the daemon.
Rectangle {
    id: panel

    // ---- data in
    property var loops: []                 // [{id,name,kind,label,state,speed,elapsed_s,remaining_s,adjustable,limits[],icon,detail}]
    property bool reducedMotion: false
    property bool demo: false              // show sample loops (for renders and layout work)
    readonly property var items: demo ? sampleLoops : (loops || [])
    readonly property int count: items.length

    // ---- theme (same tokens as the shell root)
    property var theme: ({
        glassHi: "#1b1d30", hairline: "#24ffffff", cyan: "#83e4fa", violet: "#bdaaff",
        ink: "#f5f5ff", dim: "#b0b4ce", danger: "#ff899c",
        sans: Qt.platform.os === "windows" ? "Segoe UI" : "Google Sans Flex"
    })
    readonly property color cInk: theme.ink || "#f5f5ff"
    readonly property color cDim: theme.dim || "#b0b4ce"
    readonly property color cCyan: theme.cyan || "#83e4fa"
    readonly property color cViolet: theme.violet || "#bdaaff"
    readonly property color cDanger: theme.danger || "#ff899c"
    readonly property color cHair: theme.hairline || "#24ffffff"
    readonly property string sans: theme.sans || "sans-serif"
    property bool symbols: Qt.fontFamilies().indexOf("Material Symbols Rounded") >= 0

    // ---- signals out
    signal adjustRequested(string id, string op)   // op: faster | slower | reverse | more | less
    signal pauseRequested(string id)
    signal resumeRequested(string id)
    signal stopRequested(string id)
    signal stopAllRequested()
    signal closeRequested()

    property int selectedIndex: 0
    readonly property var selectedLoop: count > 0 ? items[Math.min(selectedIndex, count - 1)] : null
    property int maxListHeight: 440

    Layout.fillWidth: true
    implicitWidth: 640
    implicitHeight: body.implicitHeight + 32
    radius: 24
    border.width: 1
    border.color: cHair
    gradient: Gradient {
        GradientStop { position: 0; color: "#22243a" }
        GradientStop { position: 1; color: "#171927" }
    }
    focus: true
    activeFocusOnTab: true
    Accessible.name: "Running loops"
    onCountChanged: if (selectedIndex >= count) selectedIndex = Math.max(0, count - 1)
    onVisibleChanged: if (visible) { enter.restart(); forceActiveFocus() }
    NumberAnimation { id: enter; target: panel; property: "opacity"; from: 0; to: 1; duration: 170 }

    // ---- helpers
    function fmt(sec) {
        var s = Math.max(0, Math.round(Number(sec) || 0))
        var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60
        var rr = (r < 10 ? "0" : "") + r
        return h > 0 ? h + ":" + (m < 10 ? "0" : "") + m + ":" + rr : m + ":" + rr
    }
    function speedText(v) {
        if (v === undefined || v === null || v === "") return ""
        if (typeof v === "number") return (Math.round(v * 100) / 100) + "x"
        return String(v)
    }
    function limitsOf(l) {
        var a = (l && l.limits) ? l.limits : []
        var out = []
        for (var i = 0; i < a.length; ++i) if (a[i]) out.push(String(a[i]))
        // The snapshot carries no limits list: state the one limit it does tell us.
        if (out.length === 0 && l && l.remaining_s !== undefined && l.remaining_s !== null && !isNaN(Number(l.remaining_s)))
            out.push("Time runs out in " + fmt(l.remaining_s))
        out.push("You say stop, press Esc, or tap Stop")
        return out
    }
    function fraction(l) {
        if (!l || l.remaining_s === undefined || l.remaining_s === null) return 0
        var e = Number(l.elapsed_s) || 0, r = Number(l.remaining_s)
        if (isNaN(r) || r < 0) return 0
        return (e + r) > 0 ? Math.min(1, e / (e + r)) : 0
    }
    function isPaused(l) { return !!l && l.state === "paused" }
    // The daemon snapshot has no `adjustable` flag: a loop with a numeric speed can be adjusted.
    function canAdjust(l) {
        if (!l) return false
        if (l.adjustable !== undefined && l.adjustable !== null) return l.adjustable === true
        return typeof l.speed === "number" && l.speed > 0
    }
    function toggleSelectedPause() {
        var l = selectedLoop
        if (!l) return
        if (isPaused(l)) resumeRequested(l.id); else pauseRequested(l.id)
    }
    function adjustSelected(op) {
        var l = selectedLoop
        if (l && canAdjust(l)) adjustRequested(l.id, op)
    }

    Keys.onPressed: function (e) {
        if (count === 0) {
            if (e.key === Qt.Key_Escape) { closeRequested(); e.accepted = true }
            return
        }
        if (e.key === Qt.Key_Up) selectedIndex = Math.max(0, selectedIndex - 1)
        else if (e.key === Qt.Key_Down) selectedIndex = Math.min(count - 1, selectedIndex + 1)
        else if (e.key === Qt.Key_Space) toggleSelectedPause()
        else if (e.key === Qt.Key_Delete || e.key === Qt.Key_Backspace) { if (selectedLoop) stopRequested(selectedLoop.id) }
        else if (e.key === Qt.Key_Plus || e.key === Qt.Key_Equal) adjustSelected("faster")
        else if (e.key === Qt.Key_Minus || e.key === Qt.Key_Underscore) adjustSelected("slower")
        else if (e.key === Qt.Key_R) adjustSelected("reverse")
        else if (e.key === Qt.Key_Escape) closeRequested()
        else return
        e.accepted = true
    }

    readonly property var sampleLoops: [
        { id: "L1", name: "Scroll", kind: "scroll", label: "Scrolling slowly", state: "running", speed: 1.5,
          elapsed_s: 125, remaining_s: 1675, adjustable: true, icon: "swap_vert",
          detail: "nimbus.dev - Changelog",
          limits: ["Stops after 30:00", "Stops when you move the mouse or press a key",
                   "Stops when you switch tabs", "Stops at the end of the page"] },
        { id: "L2", name: "Refresh", kind: "refresh", label: "Refreshing every 30 s", state: "paused", speed: "30 s",
          elapsed_s: 640, remaining_s: 28160, adjustable: false, icon: "refresh",
          detail: "Price check",
          limits: ["Stops after 8:00:00", "Stops when the tab closes"] },
        { id: "L3", name: "Awake", kind: "keep_awake", label: "Keeping the PC awake", state: "running", speed: null,
          elapsed_s: 3010, remaining_s: 25790, adjustable: false, icon: "bolt",
          limits: [] }
    ]

    // ---- small shared pieces
    component Sym: Text {
        property string glyph
        property string fb: ""
        text: panel.symbols ? glyph : fb
        font.family: panel.symbols ? "Material Symbols Rounded" : panel.sans
        font.pixelSize: 18
        color: panel.cDim
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }

    // The one button: same look as NimbusButton (quiet / selected tint / primary), self-contained.
    component Btn: Button {
        id: b
        property string symbol
        property string fallback
        property string hint
        property bool selected: false
        property bool primary: false
        property color accent: panel.cCyan
        property int iconSize: 18
        property int size: 32
        hoverEnabled: true
        implicitWidth: Math.max(size, row.implicitWidth + 20)
        implicitHeight: size
        padding: 6
        Accessible.name: hint || text
        ToolTip.visible: hovered && hint !== "" && !down
        ToolTip.delay: 550
        ToolTip.text: hint
        scale: down ? 0.96 : 1
        Behavior on scale { NumberAnimation { duration: 90 } }
        HoverHandler { cursorShape: Qt.PointingHandCursor }
        background: Rectangle {
            radius: b.primary ? height / 2 : 10
            color: b.primary ? (b.hovered ? Qt.lighter(b.accent, 1.1) : b.accent)
                 : b.selected ? Qt.alpha(b.accent, b.hovered ? 0.22 : 0.13)
                 : b.hovered ? "#19ffffff" : "transparent"
            border.color: b.visualFocus ? panel.cInk : "transparent"
            Behavior on color { ColorAnimation { duration: 120 } }
        }
        contentItem: Item {
            RowLayout {
                id: row
                anchors.centerIn: parent
                spacing: 6
                readonly property color ink: b.primary ? "#121929" : b.selected ? b.accent
                                          : (b.hovered || b.text) ? panel.cInk : panel.cDim
                Text {
                    visible: text !== ""
                    text: panel.symbols ? b.symbol : b.fallback
                    font.family: panel.symbols ? "Material Symbols Rounded" : panel.sans
                    font.pixelSize: b.iconSize
                    color: row.ink
                }
                Text {
                    visible: text !== ""
                    text: b.text
                    textFormat: Text.PlainText
                    font.family: panel.sans
                    font.pixelSize: 13
                    font.weight: Font.Medium
                    color: row.ink
                }
            }
        }
    }

    ColumnLayout {
        id: body
        x: 16; y: 16
        width: parent.width - 32
        spacing: 12

        // ---- header
        RowLayout {
            Layout.fillWidth: true
            spacing: 10
            Rectangle {
                Layout.preferredWidth: 8; Layout.preferredHeight: 8; radius: 4
                color: panel.count > 0 ? panel.cCyan : panel.cDim
                SequentialAnimation on opacity {
                    running: panel.visible && panel.count > 0 && !panel.reducedMotion
                    loops: Animation.Infinite
                    NumberAnimation { to: 0.45; duration: 900; easing.type: Easing.InOutSine }
                    NumberAnimation { to: 1; duration: 900; easing.type: Easing.InOutSine }
                }
            }
            Text {
                Layout.fillWidth: true
                text: panel.count === 0 ? "Loops" : panel.count === 1 ? "1 loop running" : panel.count + " loops running"
                textFormat: Text.PlainText
                font.family: panel.sans; font.pixelSize: 15; font.weight: Font.DemiBold
                color: panel.cInk
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            Btn {
                visible: panel.count > 1
                text: "Stop all"; symbol: "stop_circle"; fallback: "■"
                selected: true; accent: panel.cDanger; size: 34
                hint: "Stop every loop"
                onClicked: panel.stopAllRequested()
            }
            Btn {
                symbol: "close"; fallback: "×"; hint: "Close"
                onClicked: panel.closeRequested()
            }
        }

        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: panel.cHair }

        // ---- empty state
        Text {
            visible: panel.count === 0
            Layout.fillWidth: true
            Layout.topMargin: 6; Layout.bottomMargin: 10
            text: "Nothing running. Say: keep scrolling slowly."
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
            font.family: panel.sans; font.pixelSize: 14
            color: panel.cDim
        }

        // ---- cards
        Flickable {
            id: flick
            visible: panel.count > 0
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(cards.implicitHeight, panel.maxListHeight)
            contentWidth: width
            contentHeight: cards.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}

            ColumnLayout {
                id: cards
                width: flick.width
                spacing: 10
                Repeater {
                    // Count, not data: 1 Hz snapshots update cards in place instead of
                    // rebuilding them (no flicker, clicks never land on a dying card).
                    model: panel.count
                    delegate: Rectangle {
                        id: card
                        required property int index
                        readonly property var d: panel.items[index] || ({})
                        readonly property bool sel: index === panel.selectedIndex
                        readonly property bool paused: panel.isPaused(d)
                        readonly property bool canAdjust: panel.canAdjust(d)
                        readonly property color tone: paused ? panel.cViolet : panel.cCyan
                        readonly property string spd: panel.speedText(d.speed)
                        Layout.fillWidth: true
                        implicitHeight: inner.implicitHeight + 28
                        radius: 20
                        border.width: 1
                        border.color: sel ? Qt.alpha(tone, 0.55) : panel.cHair
                        Behavior on border.color { ColorAnimation { duration: 160 } }
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(card.tone, card.sel ? 0.13 : 0.06)) }
                            GradientStop { position: 1; color: "#fa181a2b" }
                        }
                        Accessible.name: (d.name || d.kind) + ", " + (paused ? "paused" : "running")
                        opacity: 0
                        Component.onCompleted: opacity = 1
                        Behavior on opacity { NumberAnimation { duration: panel.reducedMotion ? 0 : 160 } }
                        TapHandler { onTapped: { panel.selectedIndex = card.index; panel.forceActiveFocus() } }

                        ColumnLayout {
                            id: inner
                            x: 16; y: 14
                            width: parent.width - 32
                            spacing: 12

                            // title row
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 12
                                Rectangle {
                                    Layout.preferredWidth: 40; Layout.preferredHeight: 40; radius: 14
                                    color: Qt.alpha(card.tone, 0.14)
                                    border.color: Qt.alpha(card.tone, 0.28)
                                    Sym {
                                        anchors.centerIn: parent
                                        glyph: d.icon || "autorenew"
                                        fb: "↻"
                                        font.pixelSize: 22
                                        color: card.tone
                                    }
                                }
                                ColumnLayout {
                                    Layout.fillWidth: true
                                    spacing: 2
                                    RowLayout {
                                        spacing: 8
                                        Text {
                                            Layout.fillWidth: true
                                            text: d.name || d.kind || "Loop"
                                            textFormat: Text.PlainText
                                            font.family: panel.sans; font.pixelSize: 17; font.weight: Font.DemiBold
                                            color: panel.cInk
                                            elide: Text.ElideRight
                                        }
                                        Rectangle {
                                            visible: card.paused
                                            implicitWidth: pausedLbl.implicitWidth + 16; implicitHeight: 22; radius: 11
                                            color: Qt.alpha(panel.cViolet, 0.16)
                                            Text {
                                                id: pausedLbl
                                                anchors.centerIn: parent
                                                text: "Paused"
                                                font.family: panel.sans; font.pixelSize: 12; font.weight: Font.Medium
                                                color: panel.cViolet
                                            }
                                        }
                                    }
                                    Text {
                                        Layout.fillWidth: true
                                        text: (d.label || d.kind || "") + (d.detail ? "  ·  " + d.detail : "")
                                        textFormat: Text.PlainText
                                        font.family: panel.sans; font.pixelSize: 13
                                        color: panel.cDim
                                        elide: Text.ElideRight
                                    }
                                }
                                Btn {
                                    symbol: card.paused ? "play_arrow" : "pause"
                                    fallback: card.paused ? "▶" : "❚❚"
                                    text: card.paused ? "Resume" : "Pause"
                                    selected: true; accent: card.tone; size: 36
                                    onClicked: card.paused ? panel.resumeRequested(d.id) : panel.pauseRequested(d.id)
                                }
                                Btn {
                                    symbol: "stop"; fallback: "■"; text: "Stop"
                                    selected: true; accent: panel.cDanger; size: 36
                                    onClicked: panel.stopRequested(d.id)
                                }
                            }

                            // time and progress
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 6
                                RowLayout {
                                    Layout.fillWidth: true
                                    Text {
                                        text: panel.fmt(d.elapsed_s)
                                        font.family: panel.sans; font.pixelSize: 13; font.features: { "tnum": 1 }
                                        color: panel.cInk
                                    }
                                    Text {
                                        text: "elapsed"
                                        font.family: panel.sans; font.pixelSize: 13
                                        color: panel.cDim
                                    }
                                    Item { Layout.fillWidth: true }
                                    Text {
                                        text: panel.fmt(d.remaining_s)
                                        font.family: panel.sans; font.pixelSize: 13; font.features: { "tnum": 1 }
                                        color: Number(d.remaining_s) < 60 ? "#ffc986" : panel.cInk
                                    }
                                    Text {
                                        text: "left"
                                        font.family: panel.sans; font.pixelSize: 13
                                        color: panel.cDim
                                    }
                                }
                                Rectangle {
                                    Layout.fillWidth: true
                                    implicitHeight: 6; radius: 3; color: "#20ffffff"
                                    Accessible.role: Accessible.ProgressBar
                                    Accessible.name: "Time used"
                                    Rectangle {
                                        height: parent.height; radius: 3
                                        width: parent.width * panel.fraction(d)
                                        Behavior on width { NumberAnimation { duration: 340; easing.type: Easing.OutCubic } }
                                        gradient: Gradient {
                                            orientation: Gradient.Horizontal
                                            GradientStop { position: 0; color: Qt.darker(card.tone, 1.3) }
                                            GradientStop { position: 1; color: card.tone }
                                        }
                                    }
                                }
                            }

                            // speed controls
                            RowLayout {
                                visible: card.canAdjust
                                Layout.fillWidth: true
                                spacing: 8
                                Text {
                                    text: "Speed"
                                    font.family: panel.sans; font.pixelSize: 13
                                    color: panel.cDim
                                }
                                Item { Layout.fillWidth: true }
                                Btn {
                                    symbol: "remove"; fallback: "−"; iconSize: 24; size: 44
                                    selected: true; accent: card.tone; hint: "Slower"
                                    onClicked: panel.adjustRequested(d.id, "slower")
                                }
                                Text {
                                    Layout.preferredWidth: 76
                                    horizontalAlignment: Text.AlignHCenter
                                    text: card.spd !== "" ? card.spd : "–"
                                    font.family: panel.sans; font.pixelSize: 21; font.weight: Font.Bold
                                    font.features: { "tnum": 1 }
                                    color: panel.cInk
                                    elide: Text.ElideRight
                                }
                                Btn {
                                    symbol: "add"; fallback: "+"; iconSize: 24; size: 44
                                    selected: true; accent: card.tone; hint: "Faster"
                                    onClicked: panel.adjustRequested(d.id, "faster")
                                }
                                Item { Layout.preferredWidth: 6 }
                                Btn {
                                    symbol: "swap_vert"; fallback: "↕"; hint: "Reverse"
                                    onClicked: panel.adjustRequested(d.id, "reverse")
                                }
                                Btn {
                                    text: "A bit less"; hint: "A bit less"
                                    onClicked: panel.adjustRequested(d.id, "less")
                                }
                                Btn {
                                    text: "A bit more"; hint: "A bit more"
                                    onClicked: panel.adjustRequested(d.id, "more")
                                }
                            }

                            // why it will stop
                            ColumnLayout {
                                Layout.fillWidth: true
                                spacing: 3
                                Text {
                                    text: "It will stop when"
                                    font.family: panel.sans; font.pixelSize: 12; font.weight: Font.Medium
                                    color: panel.cDim
                                }
                                Repeater {
                                    model: panel.limitsOf(card.d)
                                    delegate: RowLayout {
                                        id: lim
                                        required property string modelData
                                        Layout.fillWidth: true
                                        spacing: 8
                                        Rectangle {
                                            Layout.preferredWidth: 4; Layout.preferredHeight: 4; radius: 2
                                            color: Qt.alpha(card.tone, 0.8)
                                        }
                                        Text {
                                            Layout.fillWidth: true
                                            text: lim.modelData
                                            textFormat: Text.PlainText
                                            wrapMode: Text.Wrap
                                            font.family: panel.sans; font.pixelSize: 13
                                            color: panel.cDim
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // ---- key hints
        Text {
            visible: panel.count > 0
            Layout.fillWidth: true
            text: "↑ ↓ select  ·  + − speed  ·  Space pause  ·  Del stop"
            font.family: panel.sans; font.pixelSize: 12
            color: panel.cDim
            opacity: 0.8
        }
    }
}
