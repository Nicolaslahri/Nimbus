pragma ComponentBehavior: Bound
// The island's open card for background work: every job, loop and schedule that is alive, one 52 px tile each.
// Same shell as ResultCard (radius 22, horizontal tone gradient, hairline), same tiles as its system rows.
// `entries` is the daemon's `bg` job list; `focusKey` is the id whose pill was clicked (its tile gets a tint border).
//
// Quiet per-item buttons: Pause / Resume (loops, schedules) and Stop. A failed scheduled job gets `Try again`, the one
// primary action. Commands to the daemon (the existing ones, no new verbs):
//   loop      {cmd:"ctl", op:"pause"|"resume"|"stop", id}
//   schedule  {cmd:"job", op:"pause"|"resume"|"cancel"|"run_now", id}   (Try again = run_now)
//   job       {cmd:"job", what:"cancel", id}
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Controls
import "BgFormat.js" as Fmt

Item {
    id: card
    required property var ui          // the shell root: palette, fonts, toClient()
    property var entries: []          // [{id, kind, label, state, percent, next_at, every_s, last}]
    property string focusKey: ""
    property bool solid: true         // nearly opaque, like every card on the island
    signal action(string what, var arg)

    readonly property var list: {
        // failed first (they need you), then running, then the rest in the order the daemon sent them
        const rank = s => s === "failed" ? 0 : s === "running" ? 1 : 2
        return (entries || []).filter(e => e && e.id && e.state !== "done")
            .map((e, i) => ({ e: e, i: i }))
            .sort((a, b) => rank(a.e.state) - rank(b.e.state) || a.i - b.i)
            .map(x => x.e)
    }
    // The ListView reads a ListModel kept in step with `list` by id: a progress tick changes one row's json, it never
    // rebuilds the rows, so scroll position, hover and a half-pressed button survive every `bg` event.
    ListModel { id: rows }
    function syncRows() {
        const want = list
        for (let i = rows.count - 1; i >= 0; i--)
            if (!want.some(e => e.id === rows.get(i).rid)) rows.remove(i)
        for (let i = 0; i < want.length; i++) {
            let at = -1
            for (let k = i; k < rows.count; k++) if (rows.get(k).rid === want[i].id) { at = k; break }
            const json = JSON.stringify(want[i])
            if (at < 0) rows.insert(i, { rid: want[i].id, json: json })
            else {
                if (at !== i) rows.move(at, i, 1)
                if (rows.get(i).json !== json) rows.setProperty(i, "json", json)
            }
        }
    }
    onListChanged: syncRows()
    Component.onCompleted: syncRows()
    readonly property int failedCount: list.filter(e => e.state === "failed").length
    readonly property color tone: failedCount > 0 && failedCount === list.length ? ui.danger : ui.cyan
    readonly property color tile: Qt.rgba(1, 1, 1, 0.06)
    readonly property color tileLine: Qt.rgba(1, 1, 1, 0.07)
    property real now: Date.now() / 1000
    Timer { running: card.visible; interval: 5000; repeat: true; triggeredOnStart: true; onTriggered: card.now = Date.now() / 1000 }

    function hue(e) {
        return e.state === "failed" ? ui.danger : e.kind === "loop" ? ui.violet : ui.cyan
    }
    // the daemon is told; the tile changes when the next `bg` event says so (never claim a result it did not report)
    function send(e, op) {
        if (e.kind === "loop") ui.toClient({ cmd: "ctl", op: op === "cancel" ? "stop" : op, id: e.id })
        else if (e.kind === "schedule") ui.toClient({ cmd: "job", op: op, id: e.id })
        else ui.toClient({ cmd: "job", what: "cancel", op: "cancel", id: e.id })
    }

    onVisibleChanged: if (visible) appear.restart()
    ParallelAnimation {
        id: appear
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: 0.95; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }
    implicitWidth: 600
    implicitHeight: body.implicitHeight + 36

    Rectangle {
        anchors.fill: parent; radius: 22
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(card.tone, 0.13)) }
            GradientStop { position: 1; color: card.solid ? "#141623" : "#fa181a2b" }
        }
        border.color: card.ui.hairline
    }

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

    ColumnLayout {
        id: body
        x: 18; y: 18; width: parent.width - 36
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 7
            Sym { text: "pending_actions"; size: 18; color: card.tone }
            Label { Layout.fillWidth: true; text: "In the background"; color: card.tone; bold: true; size: 13 }
            Label {
                text: card.failedCount > 0 ? card.failedCount + " failed" : card.list.length === 1 ? "1 item" : card.list.length + " items"
                size: 13; color: card.failedCount > 0 ? card.ui.danger : card.ui.dim
            }
        }

        ListView {
            id: items
            Layout.fillWidth: true; Layout.preferredHeight: Math.min(contentHeight, 264)
            clip: true; spacing: 8
            interactive: contentHeight > height
            Controls.ScrollBar.vertical: Controls.ScrollBar {}
            model: rows
            delegate: Rectangle {
                id: tileItem
                required property string json
                readonly property var e: JSON.parse(json)
                readonly property bool failed: e.state === "failed"
                readonly property bool paused: e.state === "paused"
                readonly property bool focused: card.focusKey === "bg:" + e.id
                readonly property color hue: card.hue(e)
                width: items.width - (items.contentHeight > items.height ? 10 : 0); radius: 14
                // a failure says why in full: the second line may wrap once
                height: failed && reasonLine.lineCount > 1 ? 66 : 52
                color: failed ? Qt.tint(card.tile, Qt.alpha(card.ui.danger, 0.09)) : card.tile
                border.color: focused ? Qt.alpha(hue, 0.5) : failed ? Qt.alpha(card.ui.danger, 0.28) : card.tileLine
                Behavior on border.color { ColorAnimation { duration: 180 } }

                RowLayout {
                    anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 10; spacing: 12

                    // a job shows its ring, everything else one glyph
                    Item {
                        implicitWidth: 22; implicitHeight: 22
                        Canvas {
                            anchors.fill: parent
                            visible: tileItem.e.kind === "job" && !tileItem.failed
                            property real frac: (tileItem.e.percent || 0) / 100
                            onFracChanged: requestPaint()
                            onPaint: {
                                const c = getContext("2d"); c.reset(); c.lineWidth = 3; c.lineCap = "round"
                                c.strokeStyle = "rgba(255,255,255,0.15)"; c.beginPath(); c.arc(11, 11, 8.5, 0, Math.PI * 2); c.stroke()
                                c.strokeStyle = String(tileItem.hue); c.beginPath()
                                c.arc(11, 11, 8.5, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac); c.stroke()
                            }
                        }
                        Sym {
                            anchors.centerIn: parent
                            visible: !(tileItem.e.kind === "job" && !tileItem.failed)
                            text: tileItem.failed ? "error" : tileItem.e.kind === "loop" ? "repeat" : "schedule"
                            color: tileItem.hue
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.minimumWidth: 60; spacing: 1
                        Label { Layout.fillWidth: true; text: tileItem.e.label || "Background task"; bold: true }
                        Label {
                            id: reasonLine
                            Layout.fillWidth: true
                            text: Fmt.lastLine(tileItem.e, card.now); size: 12
                            color: tileItem.failed ? card.ui.danger : card.ui.dim
                            wrapMode: tileItem.failed ? Text.WordWrap : Text.NoWrap
                            maximumLineCount: tileItem.failed ? 2 : 1
                        }
                    }
                    ColumnLayout {
                        Layout.maximumWidth: 150; spacing: 1
                        Label {
                            id: valueLabel
                            Layout.alignment: Qt.AlignRight; Layout.maximumWidth: 150
                            text: tileItem.failed ? "Failed" : Fmt.pillValue(tileItem.e, card.now); bold: true; color: tileItem.hue
                            font.features: { "tnum": 1 }
                        }
                        Label {
                            Layout.alignment: Qt.AlignRight
                            visible: text !== "" && text !== valueLabel.text
                            text: tileItem.failed && tileItem.e.last && tileItem.e.last.at ? Fmt.stamp(tileItem.e.last.at) : Fmt.stateWord(tileItem.e); size: 12; color: card.ui.dim
                        }
                    }
                    RowLayout {
                        spacing: 2
                        NimbusButton {
                            ui: card.ui; implicitHeight: 30
                            visible: tileItem.e.kind !== "job" && !tileItem.failed
                            text: tileItem.paused ? "Resume" : "Pause"
                            onClicked: card.send(tileItem.e, tileItem.paused ? "resume" : "pause")
                        }
                        NimbusButton {
                            ui: card.ui; implicitHeight: 30
                            text: tileItem.failed && tileItem.e.kind !== "schedule" ? "Dismiss" : "Stop"
                            onClicked: card.send(tileItem.e, "cancel")
                        }
                        NimbusButton {
                            ui: card.ui; implicitHeight: 30; primary: true
                            visible: tileItem.failed && tileItem.e.kind === "schedule"
                            text: "Try again"
                            onClicked: card.send(tileItem.e, "run_now")
                        }
                    }
                }
            }
        }
    }
}
