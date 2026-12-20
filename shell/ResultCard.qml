pragma ComponentBehavior: Bound
// Shared cards for the desktop bar and live activity island.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Controls

Item {
    id: card
    required property var ui      // the shell root: palette, fonts, send()
    property var d: null          // the card data from the daemon
    property real popFrom: 0.95   // start scale of the pop-in (lower when it grows out of the orb)
    property bool solid: false    // nearly opaque (the island, over busy windows)
    readonly property string kind: d ? d.type : ""
    signal action(string what, var arg)

    readonly property bool hovered: hover.hovered
    HoverHandler { id: hover }
    // Keyboard: Tab lands on the card (then its buttons), Esc dismisses it. Power countdowns and jobs keep their own
    // controls, so Esc does nothing there.
    activeFocusOnTab: true
    property int focusReason: Qt.OtherFocusReason   // Items do not report why they got focus; the ring shows when a host sets Tab/Backtab here
    readonly property bool ringed: activeFocus && (focusReason === Qt.TabFocusReason || focusReason === Qt.BacktabFocusReason)
    Accessible.role: Accessible.Pane
    Accessible.name: summary
    Accessible.description: "Press Escape to dismiss"
    Keys.onReturnPressed: if (kind === "shot" && d && d.path) card.action("open", d.path)  // Enter opens a screenshot card
    Keys.onEscapePressed: event => {
        if (!power && kind !== "job") action("dismiss", null)
        else event.accepted = false
    }
    readonly property string summary: {
        const x = d || ({})
        switch (kind) {
        case "weather": return "Weather" + (x.place ? " in " + x.place : "") + ": " + x.temp + " degrees, " + (x.cond || "")
        case "timer": return (x.label || "Timer") + ", " + clock(x.ends - now) + " left"
        case "reminder": return "Reminder: " + (x.label || "")
        case "ring": return x.kind === "timer" ? "Time is up: " + (x.label || "") : "Reminder: " + (x.label || "")
        case "media": return (x.playing ? "Now playing: " : "Paused: ") + (x.title || "Unknown track") + (x.artist ? ", " + x.artist : "")
        case "system": return x.title || "System usage"
        case "calc": return x.expr + " equals " + x.result
        case "convert": return x.from + " is " + x.to
        case "shot": return "Screenshot saved"
        case "notes": return x.title || "Notes"
        case "answer": return (x.q ? x.q + ": " : "") + (x.text || "")
        case "job": return (x.label || "Video") + ", " + (x.stage || "")
        default: return (x.title || "Nimbus") + (x.text ? ": " + x.text : "")
        }
    }
    onVisibleChanged: if (visible && d) appear.restart()
    onKindChanged: if (visible && kind) appear.restart()
    onDChanged: now = Date.now() / 1000
    readonly property color scamTone: !d ? ui.cyan : d.level === "scam" ? "#ff6b6b" : d.level === "suspicious" ? "#ffb454" : d.level === "ok" ? "#6fe3a1" : ui.cyan
    readonly property bool counting: !!(d && d.countdown)
    readonly property bool power: counting && !d.lens   // a power countdown is red; the phone-lens one is cyan
    readonly property color tone: (d && d.tone === "violet") ? ui.violet : (d && d.tone) ? d.tone : ({
        weather: "#92d6ff", media: "#f5add9", timer: ui.cyan, reminder: ui.violet,
        ring: "#ffca82", calc: "#9debd0", convert: "#9debd0", notes: "#ffd18c", journal: "#a9b8ff", sticky: "#ffe27a", maker: "#ffd18c",
        shot: "#91e7c0", clip: "#ff9ec2", answer: ui.violet, reply: ui.violet, audio: "#8fd3ff", widget: "#83e4fa", translation: "#9ad7ff", home: "#ffd18c",
        region: "#9fb4ff",
        table: "#9debd0", palette: "#f5add9", scam: scamTone, scamguard: ui.danger, timeline: "#9fb4ff", timeline_confirm: ui.danger,
        actions: ui.cyan, watch: card.d && card.d.alert ? "#ffca82" : "#9ad9a6", camcheck: ui.cyan, sketch: "#c1a6ff", reframe: "#91e7c0", break: "#9debd0", posture: "#9debd0",
        job_scheduled: ui.cyan, job_countdown: ui.cyan, job_result: "#80e3bc", job_held: "#ffca89", job_missed: "#ffca89"
    })[kind] || (power ? ui.danger : ui.cyan)
    ParallelAnimation {
        id: appear
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: card.popFrom; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }
    implicitWidth: 640
    implicitHeight: body.implicitHeight + 36

    readonly property color tile: ui.wash
    readonly property color tileLine: ui.washLine
    property real now: Date.now() / 1000
    Timer { running: card.visible && (card.kind === "job_countdown" || card.kind === "timer" || card.kind === "reminder" || card.kind === "media" || card.kind === "info"); interval: 250; repeat: true; onTriggered: card.now = Date.now() / 1000 }

    function clock(s) {
        s = Math.max(0, Math.round(s))
        const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60
        const pad = n => (n < 10 ? "0" : "") + n
        return h ? h + ":" + pad(m) + ":" + pad(x) : pad(m) + ":" + pad(x)
    }
    function wicon(name) { return name || "cloud" }
    function wcolor(name) {
        name = name || ""
        return name.indexOf("clear_day") >= 0 || name.indexOf("partly_cloudy_day") >= 0 ? "#ffd84d"
             : name.indexOf("night") >= 0 ? "#c9d2ff" : name.indexOf("rain") >= 0 || name.indexOf("thunder") >= 0 ? "#7cc4ff"
             : "#e8ecf7"
    }

    Rectangle {
        anchors.fill: parent; radius: 22
        // One flat surface with a faint wash of the card's colour: a gradient across it bands on dark panels.
        color: card.ui.hc ? "#000000" : Qt.tint(card.solid ? "#151724" : "#f6181a2b", Qt.alpha(card.tone, 0.07))
        border.width: card.ringed || card.ui.hc ? 2 : 1
        border.color: card.ringed ? card.ui.ink : card.ui.hairline
    }
    // Keep power cancellation separate from an ordinary card dismissal.
    MouseArea { anchors.fill: parent; enabled: !card.power && card.kind !== "job" && card.kind !== "widget" && card.kind !== "job_countdown" && card.kind !== "scamguard"; onClicked: card.action("dismiss", null) }

    Loader {
        id: body
        x: 18; y: 18; width: parent.width - 36
        sourceComponent: ({ weather: weatherC, timer: timerC, reminder: reminderC, media: mediaC, system: systemC,
                            calc: calcC, convert: convertC, shot: shotC, clip: clipC, notes: notesC, journal: journalC, sticky: stickyC, info: infoC, answer: answerC, reply: replyC, translation: translationC, region: regionC, translate: translateC, break: breakC, posture: infoC,
                            job: jobC, ring: ringC, helper: helperC, audio: audioC, widget: widgetC, home: homeC, actions: actionsC, watch: watchC, camcheck: camcheckC, sketch: sketchC, maker: makerC, reframe: reframeC, camera_ledger: ledgerC,
                            job_countdown: schedCountdownC, job_scheduled: schedNoticeC,
                            job_result: schedNoticeC, job_held: schedNoticeC, job_missed: schedNoticeC,
                            palette: paletteC, table: tableC, scam: scamC, scamguard: scamGuardC,
                            timeline: timelineC, timeline_confirm: tlConfirmC })[card.kind === "info" && card.d && card.d.original !== undefined ? "translate" : card.kind] || infoC
    }

    Component {
        id: ledgerC
        CameraLedger {
            ui: card.ui
            payload: card.d
            tone: card.tone
        }
    }

    Component {
        id: jobC
        Loader {   // video jobs and "set up a repo" jobs have different bodies
            sourceComponent: card.d && card.d.kind === "repo_setup" ? repoJobC : mediaJobC
        }
    }
    Component {
        id: mediaJobC
        JobCard {
            objectName: "jobcard"
            ui: card.ui
            payload: card.d
            onAction: (what, arg) => card.ui.toClient({cmd: "job", what: what, id: arg})
        }
    }
    Component {
        id: repoJobC
        RepoJobCard {
            ui: card.ui
            payload: card.d
            onAction: (what, arg) => what === "dismiss" ? card.action("dismiss", null) : card.ui.toClient({cmd: "job", what: what, id: arg})
        }
    }

    Component {
        id: widgetC
        WidgetCard {
            ui: card.ui
            d: card.d
            onAction: (what, arg) => card.action(what, arg)
        }
    }

    // Scheduler cards (scheduler/ui.py): the buttons go out as {cmd:"card", what:"job_*", arg:<job id>}.
    Component {
        id: schedCountdownC
        JobCountdownCard {
            ui: card.ui; payload: card.d; now: card.now; tone: card.tone
            onAction: (what, arg) => card.action(what, arg)
        }
    }
    Component {
        id: schedNoticeC
        JobNoticeCard {
            ui: card.ui; payload: card.d; tone: card.tone
            onAction: (what, arg) => card.action(what, arg)
        }
    }

    // ---------------------------------------------------------------- pieces
    component Sym: Text {
        property real size: 22
        Accessible.ignored: true  // icon glyphs are decoration; the card's own name says what it is
        font.family: "Material Symbols Rounded"; font.pixelSize: Math.round(size * card.ui.fs); color: card.ui.ink
    }
    component Label: Text {
        property real size: 14
        property bool bold: false
        font.family: card.ui.sans; font.pixelSize: Math.round(size * card.ui.fs); font.weight: bold ? Font.DemiBold : Font.Normal
        textFormat: Text.PlainText
        color: card.ui.ink; elide: Text.ElideRight
    }
    component Action: NimbusButton {
        ui: card.ui
        accent: card.tone
        selected: true
        implicitHeight: 36
    }
    component Copy: Action {
        required property string value
        text: "Copy"; symbol: "content_copy"
        onClicked: card.action("copy", value)
    }
    component Heading: RowLayout {
        required property string icon
        required property string caption
        Layout.fillWidth: true
        spacing: 7
        Sym { text: parent.icon; color: card.tone; size: 18 }
        Label {
            Layout.fillWidth: true; text: parent.caption
            color: card.tone; bold: true; size: 13
        }
    }
    component Medallion: Rectangle {
        required property string glyph
        implicitWidth: 68; implicitHeight: 68; radius: 22
        color: card.ui.hc ? "#000000" : Qt.alpha(card.tone, 0.12)   // high contrast: pure black, the border carries the shape
        border.color: card.ui.hc ? card.ui.ink : Qt.alpha(card.tone, 0.28)
        border.width: card.ui.hc ? 2 : 1
        Sym { anchors.centerIn: parent; text: parent.glyph; color: card.ui.hc ? card.ui.ink : card.tone; size: 32 }
    }
    component Meter: Rectangle {
        id: meter
        required property real value
        property color tint: card.tone
        Layout.fillWidth: true; implicitHeight: 6; radius: height / 2; color: card.ui.washLine
        Rectangle {
            width: parent.width * Math.max(0, Math.min(1, meter.value))
            height: parent.height; radius: height / 2
            color: meter.tint
            Behavior on width { NumberAnimation { duration: 340; easing.type: Easing.OutCubic } }
        }
    }
    component ScrollText: Flickable {
        id: area
        required property string value
        property int limit: 220
        Layout.fillWidth: true
        implicitHeight: Math.min(limit, contentHeight)
        contentHeight: paragraph.implicitHeight
        boundsBehavior: Flickable.StopAtBounds
        clip: true
        onValueChanged: contentY = 0
        Controls.ScrollBar.vertical: Controls.ScrollBar {}
        Label {
            id: paragraph
            text: area.value; width: area.width - 12; size: 15
            wrapMode: Text.Wrap; elide: Text.ElideNone; lineHeight: 1.22
        }
    }

    Component {
        id: weatherC
        ColumnLayout {
            spacing: 14
            RowLayout {
                spacing: 16
                Item {
                    implicitWidth: 94; implicitHeight: 94
                    Rectangle {
                        anchors.centerIn: parent; width: 90; height: 90; radius: 45
                        color: Qt.alpha(sky.color, 0.09)
                    }
                    Sym {
                        id: sky
                        anchors.centerIn: parent; text: card.wicon(card.d.icon)
                        size: 64; color: card.wcolor(card.d.icon)
                        SequentialAnimation on anchors.verticalCenterOffset {
                            running: sky.visible; loops: Animation.Infinite
                            NumberAnimation { from: -3; to: 3; duration: 1900; easing.type: Easing.InOutSine }
                            NumberAnimation { from: 3; to: -3; duration: 1900; easing.type: Easing.InOutSine }
                        }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 0
                    Heading { icon: "location_on"; caption: (card.d.title ? card.d.title + " · " : "") + card.d.place }
                    Label { text: card.d.temp + "°"; size: 54; bold: true }
                }
                ColumnLayout {
                    spacing: 7; Layout.preferredWidth: 205
                    Label { text: card.d.cond; size: 18; bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2 }
                    Label { text: "↑ " + card.d.high + "°    ↓ " + card.d.low + "°"; color: card.tone; bold: true }
                    Label {
                        visible: !card.d.title; size: 13; color: card.ui.dim
                        text: "Feels like " + card.d.feels + "°  ·  " + card.d.wind + " km/h"
                    }
                }
            }
            // The daemon supplies current hourly readings even for a tomorrow request.
            RowLayout {
                visible: !card.d.title && (card.d.hours || []).length > 0
                spacing: 8
                Repeater {
                    model: card.d.hours || []
                    Rectangle {
                    id: hour
                        required property var modelData
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        implicitHeight: 46; radius: 14; color: card.tile; border.color: card.tileLine
                        RowLayout {
                            anchors.centerIn: parent; spacing: 10
                            Label { text: hour.modelData.t; size: 13; color: card.ui.dim }
                            Sym { text: card.wicon(hour.modelData.icon); size: 21; color: card.wcolor(hour.modelData.icon) }
                            Label { text: hour.modelData.temp + "°"; size: 15; bold: true }
                        }
                    }
                }
            }
        }
    }

    Component {
        id: timerC
        RowLayout {
            id: timerRow
            spacing: 20
            readonly property real remain: card.d ? card.d.ends - card.now : 0
            Item {
                implicitWidth: 106; implicitHeight: 106
                Canvas {
                    anchors.fill: parent
                    property real fraction: Math.max(0, Math.min(1, timerRow.remain / Math.max(1, (card.d && card.d.total) || 1)))
                    onFractionChanged: requestPaint()
                    onPaint: {
                        const c = getContext("2d")
                        c.reset()
                        c.translate(53, 53)
                        c.lineCap = "round"
                        for (let i = 0; i < 60; i++) {
                            c.strokeStyle = i < fraction * 60 ? card.ui.cyan : card.ui.tickOff
                            c.lineWidth = i % 5 ? 2 : 3
                            c.beginPath(); c.moveTo(0, -49); c.lineTo(0, i % 5 ? -44 : -40); c.stroke()
                            c.rotate(Math.PI / 30)
                        }
                    }
                }
                Sym { anchors.centerIn: parent; text: "timer"; size: 32; color: card.tone }
            }
            ColumnLayout {
                spacing: 1; Layout.fillWidth: true
                Label { text: (card.d && card.d.label) || "Timer"; bold: true; Layout.fillWidth: true; color: card.tone }
                Label {
                    text: card.clock(timerRow.remain); size: 44; bold: true; font.features: { "tnum": 1 }
                    color: timerRow.remain < 60 ? card.ui.warn : card.ui.ink
                }
                Label { text: "Ends at " + Qt.formatTime(new Date((card.d ? card.d.ends : 0) * 1000), "h:mm AP"); size: 13; color: card.ui.dim }
            }
            Action { symbol: "stop"; text: "Cancel timer"; onClicked: { if (card.d) card.action("cancel_timer", card.d.id) } }
        }
    }

    Component {
        id: reminderC
        RowLayout {
            spacing: 18
            Rectangle {
                implicitWidth: 82; implicitHeight: 90; radius: 18; color: card.tile; border.color: card.tileLine
                ColumnLayout {
                    anchors.centerIn: parent; spacing: 0
                    Label { text: Qt.formatDate(new Date(card.d.at * 1000), "MMM").toUpperCase(); color: card.tone; bold: true; Layout.alignment: Qt.AlignHCenter }
                    Label { text: Qt.formatDate(new Date(card.d.at * 1000), "d"); size: 33; bold: true; Layout.alignment: Qt.AlignHCenter }
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 6
                Heading { icon: "notifications"; caption: "Reminder  ·  " + Qt.formatTime(new Date(card.d.at * 1000), "h:mm AP") }
                Label { text: card.d.label || "Reminder"; size: 22; bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 3 }
                Label { text: "In " + card.clock(card.d.at - card.now); color: card.ui.dim; font.features: { "tnum": 1 } }
            }
            Action { text: "Cancel"; symbol: "close"; onClicked: card.action("cancel_timer", card.d.id) }
        }
    }

    Component {
        id: ringC
        RowLayout {
            spacing: 18
            Item {
                implicitWidth: 96; implicitHeight: 96
                Rectangle {
                    anchors.centerIn: parent; width: 64; height: 64; radius: 32
                    color: "transparent"; border.color: card.tone
                    opacity: Math.max(0, (1.5 - scale) * 1.5)
                    NumberAnimation on scale { from: 0.93; to: 1.5; duration: 1350; loops: Animation.Infinite }
                }
                Sym {
                    anchors.centerIn: parent; text: card.d.kind === "timer" ? "alarm" : "notifications_active"
                    size: 40; color: card.tone
                    SequentialAnimation on rotation {
                        loops: Animation.Infinite
                        NumberAnimation { to: 14; duration: 90 }
                        NumberAnimation { to: -14; duration: 180 }
                        NumberAnimation { to: 0; duration: 90 }
                        PauseAnimation { duration: 990 }
                    }
                }
            }
            ColumnLayout {
                spacing: 5; Layout.fillWidth: true
                Label { text: card.d.kind === "timer" ? "Time’s up" : (card.d.kind === "alarm" ? "Alarm" : "Reminder"); color: card.tone; bold: true }
                Label { text: card.d.label || "Timer complete"; size: 24; bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 3 }
            }
            Action { visible: !!card.d.snooze; symbol: "snooze"; text: "Snooze 10 min"; onClicked: card.action("rem_snooze", card.d.id) }
            Action { symbol: "check"; text: "Dismiss"; primary: true; onClicked: card.action("dismiss", null) }
        }
    }

    Component {
        id: mediaC
        RowLayout {
            id: music
            spacing: 20
            readonly property real position: Math.max(0, Math.min(card.d.len || 0,
                (card.d.pos || 0) + (card.d.playing ? card.now - (card.d.t0 || card.now) : 0)))
            Rectangle {
                implicitWidth: 148; implicitHeight: 148; radius: 20; color: "#191726"
                border.color: card.tileLine
                Item {
                    anchors.centerIn: parent; width: 132; height: 132
                    visible: art.status !== Image.Ready
                    RotationAnimation on rotation {
                        running: true; paused: !card.d.playing || art.status === Image.Ready || !music.visible
                        from: 0; to: 360; duration: 10000; loops: Animation.Infinite
                    }
                    Repeater {
                        model: 10
                        Rectangle {
                            required property int index
                            anchors.centerIn: parent
                            width: 130 - index * 8; height: width; radius: width / 2
                            color: index ? "transparent" : "#10101e"
                            border.color: index % 2 ? "#403449" : "#2b2538"
                        }
                    }
                    Rectangle {
                        anchors.centerIn: parent; width: 52; height: 52; radius: 26
                        color: card.tone
                        Rectangle { anchors.centerIn: parent; width: 9; height: 9; radius: 5; color: "#171625" }
                    }
                    Rectangle { x: 63; y: 8; width: 6; height: 6; radius: 3; color: card.tone }
                }
                Image {
                    id: art; anchors.fill: parent; anchors.margins: 7
                    source: card.d.art || ""; fillMode: Image.PreserveAspectCrop; clip: true
                    asynchronous: true; sourceSize.width: 300
                    opacity: status === Image.Ready ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 200 } }
                }
            }
            ColumnLayout {
                spacing: 5; Layout.fillWidth: true
                Heading {
                    icon: "graphic_eq"
                    caption: (card.d.playing ? "Now playing" : "Paused")
                             + (({ spotify: " · Spotify", ytmusic: " · YouTube Music", youtube: " · YouTube", jellyfin: " · Jellyfin",
                                   plex: " · Plex", music: " · Apple Music" })[card.d.source || ""] || "")
                }
                Label { text: card.d.title || "Unknown track"; size: 21; bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                Label { text: card.d.artist || card.d.player || ""; color: card.ui.dim; Layout.fillWidth: true }
                RowLayout {
                    Layout.fillWidth: true; spacing: 10; visible: card.d.len > 0
                    Label { text: card.clock(music.position); size: 12; color: card.ui.dim }
                    Meter { value: card.d.len ? music.position / card.d.len : 0 }
                    Label { text: card.clock(card.d.len || 0); size: 12; color: card.ui.dim }
                }
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 4; spacing: 14
                    Action { symbol: "skip_previous"; fallback: "⏮"; hint: "Previous track"; selected: false; iconSize: 24; onClicked: card.action("media", "previous") }
                    Action {
                        symbol: card.d.playing ? "pause" : "play_arrow"; fallback: card.d.playing ? "Ⅱ" : "▶"
                        hint: card.d.playing ? "Pause" : "Play"
                        primary: true; implicitHeight: 44; implicitWidth: 44; iconSize: 26
                        onClicked: card.action("media", "toggle")
                    }
                    Action { symbol: "skip_next"; fallback: "⏭"; hint: "Next track"; selected: false; iconSize: 24; onClicked: card.action("media", "next") }
                    Action {
                        visible: !!card.d.can_like
                        symbol: "favorite"; fallback: "♥"; hint: "Like this song"; selected: false; iconSize: 22
                        onClicked: card.action("media", "like")
                    }
                }
            }
        }
    }

    Component {
        id: systemC
        ColumnLayout {
            spacing: 12
            Heading { icon: "monitor_heart"; caption: card.d.title || "System usage" }
            ListView {
                id: readings
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 264)
                clip: true; spacing: 8
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                model: card.d.rows || []
                delegate: Rectangle {
                    id: reading
                    required property var modelData
                    required property int index
                    readonly property color hue: [card.ui.cyan, card.ui.violet, "#8ce4c1", "#ffd093"][index % 4]
                    width: readings.width - 10; height: 52; radius: 14; color: card.tile
                    RowLayout {
                        anchors.fill: parent; anchors.margins: 12; spacing: 12
                        Sym { text: reading.modelData.icon; size: 22; color: reading.hue }
                        Label { text: reading.modelData.label; Layout.preferredWidth: 130; bold: true }
                        Meter { value: reading.modelData.pct / 100; tint: reading.hue }
                        ColumnLayout {
                            Layout.preferredWidth: 124; Layout.maximumWidth: 124; spacing: 1
                            Label { text: reading.modelData.pct + "%"; bold: true; color: reading.hue; Layout.alignment: Qt.AlignRight }
                            Label {
                                visible: text !== reading.modelData.pct + "%"
                                text: reading.modelData.text; size: 12; color: card.ui.dim
                                horizontalAlignment: Text.AlignRight; Layout.alignment: Qt.AlignRight
                            }
                        }
                    }
                }
            }
        }
    }

    // The PC helper (pchelper.py): meter rows, findings with a level colour, and buttons. A button on a card that
    // would close a program or delete files only asks; the confirm card it opens holds the real "Yes".
    Component {
        id: helperC
        ColumnLayout {
            id: helper
            spacing: 10
            readonly property var rows: card.d.rows || []
            readonly property var findings: card.d.findings || []
            readonly property var actions: card.d.actions || []
            function levelColor(l) {
                return l === "bad" ? card.ui.danger : l === "warn" ? "#ffca82" : l === "ok" ? "#8ce4c1" : card.ui.dim
            }
            function levelIcon(l) {
                return l === "bad" ? "error" : l === "warn" ? "warning" : l === "ok" ? "check_circle" : "info"
            }
            Heading { icon: card.d.icon || "build"; caption: card.d.title || "PC helper" }
            ListView {
                id: hrows
                visible: helper.rows.length > 0
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 270)
                clip: true; spacing: 6
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                model: helper.rows
                delegate: Rectangle {
                    id: hrow
                    required property var modelData
                    required property int index
                    readonly property bool plain: !!modelData.plain
                    readonly property color hue: modelData.level ? helper.levelColor(modelData.level) : [card.ui.cyan, card.ui.violet, "#8ce4c1", "#ffd093"][index % 4]
                    width: hrows.width - 10; height: 42; radius: 12; color: card.tile
                    RowLayout {
                        anchors.fill: parent; anchors.margins: 10; spacing: 10
                        Sym { text: hrow.modelData.icon || "circle"; size: 20; color: hrow.hue }
                        Label { text: hrow.modelData.label; Layout.preferredWidth: hrow.plain ? 150 : 110; bold: true }
                        Meter { visible: !hrow.plain; value: (hrow.modelData.pct || 0) / 100; tint: hrow.hue }
                        Item { visible: hrow.plain; Layout.fillWidth: true }
                        Label {
                            visible: !hrow.plain; text: (hrow.modelData.pct || 0) + "%"; bold: true; color: hrow.hue
                            Layout.preferredWidth: 44; horizontalAlignment: Text.AlignRight
                        }
                        Label {
                            text: hrow.modelData.text || ""; size: 12; color: hrow.plain ? card.ui.ink : card.ui.dim
                            Layout.preferredWidth: hrow.plain ? 250 : 150; Layout.maximumWidth: hrow.plain ? 330 : 150
                            horizontalAlignment: Text.AlignRight
                        }
                    }
                }
            }
            Repeater {
                model: helper.findings
                delegate: RowLayout {
                    id: finding
                    required property var modelData
                    Layout.fillWidth: true; spacing: 8
                    Sym { text: helper.levelIcon(finding.modelData.level); size: 17; color: helper.levelColor(finding.modelData.level); Layout.alignment: Qt.AlignTop }
                    Label {
                        text: finding.modelData.text; size: 13; Layout.fillWidth: true
                        wrapMode: Text.Wrap; elide: Text.ElideNone; maximumLineCount: 4
                        color: finding.modelData.level === "info" ? card.ui.dim : card.ui.ink
                    }
                }
            }
            Flow {
                visible: helper.actions.length > 0
                Layout.fillWidth: true; spacing: 8
                Repeater {
                    model: helper.actions
                    delegate: Action {
                        required property var modelData
                        text: modelData.label; symbol: modelData.icon || ""
                        primary: !!modelData.primary
                        accent: modelData.danger ? card.ui.danger : card.tone
                        selected: !modelData.primary
                        onClicked: card.action(modelData.what, modelData.arg)
                    }
                }
            }
        }
    }

    Component {
        id: audioC
        ColumnLayout {
            id: audio
            spacing: 10
            readonly property var outs: card.d.outputs || []
            readonly property var bt: card.d.bluetooth || []
            function icon(kind) {
                return kind === "bluetooth" ? "bluetooth_audio" : kind === "headphones" ? "headphones" : kind === "hdmi" ? "tv"
                     : kind === "usb" ? "usb" : "speaker"
            }
            RowLayout {
                Heading { icon: "volume_up"; caption: card.d.title || "Audio output" }
                Label { text: audio.outs.length + (audio.outs.length === 1 ? " output" : " outputs"); color: card.ui.dim; size: 13 }
            }
            Label { text: "No audio outputs found"; color: card.ui.dim; visible: !audio.outs.length }
            Repeater {
                model: audio.outs
                delegate: Rectangle {
                    id: out
                    required property var modelData
                    Layout.fillWidth: true; implicitHeight: 58; radius: 14
                    color: modelData.default ? Qt.alpha(card.tone, 0.12) : card.tile
                    border.color: modelData.default ? Qt.alpha(card.tone, 0.35) : card.tileLine
                    RowLayout {
                        anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 6; spacing: 10
                        Sym { text: audio.icon(out.modelData.kind); color: out.modelData.default ? card.tone : card.ui.dim; size: 22 }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 5
                            Label { text: out.modelData.name; bold: out.modelData.default; Layout.fillWidth: true; size: 14 }
                            Meter {
                                visible: out.modelData.volume !== null && out.modelData.volume !== undefined
                                value: out.modelData.muted ? 0 : (out.modelData.volume || 0) / 100
                                tint: out.modelData.default ? card.tone : card.ui.dim
                            }
                        }
                        Label {
                            visible: out.modelData.volume !== null && out.modelData.volume !== undefined
                            text: out.modelData.muted ? "muted" : out.modelData.volume + "%"
                            color: card.ui.dim; size: 12; Layout.preferredWidth: 42; horizontalAlignment: Text.AlignRight
                        }
                        Action { symbol: "remove"; fallback: "−"; hint: "Quieter"; selected: false; visible: out.modelData.volume !== null && out.modelData.volume !== undefined
                                 onClicked: card.action("audio_volume", { id: out.modelData.id, delta: -10 }) }
                        Action { symbol: "add"; fallback: "+"; hint: "Louder"; selected: false; visible: out.modelData.volume !== null && out.modelData.volume !== undefined
                                 onClicked: card.action("audio_volume", { id: out.modelData.id, delta: 10 }) }
                        Action { symbol: out.modelData.default ? "check" : "play_arrow"; fallback: out.modelData.default ? "✓" : "▶"
                                 hint: out.modelData.default ? "In use" : "Use this output"; selected: out.modelData.default
                                 enabled: !out.modelData.default
                                 onClicked: card.action("audio_default", { id: out.modelData.id }) }
                    }
                }
            }
            Label { text: "Bluetooth"; color: card.ui.dim; size: 12; bold: true; visible: audio.bt.length > 0 }
            Flow {
                Layout.fillWidth: true; spacing: 8; visible: audio.bt.length > 0
                Repeater {
                    model: audio.bt
                    delegate: Action {
                        id: btn
                        required property var modelData
                        symbol: "bluetooth"; fallback: "ᛒ"; text: modelData.name
                        selected: modelData.connected === true; primary: false
                        hint: modelData.connected ? "Disconnect" : "Connect"
                        onClicked: card.action("audio_bt", { id: btn.modelData.id })
                    }
                }
            }
        }
    }

    Component {
        id: calcC
        RowLayout {
            spacing: 18
            Medallion { glyph: "calculate" }
            ColumnLayout {
                spacing: 3; Layout.fillWidth: true
                Label { text: card.d.expr + " ="; size: 17; color: card.ui.dim; Layout.fillWidth: true }
                Label {
                    text: card.d.result; size: 44; bold: true; Layout.fillWidth: true
                    fontSizeMode: Text.HorizontalFit; minimumPixelSize: 16; font.features: { "tnum": 1 }
                }
            }
            Copy { value: String(card.d.result) }
        }
    }

    Component {
        id: convertC
        RowLayout {
            spacing: 12
            Repeater {
                model: [card.d.from, card.d.to]
                Rectangle {
                    id: unit
                    required property int index
                    required property string modelData
                    Layout.fillWidth: true; Layout.preferredWidth: 1
                    implicitHeight: 88; radius: 15
                    color: index ? Qt.alpha(card.tone, 0.1) : card.tile
                    ColumnLayout {
                        anchors.fill: parent; anchors.margins: 14; spacing: 4
                        Label { text: unit.index ? "To" : "From"; color: unit.index ? card.tone : card.ui.dim; size: 13; bold: true }
                        Label {
                            text: unit.modelData; Layout.fillWidth: true; size: 27; bold: unit.index === 1
                            fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12
                        }
                    }
                }
            }
            Copy { value: card.d.to }
        }
    }

    Component {
        id: shotC
        RowLayout {
            id: shot
            readonly property string path: card.d.path.replace(/\\/g, "/")
            property bool annotating: !!card.d.annotate
            readonly property string url: "file://" + (path.startsWith("/") ? "" : "/") + encodeURI(path).replace(/#/g, "%23").replace(/\?/g, "%3F")
            spacing: 20
            Connections { target: card; function onDChanged() { shot.annotating = !!(card.d && card.d.annotate) } }
            ShotAnnotator {
                visible: shot.annotating
                Layout.fillWidth: true; Layout.preferredHeight: 330
                ui: card.ui; source: shot.url
                onFinished: ops => { shot.annotating = false; card.action("shot_annotate", JSON.stringify({ path: card.d.path, ops: ops })) }
                onCancelled: shot.annotating = false
            }
            Rectangle {
                visible: !shot.annotating
                implicitWidth: 226; implicitHeight: 130; radius: 14; color: "#10121c"; border.color: card.tileLine
                Sym { anchors.centerIn: parent; text: "image"; color: card.ui.dim; visible: preview.status !== Image.Ready }
                Image {
                    id: preview; anchors.fill: parent; anchors.margins: 6
                    source: "file://" + (shot.path.startsWith("/") ? "" : "/") + encodeURI(shot.path).replace(/#/g, "%23").replace(/\?/g, "%3F")
                    fillMode: Image.PreserveAspectFit; asynchronous: true; sourceSize.width: 480
                    opacity: status === Image.Ready ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 220 } }
                }
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: card.action("open", card.d.path) }
            }
            ColumnLayout {
                visible: !shot.annotating
                spacing: 10; Layout.fillWidth: true
                Heading { icon: "check_circle"; caption: "Screenshot saved and copied" }
                Label { text: shot.path.split("/").pop(); size: 17; bold: true; Layout.fillWidth: true; elide: Text.ElideMiddle }
                RowLayout {
                    spacing: 8
                    Action { symbol: "open_in_new"; text: "Open"; primary: true; onClicked: card.action("open", card.d.path) }
                    Action { symbol: "draw"; text: "Annotate"; onClicked: shot.annotating = true }
                    Action { symbol: "content_copy"; text: "Copy"; onClicked: card.action("shot_copy", card.d.path) }
                    Action { symbol: "folder"; text: "Show folder"; onClicked: card.action("open", shot.path.substring(0, shot.path.lastIndexOf("/"))) }
                }
            }
        }
    }

    Component {
        id: stickyC
        StickyBoard {
            ui: card.ui
            payload: card.d
            tone: card.tone
            onAct: arg => card.action("sticky", arg)
        }
    }

    Component {
        id: timelineC
        ColumnLayout {
            id: tl
            spacing: 12
            Heading { icon: "history"; caption: card.d.label ? "Screen timeline, " + card.d.label : "Screen timeline" }
            GridLayout {
                columns: 3; columnSpacing: 12; rowSpacing: 12; Layout.fillWidth: true
                Repeater {
                    model: card.d.items
                    Rectangle {
                        id: cell
                        required property var modelData
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        implicitHeight: 176; radius: 14; color: card.tile; border.color: card.tileLine; clip: true
                        ColumnLayout {
                            anchors.fill: parent; anchors.margins: 6; spacing: 4
                            Rectangle {
                                Layout.fillWidth: true; Layout.fillHeight: true; radius: 9; color: "#10121c"; clip: true
                                Image {
                                    anchors.fill: parent
                                    source: cell.modelData.thumb ? "file://" + encodeURI(cell.modelData.thumb).replace(/#/g, "%23").replace(/\?/g, "%3F") : ""
                                    fillMode: Image.PreserveAspectCrop; asynchronous: true; sourceSize.width: 360
                                }
                                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: card.action("timeline_open", cell.modelData.id) }
                            }
                            Label { text: cell.modelData.title; size: 12; bold: true; Layout.fillWidth: true; elide: Text.ElideRight }
                            RowLayout {
                                spacing: 6; Layout.fillWidth: true
                                Label { text: cell.modelData.when; size: 11; color: card.ui.dim; Layout.fillWidth: true; elide: Text.ElideRight }
                                Action { symbol: "open_in_new"; text: "Jump"; onClicked: card.action("timeline_jump", cell.modelData.id) }
                            }
                        }
                    }
                }
            }
            Label {
                visible: card.d.items.length > 0 && !!card.d.items[0].snippet
                text: card.d.items.length ? card.d.items[0].snippet : ""
                size: 12; color: card.ui.dim; Layout.fillWidth: true; elide: Text.ElideRight
            }
        }
    }

    Component {
        id: tlConfirmC
        ColumnLayout {
            spacing: 10
            Heading { icon: "delete_forever"; caption: "Delete screen timeline?" }
            Label { text: card.d.text; size: 15; Layout.fillWidth: true; wrapMode: Text.WordWrap }
            RowLayout {
                spacing: 8
                Action { symbol: "delete"; text: "Delete " + card.d.count; primary: true; onClicked: card.action("timeline_purge", null) }
                Action { symbol: "close"; text: "Keep"; onClicked: card.action("dismiss", null) }
            }
        }
    }

    Component {
        id: paletteC
        ColumnLayout {
            id: pal
            spacing: 12
            readonly property var colors: card.d.colors || []
            readonly property var cr: card.d.contrast || null
            readonly property var sims: card.d.sims || null
            Heading { icon: "palette"; caption: card.d.title || "Colour" }
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: pal.colors
                    Rectangle {
                        id: sw
                        required property var modelData
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        implicitHeight: pal.colors.length > 1 ? 54 : 72; radius: 14
                        color: sw.modelData.hex; border.color: card.tileLine
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: card.action("copy", sw.modelData.hex) }
                        Text {
                            anchors.centerIn: parent; visible: pal.colors.length > 1
                            text: sw.modelData.hex; font.pixelSize: 12; font.bold: true
                            color: Qt.color(sw.modelData.hex).hslLightness > 0.55 ? "#101218" : "#f4f5fb"
                        }
                    }
                }
            }
            // One colour: every format, each a click away from the clipboard.
            Repeater {
                model: pal.colors.length === 1 ? ["hex", "rgb", "hsl", "oklch"] : []
                RowLayout {
                    id: fmt
                    required property string modelData
                    Layout.fillWidth: true; spacing: 10
                    Label { text: fmt.modelData.toUpperCase(); size: 12; color: card.ui.dim; Layout.preferredWidth: 52 }
                    Label { text: pal.colors[0][fmt.modelData]; size: 15; bold: true; Layout.fillWidth: true }
                    Action { symbol: "content_copy"; text: ""; onClicked: card.action("copy", pal.colors[0][fmt.modelData]) }
                }
            }
            Label { visible: pal.colors.length === 1; text: pal.colors.length ? pal.colors[0].name : ""; size: 13; color: card.ui.dim }
            // Contrast of a pair.
            ColumnLayout {
                visible: !!pal.cr; spacing: 6; Layout.fillWidth: true
                Label { text: pal.cr ? pal.cr.ratio + ":1" : ""; size: 26; bold: true }
                Label {
                    Layout.fillWidth: true; wrapMode: Text.WordWrap; size: 13; color: card.ui.dim
                    text: pal.cr ? ("Text AA " + (pal.cr.wcag.aa_normal ? "pass" : "fail") + "  AAA " + (pal.cr.wcag.aaa_normal ? "pass" : "fail")
                                    + "  |  Large AA " + (pal.cr.wcag.aa_large ? "pass" : "fail") + "  AAA " + (pal.cr.wcag.aaa_large ? "pass" : "fail")
                                    + "  |  UI " + (pal.cr.wcag.ui ? "pass" : "fail")) : ""
                }
                Label { Layout.fillWidth: true; wrapMode: Text.WordWrap; size: 13; color: card.ui.dim
                        text: pal.cr ? ("APCA Lc " + pal.cr.apca + ": " + pal.cr.apca_note) : "" }
            }
            // Colour-blind previews, one row per kind.
            Repeater {
                model: pal.sims ? Object.keys(pal.sims) : []
                RowLayout {
                    id: simRow
                    required property string modelData
                    Layout.fillWidth: true; spacing: 6
                    Label { text: simRow.modelData; size: 12; color: card.ui.dim; Layout.preferredWidth: 104 }
                    Repeater {
                        model: pal.sims[simRow.modelData]
                        Rectangle {
                            required property string modelData
                            Layout.fillWidth: true; Layout.preferredWidth: 1; implicitHeight: 22; radius: 7
                            color: modelData; border.color: card.tileLine
                        }
                    }
                }
            }
            RowLayout {
                spacing: 8
                Action { symbol: "content_copy"; text: pal.colors.length > 1 ? "Copy all" : "Copy hex"; primary: true
                         onClicked: card.action("copy", pal.colors.map(c => c.hex).join(", ")) }
            }
        }
    }

    Component {
        id: clipC
        RowLayout {
            id: clipRow
            property bool armed: false
            readonly property string path: card.d.path.replace(/\\/g, "/")
            spacing: 20
            Rectangle {
                implicitWidth: 120; implicitHeight: 130; radius: 14; color: "#10121c"; border.color: card.tileLine
                Sym { anchors.centerIn: parent; text: "videocam"; size: 40; color: card.tone }
                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: card.action("open", card.d.path) }
            }
            ColumnLayout {
                spacing: 10; Layout.fillWidth: true
                Heading { icon: "check_circle"; caption: "Clipped" + (card.d.game ? " · " + card.d.game : "") }
                Label { text: card.d.title || clipRow.path.split("/").pop(); size: 17; bold: true; Layout.fillWidth: true; elide: Text.ElideMiddle }
                Label { text: clipRow.path.split("/").pop(); color: card.ui.dim; size: 12; Layout.fillWidth: true; elide: Text.ElideMiddle }
                RowLayout {
                    spacing: 8
                    Action { symbol: "play_arrow"; text: "Open"; primary: true; onClicked: card.action("open", card.d.path) }
                    Action { symbol: "movie_edit"; text: "Premiere"; onClicked: card.action("clip_premiere", card.d.path) }
                    Action { symbol: "folder"; text: "Folder"; onClicked: card.action("open", card.d.folder) }
                    Action {
                        symbol: "delete"; text: clipRow.armed ? "Really delete?" : "Delete"
                        onClicked: {
                            if (clipRow.armed) card.action("clip_delete", { path: card.d.path, confirm: true })
                            else { clipRow.armed = true; disarm.restart() }
                        }
                    }
                    Timer { id: disarm; interval: 4000; onTriggered: clipRow.armed = false }
                }
            }
        }
    }

    Component {
        id: notesC
        ColumnLayout {
            spacing: 10
            RowLayout {
                Heading { icon: card.d.icon || "sticky_note_2"; caption: card.d.title || (card.d.added ? "Note saved" : "Your notes") }
                Label { text: items.count + (items.count === 1 ? " item" : " items"); color: card.ui.dim; size: 13 }
            }
            Label { text: "No notes yet"; color: card.ui.dim; visible: !items.count }
            ListView {
                id: items
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 258)
                clip: true; spacing: 6; model: card.d.items || []
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                delegate: Rectangle {
                    id: entry
                    required property var modelData
                    required property int index
                    width: items.width - 10; height: note.implicitHeight + 20; radius: 12
                    color: index === 0 && card.d.added ? Qt.alpha(card.tone, 0.12) : card.tile
                    Label { x: 12; y: 11; text: String(entry.index + 1).padStart(2, "0"); size: 12; bold: true; color: card.tone }
                    Label { id: note; x: 44; y: 10; width: parent.width - 96; text: entry.modelData; wrapMode: Text.Wrap; elide: Text.ElideNone }
                    Action {
                        anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                        symbol: "content_copy"; fallback: "⧉"; hint: "Copy note"; selected: false
                        onClicked: card.action("copy", note.text)
                    }
                }
            }
        }
    }

    // What Nimbus changed: one row per change with its own revert button, and "Undo all" for a whole task.
    Component {
        id: journalC
        ColumnLayout {
            spacing: 10
            RowLayout {
                Heading { icon: "history"; caption: card.d.title || "What I changed" }
                Action {
                    visible: !!card.d.can_undo_all; symbol: "undo"; text: "Undo all"; primary: true
                    onClicked: card.action("journal_undo_task", card.d.task)
                }
            }
            Label { text: "Nothing changed lately"; color: card.ui.dim; visible: !changes.count }
            ListView {
                id: changes
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 258)
                clip: true; spacing: 6; model: card.d.items || []
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    width: changes.width - 10; height: Math.max(48, what.implicitHeight + 24); radius: 12
                    color: card.tile
                    opacity: row.modelData.undone ? 0.5 : 1
                    Sym { x: 12; anchors.verticalCenter: parent.verticalCenter; text: row.modelData.icon || "history"; color: card.tone; size: 20 }
                    Label {
                        id: what; x: 44; width: parent.width - 150; anchors.verticalCenter: parent.verticalCenter
                        text: row.modelData.text + "  ·  " + (row.modelData.undone ? "undone" : row.modelData.when)
                        wrapMode: Text.Wrap; elide: Text.ElideNone; size: 14
                    }
                    Action {
                        anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                        visible: !row.modelData.undone; symbol: "undo"; text: "Undo"; selected: false
                        onClicked: card.action("journal_undo", row.modelData.id)
                    }
                }
            }
        }
    }
    // Face track from camera/features/reframe_track.py: keyframe count and span as a mini timeline, a sketch (or a still) of
    // the crop path, and the buttons. Numbers only: the sketch is drawn from the keyframes, no frame is shown unless the
    // user pressed Preview path.
    Component {
        id: reframeC
        ColumnLayout {
            id: rf
            readonly property var pts: card.d.path || []
            readonly property real span: Math.max(0.001, card.d.duration || card.d.end || 1)
            readonly property string folder: (card.d.json_path || "").substring(0, (card.d.json_path || "").lastIndexOf("/"))
            spacing: 12
            Heading { icon: card.d.icon || "crop_portrait"; caption: "Face track  \u00b7  " + card.d.aspect + "  \u00b7  " + card.d.name }
            RowLayout {
                spacing: 18
                Rectangle {
                    implicitWidth: 226; implicitHeight: 130; radius: 14; color: "#10121c"; border.color: card.tileLine; clip: true
                    Image {
                        id: still; anchors.fill: parent; anchors.margins: 6
                        visible: !!card.d.preview && status === Image.Ready
                        source: card.d.preview ? "file://" + encodeURI(card.d.preview) : ""
                        fillMode: Image.PreserveAspectFit; asynchronous: true; sourceSize.width: 480; cache: false
                    }
                    Canvas {
                        id: sketch
                        anchors.fill: parent; anchors.margins: 6
                        visible: !still.visible
                        onPaint: {
                            const g = getContext("2d"); g.reset()
                            const W = width, H = height, c = card.d.crop || { w: 0.3, h: 1 }
                            g.strokeStyle = Qt.rgba(1, 1, 1, 0.14); g.lineWidth = 1; g.strokeRect(0.5, 0.5, W - 1, H - 1)
                            const P = rf.pts
                            if (!P.length) return
                            const box = i => ({ x: (P[i][1] - c.w / 2) * W, y: (P[i][2] - c.h / 2) * H, w: c.w * W, h: c.h * H })
                            const b = box(0), e = box(P.length - 1)
                            g.fillStyle = Qt.alpha(card.tone, 0.12); g.fillRect(b.x, b.y, b.w, b.h)
                            g.strokeStyle = Qt.alpha(card.tone, 0.5); g.strokeRect(e.x, e.y, e.w, e.h)
                            g.strokeStyle = card.tone; g.lineWidth = 2; g.lineJoin = "round"; g.beginPath()
                            for (let i = 0; i < P.length; i++) { const x = P[i][1] * W, y = P[i][2] * H; if (i) g.lineTo(x, y); else g.moveTo(x, y) }
                            g.stroke()
                        }
                        Connections { target: card; function onDChanged() { sketch.requestPaint() } }
                        Component.onCompleted: requestPaint()
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true; spacing: 10
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: 52; radius: 12; color: card.tile; border.color: card.tileLine
                        Label { x: 12; y: 8; text: card.d.keys + (card.d.keys === 1 ? " keyframe" : " keyframes"); size: 14; bold: true }
                        Label {
                            anchors.right: parent.right; anchors.rightMargin: 12; y: 9
                            text: card.clock(card.d.start) + " to " + card.clock(card.d.end); size: 13; color: card.ui.dim
                        }
                        Rectangle { x: 12; y: 36; width: parent.width - 24; height: 2; radius: 1; color: "#20ffffff" }
                        Repeater {
                            model: rf.pts
                            Rectangle {
                                required property var modelData
                                x: 12 + (parent.width - 24) * Math.min(1, modelData[0] / rf.span) - 2; y: 33; width: 4; height: 8; radius: 2
                                color: card.tone
                            }
                        }
                    }
                    Label {
                        Layout.fillWidth: true; text: card.d.text || ""; size: 13; color: card.ui.dim
                        wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight; visible: text !== ""
                    }
                    RowLayout {
                        spacing: 8
                        Action { visible: card.d.state === "ready" || card.d.state === "applied"; symbol: "timeline"; text: "Apply to timeline"; primary: true; onClicked: card.action("reframe_apply", card.d.id) }
                        Action { visible: card.d.state === "ready" || card.d.state === "applied"; symbol: "route"; text: "Preview path"; onClicked: card.action("reframe_preview", card.d.id) }
                        Action { visible: card.d.state === "confirm_save"; symbol: "save"; text: "Save JSON"; primary: true; onClicked: card.action("reframe_save", card.d.id) }
                        Action { visible: card.d.state === "confirm_save"; symbol: "close"; text: "Cancel"; onClicked: card.action("dismiss", null) }
                        Action { visible: card.d.state === "saved"; symbol: "folder"; text: "Show folder"; primary: true; onClicked: card.action("open", rf.folder) }
                    }
                }
            }
        }
    }

    Component {
        id: infoC
        RowLayout {
            id: info
            readonly property real remaining: card.counting ? Math.max(0, card.d.countdown - (card.now - card.d.t0)) : 0
            spacing: 18
            Medallion { glyph: card.d ? card.d.icon || "info" : "info" }
            ColumnLayout {
                spacing: 5; Layout.fillWidth: true
                Label {
                    text: !card.d ? "" : card.counting ? card.d.title.replace(/\d+[ \u00a0]s$/, Math.ceil(info.remaining) + "\u00a0s") : card.d.title || ""
                    size: card.d && card.d.icon === "schedule" ? 38 : 23; bold: true; Layout.fillWidth: true
                    wrapMode: Text.Wrap; maximumLineCount: 2
                }
                ScrollText { value: card.d ? (card.d.recording ? card.clock(card.now - card.d.started) + " · " : "") + (card.d.text || "") : ""; limit: 160 }
                Label { visible: !!(card.d && card.d.footer); text: card.d ? card.d.footer || "" : ""; size: 12; color: card.ui.dim; Layout.fillWidth: true }
                // Scan preview: a data URI held in memory by the camera feature, never a file.
                Image {
                    visible: !!(card.d && card.d.preview)
                    source: card.d && card.d.preview ? card.d.preview : ""
                    Layout.preferredWidth: 160; Layout.preferredHeight: 110
                    fillMode: Image.PreserveAspectFit; asynchronous: true; sourceSize.width: 320
                }
                Meter { visible: card.counting; value: card.counting ? info.remaining / card.d.countdown : 0 }
            }
            Action { visible: card.counting; symbol: "stop"; text: "Cancel"; primary: true; onClicked: card.action(card.d.lens ? "cancel_lens" : "cancel_power", null) }
            // buttons a card asks for (recording: Mark, Stop; a call offer: Not now, Record)
            Repeater {
                model: card.d && card.d.actions ? card.d.actions : []
                Action {
                    required property var modelData
                    required property int index
                    symbol: modelData.symbol || modelData.icon || ""; text: modelData.label || ""
                    primary: index === (card.d.actions.length - 1)
                    onClicked: card.action(modelData.what, modelData.arg === undefined ? null : modelData.arg)
                }
            }
        }
    }

    Component {
        id: homeC
        RowLayout {
            spacing: 18
            Medallion { glyph: card.d.icon || "home" }
            ColumnLayout {
                spacing: 5; Layout.fillWidth: true
                Heading { icon: "home"; caption: "Home" }
                Label { text: card.d.title || ""; size: 23; bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2 }
                Label { text: card.d.text || ""; size: 15; color: card.ui.dim; Layout.fillWidth: true }
            }
            Action {
                visible: !!card.d.toggle
                symbol: "power_settings_new"; text: card.d.on ? "Turn off" : "Turn on"; primary: true
                onClicked: card.action("ha_toggle", card.d.entity)
            }
        }
    }

    // The posture coach's break card: a quiet nudge with two buttons. Mint, like calc: calm, not a warning.
    Component {
        id: breakC
        ColumnLayout {
            spacing: 12
            RowLayout {
                spacing: 18
                Medallion { glyph: card.d ? card.d.icon || "self_improvement" : "self_improvement" }
                ColumnLayout {
                    spacing: 5; Layout.fillWidth: true
                    Label { text: card.d ? card.d.title || "Time for a break" : ""; size: 23; bold: true; Layout.fillWidth: true }
                    Label { text: card.d ? card.d.text || "" : ""; size: 14; wrapMode: Text.Wrap; elide: Text.ElideNone; lineHeight: 1.2; Layout.fillWidth: true }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                Item { Layout.fillWidth: true }
                Action { text: "Snooze 30 min"; selected: false; hint: "Hold breaks back for 30 minutes"; onClicked: card.action("posture_snooze", null) }
                Action { text: "Done"; primary: true; hint: "I took a break"; onClicked: { card.action("posture_done", null); card.action("dismiss", null) } }
            }
        }
    }

    // Lines of text where a TAB splits the item from its price: item left, price in a right-hand column.
    component Rows: ColumnLayout {
        id: rows
        required property string value
        property real size: 15
        property color tint: card.ui.ink
        property int maxLines: 12
        Layout.fillWidth: true
        spacing: 3
        Repeater {
            model: rows.value.split("\n").slice(0, rows.maxLines)
            RowLayout {
                id: rowItem
                required property string modelData
                readonly property var parts: modelData.split("\t")
                Layout.fillWidth: true; spacing: 12
                Label { Layout.fillWidth: true; text: rowItem.parts[0]; size: rows.size; color: rows.tint; wrapMode: Text.Wrap; elide: Text.ElideNone }
                Label { visible: rowItem.parts.length > 1; text: rowItem.parts.slice(1).join(" "); size: rows.size; color: rows.tint
                        Layout.alignment: Qt.AlignRight | Qt.AlignTop; font.features: { "tnum": 1 } }
            }
        }
    }

    Component {
        id: translateC
        ColumnLayout {
            spacing: 10
            Heading { icon: card.d.icon || "translate"; caption: (card.d.title || "Translation") + (card.d.lang ? " to " + card.d.lang : "") }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: orig.implicitHeight + 16; radius: 10
                color: card.tile; border.color: card.tileLine
                Rows { id: orig; x: 10; y: 8; width: parent.width - 20; value: card.d.original || ""; size: 12; tint: card.ui.dim; maxLines: 6 }
            }
            Rows { value: card.d.translation || ""; size: 15 }
            RowLayout {
                spacing: 8
                Copy { value: card.d.translation || "" }
                Action { text: "Read aloud"; symbol: "volume_up"; onClicked: card.action("read_aloud", card.d.translation || "") }
            }
            Label { text: card.d.footnote || ""; size: 12; color: card.ui.dim; Layout.fillWidth: true }
        }
    }

    Component {
        id: makerC
        ColumnLayout {
            spacing: 12
            Heading { icon: card.d.icon || "build"; caption: card.d.heading || "Maker helper" }
            Label {
                text: card.d.title || ""; size: 23; bold: true; Layout.fillWidth: true
                wrapMode: Text.Wrap; maximumLineCount: 2
            }
            ScrollText { value: card.d.text || ""; limit: 150 }
            Rectangle {
                visible: !!card.d.note
                Layout.fillWidth: true
                implicitHeight: noteText.implicitHeight + 24; radius: 14
                color: card.tile; border.color: card.tileLine
                ScrollText { id: noteText; x: 12; y: 12; width: parent.width - 24; value: card.d.note || ""; limit: 110 }
            }
            RowLayout {
                spacing: 8
                NimbusButton {
                    ui: card.ui; text: "Check"; symbol: "photo_camera"; fallback: "●"
                    accent: card.tone; primary: true; implicitHeight: 36
                    hint: "Take one picture and look at this step"
                    onClicked: card.action("maker_check", null)
                }
                NimbusButton {
                    ui: card.ui; text: "Next"; symbol: "skip_next"; fallback: "›"
                    accent: card.tone; implicitHeight: 36
                    onClicked: card.action("maker_next", null)
                }
                NimbusButton {
                    ui: card.ui; text: "End"; symbol: "stop"; fallback: "×"
                    accent: card.tone; implicitHeight: 36
                    hint: "End the session. Nothing is saved"
                    onClicked: card.action("maker_end", null)
                }
                Item { Layout.fillWidth: true }
            }
        }
    }

    Component {
        id: answerC
        ColumnLayout {
            spacing: 12
            RowLayout {
                Heading { icon: "auto_awesome"; caption: card.d.q || "Nimbus" }
                Copy { value: card.d.text }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: card.tileLine }
            ScrollText { value: card.d.text; limit: 255 }
        }
    }

    // A drafted reply: nothing is sent until Send is pressed (or "send it" is said). Edit types it into the box unsent.
    Component {
        id: replyC
        ColumnLayout {
            id: rep
            spacing: 12
            Heading { icon: "reply"; caption: card.d.q || "Reply" }
            Label { visible: !!card.d.where; text: card.d.where || ""; size: 12; color: card.ui.dim }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: Math.min(220, Math.max(64, draft.contentHeight + 20)); radius: 12
                color: card.tile; border.color: draft.activeFocus ? card.tone : card.tileLine
                Flickable {
                    anchors.fill: parent; anchors.margins: 10; clip: true
                    contentHeight: draft.contentHeight; contentWidth: width
                    Controls.TextArea.flickable: Controls.TextArea {
                        id: draft
                        text: card.d.text || ""
                        wrapMode: TextEdit.Wrap; selectByMouse: true; padding: 0
                        font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
                        background: null
                    }
                }
            }
            RowLayout {
                spacing: 8
                Action { symbol: "send"; text: "Send"; primary: true
                    onClicked: card.action("reply_send", { id: card.d.id, text: draft.text }) }
                Action { symbol: "edit"; text: "Edit"
                    onClicked: card.action("reply_edit", { id: card.d.id, text: draft.text }) }
                Action { symbol: "close"; text: "Cancel"; selected: false
                    onClicked: card.action("reply_cancel", { id: card.d.id }) }
            }
        }
    }

    // Translation: the result big, the original small under it; conversation mode adds the last few turns.
    Component {
        id: translationC
        ColumnLayout {
            spacing: 10
            RowLayout {
                Heading {
                    icon: card.d.mode === "conversation" ? "record_voice_over" : "translate"
                    caption: (card.d.mode === "conversation" ? "Interpreter  ·  " : "")
                             + (card.d.srcName || "Auto") + "  →  " + (card.d.dstName || "")
                }
                Copy { value: card.d.text }
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: card.tileLine }
            Repeater {
                model: card.d.turns || []
                delegate: ColumnLayout {
                    id: turn
                    required property var modelData
                    Layout.fillWidth: true; spacing: 0
                    Label { Layout.fillWidth: true; text: turn.modelData.original; size: 12; color: card.ui.dim; elide: Text.ElideRight }
                    Label { Layout.fillWidth: true; text: turn.modelData.text; size: 14; color: card.ui.dim; elide: Text.ElideRight }
                }
            }
            ScrollText { value: card.d.text; limit: 200 }
            Label {
                Layout.fillWidth: true; visible: !!card.d.original
                text: card.d.original; size: 12; color: card.ui.dim; elide: Text.ElideRight
            }
            Label {
                Layout.fillWidth: true; visible: !!card.d.note
                text: card.d.note || ""; size: 12; color: card.ui.danger
            }
        }
    }
    // Circle-ask: the circled crop, what Nimbus made of it, and chips (Copy text, Translate, Search web, Follow-up).
    Component {
        id: regionC
        ColumnLayout {
            spacing: 10
            RowLayout {
                Heading { icon: "crop_free"; caption: card.d.q || "Circle-ask" }
            }
            Rectangle {
                visible: !!card.d.thumb
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(thumb.implicitHeight * Math.min(1, width / Math.max(1, thumb.implicitWidth)), 150)
                radius: 10; clip: true; color: "#14ffffff"; border.color: card.tileLine
                Image {
                    id: thumb
                    anchors.fill: parent; anchors.margins: 2
                    source: card.d.thumb ? "file://" + card.d.thumb + "?" + card.d.t0 : ""
                    fillMode: Image.PreserveAspectFit; cache: false; asynchronous: true
                }
            }
            ScrollText { value: card.d.text || ""; limit: 190 }
            Flow {
                Layout.fillWidth: true; spacing: 6
                Repeater {
                    model: card.d.chips || []
                    Action {
                        required property var modelData
                        text: modelData.label; symbol: modelData.icon
                        onClicked: card.action(modelData.what, modelData.what === "region_copy" ? (card.d.copy || "") : null)
                    }
                }
            }
        }
    }

    // Side-by-side comparison of several tabs ("compare these three tabs"). Closing tabs asks first, on the card.
    Component {
        id: tableC
        ColumnLayout {
            id: tbl
            property bool sure: false
            readonly property var cols: card.d.columns || []
            readonly property var losers: card.d.losers || []
            spacing: 10
            Timer { id: unsure; interval: 6000; onTriggered: tbl.sure = false }
            RowLayout {
                Heading { icon: "table_chart"; caption: card.d.title || "Comparison" }
                Label { text: (card.d.rows || []).length + " tabs"; color: card.ui.dim; size: 13 }
            }
            Label {
                visible: !!card.d.verdict; text: card.d.verdict || ""; Layout.fillWidth: true
                wrapMode: Text.Wrap; elide: Text.ElideNone; size: 15
            }
            RowLayout {
                Layout.fillWidth: true; Layout.leftMargin: 10; Layout.rightMargin: 20; spacing: 8
                Label { text: "Tab"; Layout.preferredWidth: 150; color: card.ui.dim; size: 12; bold: true }
                Repeater {
                    model: tbl.cols
                    Label { required property string modelData; text: modelData; Layout.fillWidth: true; Layout.preferredWidth: 90; color: card.ui.dim; size: 12; bold: true }
                }
            }
            ListView {
                id: rows
                Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 230)
                clip: true; spacing: 5; model: card.d.rows || []
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                delegate: Rectangle {
                    id: line
                    required property var modelData
                    width: rows.width - 10; height: Math.max(46, rowItems.implicitHeight + 16); radius: 12
                    color: modelData.winner ? Qt.alpha(card.tone, 0.14) : card.tile
                    border.color: modelData.winner ? Qt.alpha(card.tone, 0.5) : "transparent"
                    RowLayout {
                        id: rowItems
                        x: 10; y: 8; width: parent.width - 20; spacing: 8
                        ColumnLayout {
                            Layout.preferredWidth: 150; spacing: 1
                            Label { text: (line.modelData.winner ? "★ " : "") + line.modelData.name; Layout.fillWidth: true; bold: true; size: 13 }
                            Label { text: line.modelData.url; Layout.fillWidth: true; color: card.ui.dim; size: 11 }
                        }
                        Repeater {
                            model: line.modelData.cells
                            Label { required property string modelData; text: modelData; Layout.fillWidth: true; Layout.preferredWidth: 90; size: 13; wrapMode: Text.Wrap; elide: Text.ElideNone }
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 6
                Action { symbol: "download"; text: "Save as CSV"; selected: false; onClicked: card.action("tabs_save_csv", { csv: card.d.csv }) }
                Action { symbol: "edit_note"; text: "Save as note"; selected: false; onClicked: card.action("tabs_save_note", { note: card.d.note }) }
                Item { Layout.fillWidth: true }
                Action {
                    visible: tbl.losers.length > 0
                    symbol: tbl.sure ? "check" : "tab_close"
                    text: tbl.sure ? "Yes, close " + tbl.losers.length : "Close the losers"
                    primary: tbl.sure
                    hint: tbl.sure ? "Closes: " + (card.d.loser_names || []).join(", ") : "Asks first"
                    onClicked: {
                        if (!tbl.sure) { tbl.sure = true; unsure.restart() }
                        else { tbl.sure = false; card.action("tabs_close_losers", { ids: tbl.losers, confirmed: true }) }
                    }
                }
            }
        }
    }

    // Is this a scam: red (scam), amber (suspicious) or green (nothing found), one plain sentence, reasons underneath.
    Component {
        id: scamC
        RowLayout {
            spacing: 18
            Medallion {
                glyph: card.d.level === "scam" ? "gpp_bad" : card.d.level === "suspicious" ? "warning" : card.d.level === "ok" ? "verified_user" : "help"
            }
            ColumnLayout {
                spacing: 6; Layout.fillWidth: true
                Label { text: card.d.title || ""; size: 23; bold: true; color: card.tone; Layout.fillWidth: true }
                Label {
                    text: card.d.text || ""; size: 16; Layout.fillWidth: true
                    wrapMode: Text.Wrap; elide: Text.ElideNone; maximumLineCount: 4
                }
                Repeater {
                    model: card.d.reasons || []
                    Label {
                        required property string modelData
                        text: "• " + modelData; size: 13; color: card.ui.dim; Layout.fillWidth: true
                        wrapMode: Text.Wrap; elide: Text.ElideNone; maximumLineCount: 2
                    }
                }
                Label {
                    visible: !!card.d.tip; text: card.d.tip || ""; size: 13; bold: true; Layout.fillWidth: true
                    wrapMode: Text.Wrap; elide: Text.ElideNone; maximumLineCount: 3
                }
            }
            Copy { visible: !!card.d.text; value: card.d.text || "" }
        }
    }

    // Remote-access guard: big, plain, stays until the person decides. Nimbus never sends anything by itself.
    Component {
        id: scamGuardC
        ColumnLayout {
            spacing: 12
            RowLayout {
                spacing: 18
                Medallion { glyph: "gpp_maybe" }
                ColumnLayout {
                    spacing: 6; Layout.fillWidth: true
                    Label {
                        text: card.d.title || ""; size: 24; bold: true; color: card.tone; Layout.fillWidth: true
                        wrapMode: Text.Wrap; elide: Text.ElideNone; maximumLineCount: 3
                    }
                    Label {
                        text: card.d.text || ""; size: 16; Layout.fillWidth: true
                        wrapMode: Text.Wrap; elide: Text.ElideNone; maximumLineCount: 6; lineHeight: 1.15
                    }
                }
            }
            RowLayout {
                spacing: 10; Layout.alignment: Qt.AlignRight
                Action { text: "Not now, I started it"; symbol: "check"; selected: false; onClicked: card.action("scam_ignore", card.d.key) }
                Action {
                    visible: card.d.contact === true; text: "Write to my contact"; symbol: "mail"
                    onClicked: card.action("scam_notify", card.d.key)
                }
                Action {
                    text: "End session"; symbol: "block"; primary: true
                    onClicked: card.action("scam_end", card.d.key)
                }
            }
        }
    }
    // The universal actions menu: what you selected, and the chips that fit it. Chips marked "confirm" ask first.
    Component {
        id: actionsC
        ColumnLayout {
            id: menu
            readonly property var ask: card.d && card.d.confirm ? card.d.confirm : null
            spacing: 12
            RowLayout {
                Heading { icon: menu.ask ? "help" : "bolt"; caption: card.d.title || "Actions" }
                Label { visible: !menu.ask; text: (card.d.chips || []).length + " actions"; color: card.ui.dim; size: 13 }
            }
            Label {
                Layout.fillWidth: true; text: card.d.preview || ""; color: card.ui.dim; size: 13
                wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight; visible: text !== ""
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: card.tileLine }
            Flow {
                Layout.fillWidth: true; spacing: 8; visible: !menu.ask
                Repeater {
                    model: card.d.chips || []
                    delegate: Action {
                        required property var modelData
                        text: modelData.label; symbol: modelData.icon; fallback: "•"
                        hint: modelData.confirm ? "Asks before it runs" : ""
                        onClicked: card.action("act", { id: modelData.id })
                    }
                }
            }
            RowLayout {
                visible: menu.ask !== null; spacing: 10
                Action { text: "Confirm"; symbol: "check"; fallback: "✓"; primary: true; onClicked: card.action("act", { id: menu.ask.id, confirmed: true }) }
                Action { text: "Cancel"; symbol: "close"; fallback: "×"; selected: false; onClicked: card.action("act", { id: "cancel" }) }
            }
        }
    }

    // Web watcher: wishlist rows, price alerts and price history, each with a sparkline of the prices seen.
    Component {
        id: watchC
        ColumnLayout {
            spacing: 10
            RowLayout {
                Heading { icon: card.d.icon || "visibility"; caption: card.d.title || "Wishlist" }
                Label { text: card.d.items.length + (card.d.items.length === 1 ? " page" : " pages"); color: card.ui.dim; size: 13; visible: !card.d.history }
            }
            Label {
                visible: !!card.d.note; Layout.fillWidth: true; text: card.d.note || ""
                size: 15; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            }
            ListView {
                id: rows
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(contentHeight, card.d.history ? 190 : 270)
                clip: true; spacing: 6; model: card.d.items || []
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    readonly property bool big: card.d.history
                    width: rows.width - 10; height: big ? 178 : 64; radius: 12
                    color: modelData.state === "hit" ? Qt.alpha(card.tone, 0.12) : card.tile
                    Label {
                        x: 12; y: 8; width: parent.width - 330; text: row.modelData.label; bold: true; size: 14
                    }
                    Label {
                        x: 12; y: 30; width: parent.width - 330; size: 12; color: card.ui.dim
                        text: row.modelData.host + " · " + (row.modelData.state === "error" ? "can’t read it right now"
                              : row.modelData.state === "hit" ? "done: " + row.modelData.target : row.modelData.state === "stopped" ? "stopped"
                              : "tell me on " + row.modelData.target)
                    }
                    Label {
                        visible: row.big && !!row.modelData.low; x: 12; y: 52; size: 12; color: card.ui.dim
                        text: "Lowest " + row.modelData.low + " · highest " + row.modelData.high
                    }
                    Canvas {
                        id: spark
                        readonly property var pts: row.modelData.spark || []
                        x: row.big ? 12 : parent.width - 316
                        y: row.big ? 76 : 10
                        width: row.big ? parent.width - 24 : 150
                        height: row.big ? 90 : 44
                        onPtsChanged: requestPaint()
                        onWidthChanged: requestPaint()
                        onPaint: {
                            const c = getContext("2d")
                            c.reset()
                            const p = pts
                            if (p.length < 2) return
                            let lo = Math.min.apply(null, p), hi = Math.max.apply(null, p)
                            if (hi - lo < 1e-9) { lo -= 1; hi += 1 }
                            const pad = 4
                            const px = i => pad + (width - 2 * pad) * i / (p.length - 1)
                            const py = v => height - pad - (height - 2 * pad) * (v - lo) / (hi - lo)
                            const down = p[p.length - 1] <= p[0]
                            const col = down ? "#7fe0a4" : "#ffb085"
                            c.beginPath(); c.moveTo(px(0), py(p[0]))
                            for (let i = 1; i < p.length; i++) c.lineTo(px(i), py(p[i]))
                            c.lineWidth = 2; c.lineJoin = "round"; c.strokeStyle = col; c.stroke()
                            c.lineTo(px(p.length - 1), height); c.lineTo(px(0), height); c.closePath()
                            c.fillStyle = Qt.rgba(down ? 0.5 : 1, down ? 0.88 : 0.69, down ? 0.64 : 0.52, 0.14); c.fill()
                            c.beginPath(); c.arc(px(p.length - 1), py(p[p.length - 1]), 3.2, 0, 2 * Math.PI)
                            c.fillStyle = col; c.fill()
                        }
                    }
                    Label {
                        visible: !row.big; anchors.right: parent.right; anchors.rightMargin: 118; y: 14
                        width: 150; horizontalAlignment: Text.AlignRight; text: row.modelData.value
                        bold: true; size: 17; color: row.modelData.trend === "down" ? "#7fe0a4" : row.modelData.trend === "up" ? "#ffb085" : card.ui.ink
                    }
                    Row {
                        visible: !row.big; anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
                        spacing: 2
                        Action { symbol: "open_in_new"; fallback: "↗"; hint: "Open page"; selected: false; onClicked: card.action("watch_open", row.modelData.id) }
                        Action {
                            visible: row.modelData.state !== "stopped"
                            symbol: "visibility_off"; fallback: "✕"; hint: "Stop watching"; selected: false
                            onClicked: card.action("watch_stop", row.modelData.id)
                        }
                    }
                }
            }
        }
    }

    // The pre-call camera check (camera/features/call_check.py): tips, one tile per measurement, an optional self-view.
    Component {
        id: camcheckC
        ColumnLayout {
            id: cam
            readonly property var rows: card.d && card.d.rows ? card.d.rows : []
            readonly property var tips: card.d && card.d.tips ? card.d.tips : []
            readonly property bool previewing: !!(card.d && card.d.previewing)
            spacing: 12
            Heading { icon: card.d.icon || "videocam"; caption: card.d.title || "Camera check" }
            Label {
                text: card.d.headline || ""; size: 23; bold: true; Layout.fillWidth: true
                wrapMode: Text.Wrap; maximumLineCount: 2
            }
            Repeater {
                model: cam.tips
                delegate: Label {
                    required property var modelData
                    text: modelData.text; size: 15; Layout.fillWidth: true
                    wrapMode: Text.Wrap; maximumLineCount: 2
                }
            }
            Rectangle {
                visible: cam.previewing || (!!card.d && !!card.d.preview)
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: 240; implicitHeight: 180; radius: 14; clip: true
                color: card.tile; border.color: card.tileLine
                Image {
                    anchors.fill: parent; anchors.margins: 1
                    source: card.d && card.d.preview ? card.d.preview : ""
                    fillMode: Image.PreserveAspectCrop; cache: false; asynchronous: false
                }
                Rectangle {   // the red dot says the camera is live while this tile is showing
                    x: 10; y: 10; width: 10; height: 10; radius: 5; color: card.ui.danger
                }
            }
            GridLayout {
                Layout.fillWidth: true
                columns: 2; rowSpacing: 8; columnSpacing: 8
                Repeater {
                    model: cam.rows
                    delegate: Rectangle {
                        id: camRow
                        required property var modelData
                        Layout.fillWidth: true; Layout.preferredWidth: 1
                        implicitHeight: 44; radius: 14
                        color: card.tile; border.color: card.tileLine
                        RowLayout {
                            anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; spacing: 9
                            Sym {
                                text: camRow.modelData.ok ? "check_circle" : "warning"; size: 20
                                color: camRow.modelData.ok ? "#80e3bc" : card.ui.danger
                            }
                            ColumnLayout {
                                spacing: 0; Layout.fillWidth: true
                                Label { text: camRow.modelData.label; size: 13; bold: true; Layout.fillWidth: true }
                                Label { text: camRow.modelData.value; size: 12; color: card.ui.dim; Layout.fillWidth: true }
                            }
                        }
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 8
                Item { Layout.fillWidth: true }
                NimbusButton {
                    ui: card.ui; text: "Show me"; symbol: "visibility"; fallback: "o"
                    visible: !cam.previewing
                    hint: "Show a live self-view for up to 15 seconds"
                    onClicked: card.ui.send("show me")
                }
                NimbusButton {
                    ui: card.ui; text: cam.previewing ? "Stop" : "Check again"
                    symbol: cam.previewing ? "stop" : "refresh"; fallback: "x"
                    hint: cam.previewing ? "Stop the self-view and turn the camera off" : "Look at the camera again"
                    onClicked: card.ui.send(cam.previewing ? "stop the preview" : "check my camera")
                }
            }
        }
    }

    Component {
        id: sketchC
        ColumnLayout {
            id: sketch
            readonly property var regions: card.d.regions || []
            readonly property bool asking: !!card.d.confirm
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                Heading { icon: card.d.icon || "web"; caption: card.d.title || "Sketch to page" }
                Label { text: card.d.style_label || ""; color: card.ui.dim; size: 13 }
            }
            // what Nimbus understood: the regions it found, top to bottom
            Rectangle {
                Layout.fillWidth: true; implicitHeight: found.implicitHeight + 20; radius: 12
                color: card.tile; border.color: card.tileLine
                Flow {
                    id: found
                    x: 10; y: 10; width: parent.width - 20; spacing: 6
                    Repeater {
                        model: sketch.regions
                        delegate: Rectangle {
                            required property string modelData
                            implicitWidth: chip.implicitWidth + 18; implicitHeight: 26; radius: 13
                            color: Qt.alpha(card.tone, 0.14); border.color: Qt.alpha(card.tone, 0.3)
                            Label { id: chip; anchors.centerIn: parent; text: parent.modelData; size: 13; color: card.tone }
                        }
                    }
                }
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: 128; radius: 12; color: "#101220"; border.color: card.tileLine
                visible: !sketch.asking
                Flickable {
                    id: codeView
                    anchors.fill: parent; anchors.margins: 10
                    contentWidth: codeText.implicitWidth; contentHeight: codeText.implicitHeight
                    boundsBehavior: Flickable.StopAtBounds; clip: true
                    Controls.ScrollBar.vertical: Controls.ScrollBar {}
                    Text {
                        id: codeText
                        text: card.d.code || ""; textFormat: Text.PlainText
                        font.family: "monospace"; font.pixelSize: 12; color: card.ui.dim
                    }
                }
            }
            Label {
                visible: sketch.asking; Layout.fillWidth: true; wrapMode: Text.Wrap; size: 15
                text: sketch.asking ? "Save this page to " + card.d.confirm.path + "?" : ""
            }
            RowLayout {
                spacing: 8
                visible: !sketch.asking
                Copy { value: card.d.code || "" }
                Action { symbol: "save"; text: "Save as\u2026"; onClicked: card.action("sketch_save", card.d.id) }
                Action { symbol: "open_in_new"; text: "Open preview"; onClicked: card.action("sketch_preview", card.d.id) }
            }
            RowLayout {
                spacing: 8
                visible: sketch.asking
                Action { symbol: "check"; text: "Save"; primary: true; onClicked: card.action("sketch_save_ok", card.d.id) }
                Action { symbol: "close"; text: "Cancel"; onClicked: card.action("sketch_save_cancel", card.d.id) }
            }
            Label { text: card.d.footnote || ""; color: card.ui.dim; size: 12; Layout.fillWidth: true }
        }
    }
}
