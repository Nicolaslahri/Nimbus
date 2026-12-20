pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// A standing goal ("play chess and keep playing"): one card in the 640 px column showing what Nimbus is doing,
// the last decision, cycle count and time, with Pause/Stop, a strength slider for chess and a Yes/No when it asks.
// The card owns its state: the host only forwards the daemon's goal, goal_ask and goal_end events to feed().
Rectangle {
    id: card
    required property var ui
    property var goal: null          // {id, state, cycle, pill, cost, elapsed, elo?}
    property string ask: ""          // a pending question for the user
    property string endWhy: ""       // set when the goal finished; the card lingers a few seconds
    property int elo: 1500
    readonly property bool shown: !!goal
    readonly property bool ended: !!goal && (goal.state === "stopped" || goal.state === "done")
    readonly property bool paused: !!goal && goal.state === "paused"
    readonly property string pill: goal ? String(goal.pill || "") : ""
    readonly property int split: pill.indexOf(": ")
    readonly property string head: split > 0 ? pill.slice(0, split) : pill
    readonly property string name: {
        const m = head.match(/^([^#]+?)(?:\s+#\d+)?$/)
        return m ? m[1] : head
    }
    readonly property bool chess: name.toLowerCase() === "chess"
    readonly property string decision: {
        if (ended) return endWhy || "Finished"
        if (ask !== "") return ask
        const rest = split > 0 ? pill.slice(split + 2) : ""
        return rest.replace(/\s+\$[\d.]+\/[\d.]+$/, "")
    }
    readonly property real cost: goal ? Number(goal.cost || 0) : 0
    readonly property color tone: ended ? ui.dim : ask !== "" ? ui.violet : paused ? ui.dim : ui.cyan
    readonly property bool hovered: hover.hovered

    function feed(ev, d) {
        if (ev === "goal") {
            const fresh = !goal || goal.id !== d.id || ended
            goal = d
            endWhy = ""
            if (fresh) { ask = ""; if (d.elo) elo = d.elo; ui.expanded = true }
            else if (d.elo) elo = d.elo
            fade.stop()
        } else if (ev === "goal_ask") {
            ask = String(d.text || "")
        } else if (ev === "goal_end") {
            if (goal && (!d.id || goal.id === d.id)) {
                goal = Object.assign({}, goal, { state: goal.state === "stopped" ? "stopped" : "done" })
                ask = ""
                endWhy = String(d.why || "")
                fade.restart()
            }
        }
    }
    function ctl(op, params) { ui.toClient({ cmd: "ctl", op: op, params: params || {} }) }
    function answer(yes) { ui.toClient({ cmd: "heard", text: yes ? "yes" : "no" }); ask = "" }
    function clock(s) {
        const t = Math.max(0, Math.round(s || 0))
        const m = Math.floor(t / 60), r = t % 60
        return m + ":" + (r < 10 ? "0" : "") + r
    }

    property bool bloom: false       // the bloom pill draws a standing goal (bloom/design0_beats.js); this card stays for chess (strength slider)
    visible: shown && ui.expanded && ui.showResults && (!bloom || chess)
    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 32
    radius: 22
    gradient: Gradient {
        orientation: Gradient.Horizontal
        GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(card.tone, 0.13)) }
        GradientStop { position: 1; color: "#fa181a2b" }
    }
    border.color: card.ask !== "" ? Qt.alpha(card.tone, 0.38) : card.ui.hairline
    Behavior on border.color { ColorAnimation { duration: 160 } }
    onVisibleChanged: if (visible) enter.restart()
    ParallelAnimation {
        id: enter
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: 0.95; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }
    // a finished goal stays readable for a few seconds, then folds away (hover holds it, a click dismisses it)
    Timer { id: fade; interval: 7000; onTriggered: if (card.hovered) fade.restart(); else card.goal = null }
    HoverHandler { id: hover }
    TapHandler { enabled: card.ended; onTapped: card.goal = null }

    ColumnLayout {
        id: body
        x: 18; y: 16; width: parent.width - 36; spacing: 12

        RowLayout {
            Layout.fillWidth: true; spacing: 12
            Rectangle {
                implicitWidth: 36; implicitHeight: 36; radius: 12
                color: Qt.alpha(card.tone, 0.14); border.color: Qt.alpha(card.tone, 0.28)
                Text {
                    anchors.centerIn: parent
                    readonly property bool symbols: card.ui.iconFont === true   // asked once by the root
                    text: symbols ? (card.chess ? "sports_esports" : "autorenew") : (card.chess ? "♞" : "↻")
                    font.family: symbols ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 22; color: card.tone
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 2
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Rectangle {
                        implicitWidth: 8; implicitHeight: 8; radius: 4; color: card.tone
                        SequentialAnimation on scale {
                            running: card.visible && !card.ended && !card.paused; loops: Animation.Infinite
                            NumberAnimation { from: 0.8; to: 1.2; duration: 480 }
                            NumberAnimation { to: 0.8; duration: 480 }
                        }
                    }
                    Text {
                        text: card.name
                        color: card.ui.ink; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold
                    }
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        text: (card.ended ? (card.goal && card.goal.state === "stopped" ? "Stopped" : "Finished")
                              : card.paused ? "Paused" : "Running")
                              + (card.goal ? "  ·  Cycle " + card.goal.cycle + "  ·  " + card.clock(card.goal.elapsed)
                                 + (card.cost > 0 ? "  ·  $" + card.cost.toFixed(2) : "") : "")
                        color: card.ui.dim
                        font.family: card.ui.sans; font.pixelSize: 13
                        font.features: { "tnum": 1 }
                    }
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; maximumLineCount: 1; textFormat: Text.PlainText
                    text: card.decision
                    color: card.ui.ink
                    font.family: card.ui.sans; font.pixelSize: 15
                }
            }
            NimbusButton {
                visible: !card.ended && card.ask === ""
                ui: card.ui; selected: true; accent: card.ui.cyan
                implicitHeight: 36
                symbol: card.paused ? "play_arrow" : "pause"; fallback: card.paused ? "▶" : "⏸"
                text: card.paused ? "Resume" : "Pause"
                onClicked: card.ctl(card.paused ? "resume" : "pause")
            }
            NimbusButton {
                visible: !card.ended
                ui: card.ui; selected: true; accent: card.ui.danger
                implicitHeight: 36
                symbol: "stop"; fallback: "■"; text: "Stop"; hint: "Stop and hand control back"
                onClicked: card.ctl("stop")
            }
            NimbusButton {
                visible: card.ended
                ui: card.ui; symbol: "close"; fallback: "×"; hint: "Dismiss"
                implicitHeight: 36
                onClicked: card.goal = null
            }
        }

        // a question from the loop (a draft that needs a yes, an unclear board ...)
        RowLayout {
            visible: card.ask !== "" && !card.ended
            Layout.fillWidth: true; spacing: 8
            Item { Layout.fillWidth: true }
            NimbusButton { ui: card.ui; selected: true; accent: card.ui.violet; implicitHeight: 36; text: "No"; onClicked: card.answer(false) }
            NimbusButton { ui: card.ui; primary: true; accent: card.ui.violet; implicitHeight: 36; text: "Yes"; onClicked: card.answer(true) }
        }

        // chess strength: sent when the handle is released, so a drag is one command
        RowLayout {
            visible: card.chess && !card.ended
            Layout.fillWidth: true; spacing: 12
            Text {
                text: "Strength"; color: card.ui.dim; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13
            }
            Slider {
                id: strength
                Layout.fillWidth: true; implicitHeight: 24
                from: 800; to: 2800; stepSize: 100; snapMode: Slider.SnapAlways
                value: card.elo
                Accessible.name: "Chess strength"
                onPressedChanged: if (!pressed && Math.round(value) !== card.elo) {
                    card.elo = Math.round(value)
                    card.ctl("set", { elo: card.elo })
                }
                background: Rectangle {
                    x: strength.leftPadding; y: strength.topPadding + strength.availableHeight / 2 - 3
                    width: strength.availableWidth; height: 6; radius: 3; color: "#20ffffff"
                    Rectangle {
                        width: strength.visualPosition * parent.width; height: parent.height; radius: 3
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0; color: Qt.darker(card.ui.cyan, 1.3) }
                            GradientStop { position: 1; color: card.ui.cyan }
                        }
                    }
                }
                handle: Rectangle {
                    x: strength.leftPadding + strength.visualPosition * (strength.availableWidth - width)
                    y: strength.topPadding + strength.availableHeight / 2 - height / 2
                    width: 18; height: 18; radius: 9
                    color: card.ui.ink; border.color: strength.visualFocus ? card.ui.cyan : "transparent"
                    scale: strength.pressed ? 1.12 : 1
                    Behavior on scale { NumberAnimation { duration: 90 } }
                }
            }
            Text {
                Layout.preferredWidth: 44; horizontalAlignment: Text.AlignRight
                text: Math.round(strength.value); color: card.ui.ink; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; font.weight: Font.Medium
                font.features: { "tnum": 1 }
            }
        }
    }
}
