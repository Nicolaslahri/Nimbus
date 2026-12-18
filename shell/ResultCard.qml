// Result cards for instant commands: weather, timer, reminder, now playing, system, calculation, conversion,
// screenshot, notes, info, answer, ring. Look: deep navy glass with lighter inner tiles, cyan/violet accents
// (design/cards-chatgpt.png, and PixelPerch's widgets, MIT, github.com/Rover1218/PixelPerch).
import QtQuick
import QtQuick.Layouts
import Quickshell

Item {
    id: card
    required property var ui      // the shell root: palette, fonts, send()
    property var d: null          // the card data from the daemon
    property bool solid: false    // nearly opaque (the island, over busy windows)
    readonly property string kind: d ? d.type : ""
    signal action(string what, var arg)

    implicitWidth: 640
    implicitHeight: body.implicitHeight + 36

    readonly property color tile: Qt.rgba(1, 1, 1, 0.06)
    readonly property color tileLine: Qt.rgba(1, 1, 1, 0.07)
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
        return name.indexOf("clear_day") >= 0 || name.indexOf("partly_cloudy_day") >= 0 ? "#ffd84d"
             : name.indexOf("night") >= 0 ? "#c9d2ff" : name.indexOf("rain") >= 0 || name.indexOf("thunder") >= 0 ? "#7cc4ff"
             : "#e8ecf7"
    }

    Rectangle {
        anchors.fill: parent; radius: 22
        color: Qt.rgba(0.05, 0.065, 0.11, card.solid ? 0.97 : 0.86); border.color: card.ui.hairline; border.width: 1
    }
    MouseArea { anchors.fill: parent; onClicked: card.action("dismiss", null) }

    Loader {
        id: body
        x: 18; y: 18; width: parent.width - 36
        sourceComponent: ({ weather: weatherC, timer: timerC, reminder: reminderC, media: mediaC, system: systemC,
                            calc: calcC, convert: convertC, shot: shotC, notes: notesC, info: infoC, answer: answerC,
                            ring: ringC })[card.kind] || infoC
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
        color: card.ui.ink; elide: Text.ElideRight
    }
    component RoundBtn: Rectangle {
        property string icon: ""
        property bool accent: false
        signal clicked()
        width: 40; height: 40; radius: 20
        color: ma.containsMouse ? Qt.rgba(1, 1, 1, 0.14) : Qt.rgba(1, 1, 1, 0.06)
        border.color: accent ? card.ui.cyan : card.tileLine; border.width: 1
        Sym { anchors.centerIn: parent; text: parent.icon; size: 20; color: parent.accent ? card.ui.cyan : card.ui.ink }
        MouseArea { id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: parent.clicked() }
    }
    component TextBtn: Rectangle {
        property string icon: ""
        property string label: ""
        property color tint: card.ui.cyan
        signal clicked()
        implicitWidth: row.implicitWidth + 24; height: 34; radius: 10
        color: ma2.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.05)
        border.color: Qt.rgba(tint.r, tint.g, tint.b, 0.55); border.width: 1
        Row {
            id: row; anchors.centerIn: parent; spacing: 6
            Sym { text: parent.parent.icon; size: 16; anchors.verticalCenter: parent.verticalCenter }
            Label { text: parent.parent.label; size: 13; anchors.verticalCenter: parent.verticalCenter }
        }
        MouseArea { id: ma2; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: parent.clicked() }
    }
    component Bar: Rectangle {
        property real value: 0
        property color tint: card.ui.cyan
        height: 6; radius: 3; color: Qt.rgba(1, 1, 1, 0.08)
        Rectangle { width: parent.width * Math.max(0, Math.min(1, parent.value)); height: parent.height; radius: 3; color: parent.tint
                    Behavior on width { NumberAnimation { duration: 300 } } }
    }

    // ---------------------------------------------------------------- weather
    Component {
        id: weatherC
        ColumnLayout {
            spacing: 14
            RowLayout {
                Layout.fillWidth: true; spacing: 18
                ColumnLayout {
                    spacing: 0
                    Label { text: (card.d.title ? card.d.title + " · " : "") + card.d.place; size: 16; bold: true }
                    Label { text: card.d.temp + "°"; size: 58; bold: true }
                }
                Sym { text: card.wicon(card.d.icon); size: 64; color: card.wcolor(card.d.icon); Layout.alignment: Qt.AlignVCenter }
                Item { Layout.fillWidth: true }
                Rectangle { width: 1; Layout.fillHeight: true; Layout.topMargin: 8; Layout.bottomMargin: 8; color: card.tileLine }
                ColumnLayout {
                    spacing: 4; Layout.alignment: Qt.AlignVCenter
                    Label { text: card.d.cond; size: 15; bold: true }
                    Label { text: "Feels like " + card.d.feels + "°"; size: 13; color: card.ui.dim }
                    Label { text: "Wind " + card.d.wind + " km/h"; size: 13; color: card.ui.dim }
                    Label { text: card.d.low + "° – " + card.d.high + "°"; size: 13; color: card.ui.dim }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 10
                visible: (card.d.hours || []).length > 0
                Repeater {
                    model: card.d.hours || []
                    Rectangle {
                        required property var modelData
                        Layout.fillWidth: true; height: 40; radius: 12; color: card.tile; border.color: card.tileLine
                        Row {
                            anchors.centerIn: parent; spacing: 8
                            Label { text: modelData.t; size: 13; color: card.ui.dim; anchors.verticalCenter: parent.verticalCenter }
                            Sym { text: card.wicon(modelData.icon); size: 18; color: card.wcolor(modelData.icon); anchors.verticalCenter: parent.verticalCenter }
                            Label { text: modelData.temp + "°"; size: 14; bold: true; anchors.verticalCenter: parent.verticalCenter }
                        }
                    }
                }
            }
        }
    }

    // ---------------------------------------------------------------- timer
    Component {
        id: timerC
        RowLayout {
            spacing: 20
            readonly property real remain: card.d.ends - card.now
            Item {
                width: 92; height: 92
                Canvas {
                    id: ring; anchors.fill: parent
                    property real frac: Math.max(0, Math.min(1, parent.parent.remain / Math.max(1, card.d.total)))
                    onFracChanged: requestPaint()
                    onPaint: {
                        const c = getContext("2d"); c.reset()
                        c.lineWidth = 7; c.lineCap = "round"
                        c.strokeStyle = "rgba(255,255,255,0.10)"; c.beginPath(); c.arc(46, 46, 40, 0, Math.PI * 2); c.stroke()
                        c.strokeStyle = String(card.ui.cyan); c.beginPath()
                        c.arc(46, 46, 40, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); c.stroke()
                    }
                }
                Sym { anchors.centerIn: parent; text: "timer"; size: 30 }
            }
            Rectangle { width: 1; Layout.fillHeight: true; color: card.tileLine }
            ColumnLayout {
                spacing: 0; Layout.fillWidth: true
                Label { text: card.d.label || "Timer"; size: 18; bold: true }
                Label { text: card.clock(parent.parent.remain); size: 48; bold: true; font.features: { "tnum": 1 } }
            }
            RoundBtn { icon: "close"; onClicked: card.action("cancel_timer", card.d.id) }
        }
    }

    // ---------------------------------------------------------------- reminder
    Component {
        id: reminderC
        RowLayout {
            spacing: 20
            Rectangle {
                width: 84; height: 84; radius: 42; color: Qt.rgba(0.65, 0.55, 0.98, 0.16); border.color: Qt.rgba(0.65, 0.55, 0.98, 0.4)
                Sym { anchors.centerIn: parent; text: "notifications_active"; size: 38; color: card.ui.violet }
            }
            Rectangle { width: 1; Layout.fillHeight: true; color: card.tileLine }
            ColumnLayout {
                spacing: 4; Layout.fillWidth: true
                Label { text: card.d.label || "Reminder"; size: 26; bold: true; Layout.fillWidth: true }
                Label { text: "in " + card.clock(card.d.at - card.now) + " · " + (card.d.when || "").split("·").pop().trim(); size: 15; color: card.ui.dim }
            }
            RoundBtn { icon: "close"; onClicked: card.action("cancel_timer", card.d.id) }
        }
    }

    // ---------------------------------------------------------------- ring (timer / reminder going off)
    Component {
        id: ringC
        RowLayout {
            spacing: 20
            Rectangle {
                width: 84; height: 84; radius: 42; color: Qt.rgba(0.37, 0.89, 1, 0.16); border.color: card.ui.cyan
                Sym { id: bell; anchors.centerIn: parent; text: card.d.kind === "timer" ? "alarm" : "notifications_active"; size: 40; color: card.ui.cyan
                      SequentialAnimation on rotation { loops: Animation.Infinite; running: true
                          NumberAnimation { to: 14; duration: 90 } NumberAnimation { to: -14; duration: 180 } NumberAnimation { to: 0; duration: 90 }
                          PauseAnimation { duration: 600 } } }
            }
            ColumnLayout {
                spacing: 2; Layout.fillWidth: true
                Label { text: card.d.kind === "timer" ? "Time's up" : "Reminder"; size: 14; color: card.ui.dim }
                Label { text: card.d.label || "Timer done"; size: 26; bold: true; Layout.fillWidth: true }
            }
            TextBtn { icon: "check"; label: "Dismiss"; onClicked: card.action("dismiss", null) }
        }
    }

    // ---------------------------------------------------------------- now playing
    Component {
        id: mediaC
        RowLayout {
            spacing: 18
            readonly property real ppos: card.d.playing ? Math.min(card.d.len, card.d.pos + (card.now - card.d.t0)) : card.d.pos
            Rectangle {
                width: 110; height: 110; radius: 16; color: card.tile; clip: true
                Image { anchors.fill: parent; source: card.d.art || ""; fillMode: Image.PreserveAspectCrop; asynchronous: true
                        visible: status === Image.Ready }
                Sym { anchors.centerIn: parent; text: "music_note"; size: 40; color: card.ui.dim; visible: !card.d.art }
            }
            ColumnLayout {
                spacing: 6; Layout.fillWidth: true
                Label { text: card.d.title || "Unknown"; size: 19; bold: true; Layout.fillWidth: true }
                Label { text: card.d.artist || card.d.player; size: 14; color: card.ui.dim; Layout.fillWidth: true }
                Bar { Layout.fillWidth: true; Layout.topMargin: 4; value: card.d.len ? parent.parent.ppos / card.d.len : 0; visible: card.d.len > 0 }
                RowLayout {
                    Layout.fillWidth: true; visible: card.d.len > 0
                    Label { text: card.clock(parent.parent.parent.ppos); size: 12; color: card.ui.dim }
                    Item { Layout.fillWidth: true }
                    Label { text: card.clock(card.d.len); size: 12; color: card.ui.dim }
                }
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter; spacing: 14
                    RoundBtn { icon: "skip_previous"; onClicked: card.action("media", "previous") }
                    RoundBtn { icon: card.d.playing ? "pause" : "play_arrow"; accent: true; onClicked: card.action("media", "toggle") }
                    RoundBtn { icon: "skip_next"; onClicked: card.action("media", "next") }
                }
            }
        }
    }

    // ---------------------------------------------------------------- system
    Component {
        id: systemC
        ColumnLayout {
            spacing: 12
            Label { text: card.d.title || "System"; size: 13; color: card.ui.dim; visible: !!card.d.title }
            Repeater {
                model: card.d.rows || []
                RowLayout {
                    required property var modelData
                    required property int index
                    Layout.fillWidth: true; spacing: 14
                    Sym { text: modelData.icon; size: 20; color: card.ui.dim }
                    Label { text: modelData.label; size: 15; Layout.preferredWidth: 170 }
                    Bar { Layout.fillWidth: true; value: modelData.pct / 100; tint: index % 2 ? card.ui.violet : card.ui.cyan }
                    Label { text: modelData.text; size: 14; color: card.ui.dim; horizontalAlignment: Text.AlignRight; Layout.preferredWidth: 130 }
                }
            }
        }
    }

    // ---------------------------------------------------------------- calculation
    Component {
        id: calcC
        RowLayout {
            spacing: 16
            ColumnLayout {
                spacing: 0; Layout.fillWidth: true
                Label { text: card.d.expr; size: 18; color: card.ui.dim; Layout.fillWidth: true }
                Label { text: card.d.result; size: 60; bold: true; Layout.fillWidth: true; font.features: { "tnum": 1 } }
            }
            RoundBtn { icon: "content_copy"; onClicked: card.action("copy", card.d.result) }
        }
    }

    // ---------------------------------------------------------------- conversion
    Component {
        id: convertC
        Item {
            implicitHeight: 84
            Row {
                anchors.centerIn: parent; spacing: 18
                Label { text: card.d.from; size: 34; anchors.verticalCenter: parent.verticalCenter }
                Sym { text: "arrow_forward"; size: 34; color: card.ui.cyan; anchors.verticalCenter: parent.verticalCenter }
                Label { text: card.d.to; size: 38; bold: true; anchors.verticalCenter: parent.verticalCenter }
            }
            RoundBtn { anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter; icon: "content_copy"
                       onClicked: card.action("copy", card.d.to) }
        }
    }

    // ---------------------------------------------------------------- screenshot
    Component {
        id: shotC
        RowLayout {
            spacing: 18
            Rectangle {
                width: 240; height: 135; radius: 12; color: card.tile; clip: true; border.color: card.tileLine
                Image { anchors.fill: parent; anchors.margins: 1; source: "file://" + card.d.path; fillMode: Image.PreserveAspectFit
                        asynchronous: true; sourceSize.width: 480 }
            }
            ColumnLayout {
                spacing: 12; Layout.fillWidth: true
                Label { text: "Saved to Pictures · copied"; size: 15 }
                Label { text: card.d.path.split("/").pop(); size: 12; color: card.ui.dim; Layout.fillWidth: true }
                Row {
                    spacing: 10
                    TextBtn { icon: "open_in_new"; label: "Open"; onClicked: card.action("open", card.d.path) }
                    TextBtn { icon: "folder"; label: "Folder"; tint: card.ui.violet
                              onClicked: card.action("open", card.d.path.substring(0, card.d.path.lastIndexOf("/"))) }
                }
            }
        }
    }

    // ---------------------------------------------------------------- notes
    Component {
        id: notesC
        ColumnLayout {
            spacing: 8
            RowLayout {
                spacing: 10
                Sym { text: card.d.icon || "sticky_note_2"; size: 22; color: card.ui.violet }
                Label { text: card.d.title || (card.d.added ? "Noted" : "Your notes"); size: 16; bold: true }
            }
            Repeater {
                model: (card.d.items || []).slice(0, 5)
                Rectangle {
                    required property var modelData
                    required property int index
                    Layout.fillWidth: true; implicitHeight: nt.implicitHeight + 16; radius: 10
                    color: index === 0 && card.d.added ? Qt.rgba(0.37, 0.89, 1, 0.10) : card.tile
                    Label { id: nt; x: 12; y: 8; width: parent.width - 24; text: modelData; size: 14; wrapMode: Text.Wrap; elide: Text.ElideNone }
                }
            }
            Label { text: "Nothing yet"; color: card.ui.dim; visible: (card.d.items || []).length === 0 }
        }
    }

    // ---------------------------------------------------------------- info (time, date, ip, clipboard, power...)
    Component {
        id: infoC
        RowLayout {
            spacing: 18
            Rectangle {
                width: 64; height: 64; radius: 32; color: Qt.rgba(0.37, 0.89, 1, 0.12); border.color: Qt.rgba(0.37, 0.89, 1, 0.35)
                Sym { anchors.centerIn: parent; text: card.d ? card.d.icon || "info" : "info"; size: 30; color: card.ui.cyan }
            }
            ColumnLayout {
                spacing: 2; Layout.fillWidth: true
                Label { text: card.d ? card.d.title || "" : ""; size: 26; bold: true; Layout.fillWidth: true }
                Label { text: card.d ? card.d.text || "" : ""; size: 14; color: card.ui.dim; Layout.fillWidth: true
                        wrapMode: Text.Wrap; maximumLineCount: 4 }
            }
            RoundBtn { icon: "close"; visible: !!(card.d && card.d.countdown); onClicked: card.action("cancel_power", null) }
        }
    }

    // ---------------------------------------------------------------- answer
    Component {
        id: answerC
        RowLayout {
            spacing: 14
            Sym { text: "auto_awesome"; size: 22; color: card.ui.cyan; Layout.alignment: Qt.AlignTop }
            ColumnLayout {
                spacing: 6; Layout.fillWidth: true
                Label { text: card.d.q; size: 13; color: card.ui.dim; Layout.fillWidth: true }
                Label { text: card.d.text; size: 16; Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
                        textFormat: Text.PlainText; maximumLineCount: 14 }
            }
            RoundBtn { icon: "content_copy"; Layout.alignment: Qt.AlignTop; onClicked: card.action("copy", card.d.text) }
        }
    }
}
