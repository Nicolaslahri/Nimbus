pragma ComponentBehavior: Bound
// Shared cards for the desktop bar and live activity island.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Controls

Item {
    id: card
    required property var ui      // the shell root: palette, fonts, send()
    property var d: null          // the card data from the daemon
    property bool solid: false    // nearly opaque (the island, over busy windows)
    readonly property string kind: d ? d.type : ""
    signal action(string what, var arg)

    readonly property bool hovered: hover.hovered
    HoverHandler { id: hover }
    onVisibleChanged: if (visible && d) appear.restart()
    onKindChanged: if (visible && kind) appear.restart()
    onDChanged: now = Date.now() / 1000
    readonly property bool counting: !!(d && d.countdown)
    readonly property bool power: counting && !d.lens   // a power countdown is red; the phone-lens one is cyan
    readonly property color tone: (d && d.tone === "violet") ? ui.violet : (d && d.tone) ? d.tone : ({
        weather: "#92d6ff", media: "#f5add9", timer: ui.cyan, reminder: ui.violet,
        ring: "#ffca82", calc: "#9debd0", convert: "#9debd0", notes: "#ffd18c", maker: "#ffd18c",
        shot: "#91e7c0", answer: ui.violet, actions: ui.cyan, watch: card.d && card.d.alert ? "#ffca82" : "#9ad9a6",
        camcheck: ui.cyan, sketch: "#c1a6ff", reframe: "#91e7c0", break: "#9debd0", posture: "#9debd0"
    })[kind] || (power ? ui.danger : ui.cyan)
    ParallelAnimation {
        id: appear
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: 0.95; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }
    implicitWidth: 640
    implicitHeight: body.implicitHeight + 36

    readonly property color tile: ui.wash
    readonly property color tileLine: ui.washLine
    property real now: Date.now() / 1000
    Timer { running: card.visible && (card.kind === "timer" || card.kind === "reminder" || card.kind === "media" || card.kind === "info"); interval: 250; repeat: true; onTriggered: card.now = Date.now() / 1000 }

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
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop {
                position: 0
                color: Qt.tint(card.ui.cardTop, Qt.alpha(card.tone, 0.13))
            }
            GradientStop { position: 1; color: card.solid ? card.ui.cardSolid : Qt.alpha(card.ui.cardTop, 0.98) }
        }
        border.color: card.ui.hairline
    }
    // Keep power cancellation separate from an ordinary card dismissal.
    MouseArea { anchors.fill: parent; enabled: !card.power && card.kind !== "job"; onClicked: card.action("dismiss", null) }

    Loader {
        id: body
        x: 18; y: 18; width: parent.width - 36
        sourceComponent: ({ weather: weatherC, timer: timerC, reminder: reminderC, media: mediaC, system: systemC,
                            calc: calcC, convert: convertC, shot: shotC, notes: notesC, info: infoC, translate: translateC, answer: answerC, break: breakC, posture: infoC,
                            job: jobC, ring: ringC, actions: actionsC, watch: watchC, camcheck: camcheckC, sketch: sketchC, maker: makerC, reframe: reframeC, camera_ledger: ledgerC })[card.kind === "info" && card.d && card.d.original !== undefined ? "translate" : card.kind] || infoC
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

    // ---------------------------------------------------------------- pieces
    component Sym: Text {
        property real size: 22
        font.family: "Material Symbols Rounded"; font.pixelSize: size; color: card.ui.ink
    }
    component Label: Text {
        property real size: 14
        property bool bold: false
        font.family: card.ui.sans; font.pixelSize: size; font.weight: bold ? Font.DemiBold : Font.Normal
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
        color: Qt.alpha(card.tone, 0.12)
        border.color: Qt.alpha(card.tone, 0.28)
        Sym { anchors.centerIn: parent; text: parent.glyph; color: card.tone; size: 32 }
    }
    component Meter: Rectangle {
        id: meter
        required property real value
        property color tint: card.tone
        Layout.fillWidth: true; implicitHeight: 6; radius: height / 2; color: card.ui.washLine
        Rectangle {
            width: parent.width * Math.max(0, Math.min(1, meter.value))
            height: parent.height; radius: height / 2
            gradient: Gradient {
                orientation: Gradient.Horizontal
                GradientStop { position: 0; color: Qt.darker(meter.tint, 1.3) }
                GradientStop { position: 1; color: meter.tint }
            }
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
                    Label { text: card.d.cond; size: 18; bold: true; Layout.fillWidth: true }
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
                    property real fraction: Math.max(0, Math.min(1, timerRow.remain / Math.max(1, card.d.total)))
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
                Label { text: card.d.label || "Timer"; bold: true; Layout.fillWidth: true; color: card.tone }
                Label {
                    text: card.clock(timerRow.remain); size: 44; bold: true; font.features: { "tnum": 1 }
                    color: timerRow.remain < 60 ? card.ui.warn : card.ui.ink
                }
                Label { text: "Ends at " + Qt.formatTime(new Date(card.d.ends * 1000), "h:mm AP"); size: 13; color: card.ui.dim }
            }
            Action { symbol: "stop"; text: "Cancel timer"; onClicked: card.action("cancel_timer", card.d.id) }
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
                Label { text: card.d.kind === "timer" ? "Time’s up" : "Reminder"; color: card.tone; bold: true }
                Label { text: card.d.label || "Timer complete"; size: 24; bold: true; Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 3 }
            }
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
                        gradient: Gradient {
                            GradientStop { position: 0; color: card.tone }
                            GradientStop { position: 1; color: card.ui.violet }
                        }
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
                Heading { icon: "graphic_eq"; caption: card.d.playing ? "Now playing" : "Paused" }
                Label { text: card.d.title || "Unknown track"; size: 21; bold: true; Layout.fillWidth: true }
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
            spacing: 20
            Rectangle {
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
                spacing: 10; Layout.fillWidth: true
                Heading { icon: "check_circle"; caption: "Screenshot saved and copied" }
                Label { text: shot.path.split("/").pop(); size: 17; bold: true; Layout.fillWidth: true; elide: Text.ElideMiddle }
                RowLayout {
                    spacing: 8
                    Action { symbol: "open_in_new"; text: "Open"; primary: true; onClicked: card.action("open", card.d.path) }
                    Action { symbol: "folder"; text: "Show folder"; onClicked: card.action("open", shot.path.substring(0, shot.path.lastIndexOf("/"))) }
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
                ScrollText { value: card.d ? card.d.text || "" : ""; limit: 160 }
                Label { visible: !!(card.d && card.d.footer); text: card.d ? card.d.footer || "" : ""; size: 12; color: card.ui.dim; Layout.fillWidth: true }
                // Scan preview: a data URI held in memory by the camera feature, never a file.
                Image {
                    visible: !!(card.d && card.d.preview)
                    source: card.d && card.d.preview ? card.d.preview : ""
                    Layout.preferredWidth: 160; Layout.preferredHeight: 110
                    fillMode: Image.PreserveAspectFit; asynchronous: true; sourceSize.width: 320
                }
                // Buttons a feature put on the card: [{label, icon, what, arg}], sent back through card.action.
                Flow {
                    visible: !!(card.d && card.d.actions && card.d.actions.length)
                    Layout.fillWidth: true; spacing: 8
                    Repeater {
                        model: card.d && card.d.actions ? card.d.actions : []
                        Action {
                            required property var modelData
                            text: modelData.label; symbol: modelData.icon || ""
                            onClicked: card.action(modelData.what, modelData.arg)
                        }
                    }
                }
                Meter { visible: card.counting; value: card.counting ? info.remaining / card.d.countdown : 0 }
            }
            Action { visible: card.counting; symbol: "stop"; text: "Cancel"; primary: true; onClicked: card.action(card.d.lens ? "cancel_lens" : "cancel_power", null) }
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
