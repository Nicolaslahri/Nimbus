pragma ComponentBehavior: Bound
// What Nimbus changed and how the run ended, in one compact card in the 640 column.
// Honest by construction: a tick and the word "Done" only when the daemon verified the result.
//
// Inputs (all plain data from the daemon, see nimbus-feedback-design.md section 2):
//   change      {summary, items: [{label}], undo_id, undo_until (epoch ms), dry}   or null
//   exit        {outcome: done|unverified|queued|stopped|failed|timeout, verified, dry, ms}   or null
//   undoResult  {undo_id, ok, plain}  the last undo_result event, or null
// Output: toClient({cmd: "undo", undo_id}), signal openJob(), signal expired() after the fade.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Controls

Item {
    id: receipt
    required property var ui          // the shell root: palette, fonts, toClient()
    property var change: null
    property var exit: null
    property var undoResult: null
    property bool standalone: true    // true: own card (radius 22). false: tile inside the tray (radius 14)
    property string detail: "normal"  // feedback level: quiet | normal | detailed
    property real nowMs: Date.now()   // epoch ms, ticks once a second while an Undo is on screen
    property bool tick: true          // render harness turns the clock off to get a fixed frame
    signal openJob()
    signal expired()

    // ---------------------------------------------------------------- derived state
    readonly property bool dry: !!((exit && exit.dry) || (change && change.dry))
    // Hard rule: only exit.verified === true earns "Done".
    readonly property string kind: {
        if (dry) return "dry"
        const o = exit ? (exit.outcome || "") : ""
        if (o === "done" || o === "unverified") return exit.verified === true && o === "done" ? "done" : "unverified"
        if (o === "queued" || o === "stopped") return o
        if (o === "failed" || o === "timeout") return "notdone"
        return exit ? "unverified" : ""
    }
    readonly property bool relevant: kind !== "" || !!(change && change.summary)
    readonly property string summary: change && change.summary ? change.summary : ""
    readonly property var items: change && change.items ? change.items : []
    readonly property bool hasItems: items.length > 0
    readonly property bool quiet: detail === "quiet"
    readonly property bool showSummary: summary !== "" && (!quiet || canUndo)
    readonly property string undoId: change && change.undo_id ? String(change.undo_id) : ""
    readonly property real undoUntil: change && change.undo_until ? Number(change.undo_until) : 0
    readonly property real remainMs: undoUntil - nowMs
    property bool pressed: false
    readonly property bool resultMine: !!(undoResult && undoId !== "" && String(undoResult.undo_id) === undoId)
    // idle | pending | done | failed
    readonly property string undoState: resultMine ? (undoResult.ok ? "done" : "failed") : pressed ? "pending" : "idle"
    readonly property bool canUndo: undoId !== "" && !dry && undoUntil > 0 && remainMs > 0 && undoState === "idle"
    readonly property bool undoBusy: undoState === "pending"
    readonly property string unit: remainMs >= 60000 ? Math.ceil(remainMs / 60000) + " min" : Math.max(1, Math.ceil(remainMs / 1000)) + " s"
    readonly property color tone: kind === "queued" ? ui.violet : kind === "unverified" || kind === "notdone" ? ui.dim : ui.cyan
    readonly property string headline: ({
        done: "Done", unverified: "Finished, not confirmed", queued: "Queued", dry: "Dry run  ·  nothing was changed",
        stopped: "Stopped", notdone: "Not finished"
    })[kind] || ""
    readonly property bool hovered: hover.hovered
    property bool expanded: detail === "detailed"
    property bool fading: false
    // An Undo is still on offer when the card's 14 s are up: the card folds to one quiet line (summary, "Undo for N min",
    // the button) instead of vanishing while still promising minutes. It goes when the Undo does.
    property bool parked: false
    readonly property bool symbols: Qt.fontFamilies().includes("Material Symbols Rounded")

    onChangeChanged: { pressed = false; parked = false; fading = false; opacity = 1; restart() }
    onExitChanged: { parked = false; fading = false; opacity = 1; restart() }
    onUndoResultChanged: { if (parked) { parked = false; appear.restart() } restart() }
    onCanUndoChanged: if (parked && !canUndo && undoState === "idle") { parked = false; fading = true }
    onVisibleChanged: if (visible && relevant) { appear.restart(); restart() }
    onRelevantChanged: if (relevant) { fading = false; opacity = 1; appear.restart(); restart() }
    // Lifetime is armed by hand: Timer.restart() would break a `running` binding.
    readonly property bool holding: hovered || expanded || undoBusy || fading || parked || !visible || !relevant
    onHoldingChanged: restart()
    function restart() { life.stop(); if (!holding) life.start() }
    Component.onCompleted: restart()

    visible: relevant
    implicitWidth: 640
    implicitHeight: relevant ? body.implicitHeight + 28 : 0
    height: implicitHeight
    opacity: 1

    // ---------------------------------------------------------------- lifetime: 6 s, 14 s with Undo, hover holds
    HoverHandler { id: hover }
    Timer {
        id: life
        interval: receipt.canUndo || receipt.undoBusy ? 14000 : 6000
        onTriggered: { if (receipt.canUndo) { receipt.parked = true; appear.restart() } else receipt.fading = true }
    }
    Timer {
        interval: 1000; repeat: true; triggeredOnStart: true
        running: receipt.tick && receipt.visible && receipt.undoUntil > 0
        onTriggered: receipt.nowMs = Date.now()
    }
    NumberAnimation {
        id: fadeOut; target: receipt; property: "opacity"; to: 0; duration: 180
        running: receipt.fading
        onFinished: receipt.expired()
    }
    ParallelAnimation {
        id: appear
        NumberAnimation { target: receipt; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: receipt; property: "scale"; from: receipt.standalone ? 0.95 : 0.98; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }

    // ---------------------------------------------------------------- surface
    Rectangle {
        anchors.fill: parent
        radius: receipt.standalone ? 22 : 14
        visible: receipt.standalone
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(receipt.tone, 0.13)) }
            GradientStop { position: 1; color: "#fa181a2b" }
        }
        border.color: receipt.ui.hairline
    }
    Rectangle {
        anchors.fill: parent
        radius: 14
        visible: !receipt.standalone
        color: Qt.rgba(1, 1, 1, 0.06)
        border.color: Qt.rgba(1, 1, 1, 0.07)
    }
    // A plain click dismisses, except while an Undo is still on offer.
    MouseArea {
        anchors.fill: parent
        enabled: !receipt.canUndo && !receipt.undoBusy
        onClicked: receipt.fading = true
    }

    // ---------------------------------------------------------------- pieces
    component Sym: Text {
        property real size: 18
        font.family: "Material Symbols Rounded"; font.pixelSize: size; color: receipt.ui.ink
    }
    component Label: Text {
        property real size: 13
        property bool bold: false
        font.family: receipt.ui.sans; font.pixelSize: size; font.weight: bold ? Font.DemiBold : Font.Normal
        textFormat: Text.PlainText
        color: receipt.ui.ink; elide: Text.ElideRight
    }

    ColumnLayout {
        id: body
        x: 16; y: 14; width: parent.width - 32
        spacing: 8

        // Header: how it ended. A tick only when verified.
        RowLayout {
            visible: receipt.headline !== "" && !receipt.parked
            Layout.fillWidth: true
            spacing: 7
            Item {
                implicitWidth: 18; implicitHeight: 18
                Sym {
                    visible: receipt.kind !== "unverified" && receipt.kind !== "notdone"
                    anchors.centerIn: parent
                    color: receipt.tone; size: 18
                    text: receipt.symbols ? ({ done: "check_circle", queued: "schedule", dry: "visibility", stopped: "stop_circle" })[receipt.kind] || "info"
                                          : ({ done: "✓", queued: "◌", dry: "◌", stopped: "–" })[receipt.kind] || "–"
                    font.family: receipt.symbols ? "Material Symbols Rounded" : receipt.ui.sans
                }
                Rectangle {   // dim dot instead of a tick: Nimbus could not check
                    visible: receipt.kind === "unverified" || receipt.kind === "notdone"
                    anchors.centerIn: parent
                    width: 8; height: 8; radius: 4; color: receipt.ui.dim
                }
            }
            Label {
                text: receipt.headline
                visible: receipt.kind !== "queued"
                color: receipt.tone; bold: true
                Layout.fillWidth: receipt.kind !== "queued"
                font.weight: Font.DemiBold
            }
            // queued reads "Queued  ·  see the job" with the second half a link
            Label {
                visible: receipt.kind === "queued"
                text: "Queued  ·"; color: receipt.tone; bold: true
            }
            Label {
                id: link
                visible: receipt.kind === "queued"
                Layout.fillWidth: true; Layout.leftMargin: 3
                text: "see the job"
                color: linkArea.containsMouse ? receipt.ui.ink : receipt.tone
                font.weight: Font.DemiBold; font.underline: linkArea.containsMouse
                Accessible.name: "See the job"; Accessible.role: Accessible.Link
                MouseArea {
                    id: linkArea
                    anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: receipt.openJob()
                }
            }
            Label {
                visible: !!(receipt.exit && receipt.exit.ms > 0) && receipt.kind === "done" && !receipt.quiet
                text: receipt.exit && receipt.exit.ms >= 60000
                      ? Math.floor(Math.round(receipt.exit.ms / 1000) / 60) + ":" + ("0" + Math.round(receipt.exit.ms / 1000) % 60).slice(-2)
                      : receipt.exit ? (receipt.exit.ms / 1000).toFixed(1) + " s" : ""
                color: receipt.ui.dim; size: 12
                font.features: { "tnum": 1 }
            }
        }

        // Unverified: say so plainly.
        Label {
            visible: receipt.kind === "unverified" && !receipt.parked
            Layout.fillWidth: true; Layout.leftMargin: 25
            text: "Nimbus could not check the result. Look to be sure."
            color: receipt.ui.dim; wrapMode: Text.Wrap; elide: Text.ElideNone
        }

        // Receipt line, expandable.
        Item {
            id: line
            visible: receipt.showSummary && !receipt.parked
            Layout.fillWidth: true
            implicitHeight: lineRow.implicitHeight
            RowLayout {
                id: lineRow
                width: parent.width
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    text: receipt.summary; size: 15
                    wrapMode: Text.Wrap; elide: Text.ElideNone; lineHeight: 1.2
                    maximumLineCount: 2
                }
                Sym {
                    visible: receipt.hasItems
                    text: receipt.symbols ? "expand_more" : "▾"; size: 18
                    font.family: receipt.symbols ? "Material Symbols Rounded" : receipt.ui.sans
                    color: lineArea.containsMouse ? receipt.ui.ink : receipt.ui.dim
                    rotation: receipt.expanded ? 180 : 0
                    Behavior on rotation { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
                    Behavior on color { ColorAnimation { duration: 120 } }
                }
            }
            MouseArea {
                id: lineArea
                enabled: receipt.hasItems
                anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                onClicked: { receipt.expanded = !receipt.expanded; receipt.restart() }
                Accessible.name: receipt.expanded ? "Hide items" : "Show items"
            }
        }

        // What exactly changed.
        Rectangle {
            id: list
            visible: receipt.showSummary && receipt.hasItems && receipt.expanded && !receipt.parked
            Layout.fillWidth: true
            implicitHeight: Math.min(136, rows.implicitHeight) + 16
            radius: 12
            color: receipt.standalone ? Qt.rgba(1, 1, 1, 0.06) : Qt.rgba(1, 1, 1, 0.05)
            border.color: Qt.rgba(1, 1, 1, 0.07)
            Flickable {
                anchors.fill: parent; anchors.margins: 8
                contentHeight: rows.implicitHeight
                boundsBehavior: Flickable.StopAtBounds
                clip: true
                Controls.ScrollBar.vertical: Controls.ScrollBar {}
                Column {
                    id: rows
                    width: parent.width - 12; spacing: 4
                    Repeater {
                        model: receipt.items
                        Label {
                            required property var modelData
                            width: rows.width
                            text: typeof modelData === "string" ? modelData : (modelData.label || "")
                            color: receipt.ui.dim
                        }
                    }
                }
            }
        }

        // Undo, or what happened to it.
        RowLayout {
            visible: receipt.canUndo || receipt.undoState !== "idle"
            Layout.fillWidth: true
            spacing: 10
            Label {   // parked: what the Undo is for, since the header and the summary are folded away
                visible: receipt.parked
                Layout.fillWidth: true
                text: receipt.summary; color: receipt.ui.dim
            }
            Label {
                id: caption
                Layout.fillWidth: !receipt.parked
                size: 12
                font.features: { "tnum": 1 }
                color: receipt.undoState === "failed" ? receipt.ui.danger : receipt.undoState === "done" ? receipt.ui.cyan : receipt.ui.dim
                wrapMode: Text.Wrap; elide: Text.ElideNone
                text: receipt.undoState === "done" ? "Undone"
                    : receipt.undoState === "failed" ? (receipt.undoResult.plain || "Nimbus could not undo this. Check the files.")
                    : receipt.undoState === "pending" ? "Undoing…"
                    : "Undo for " + receipt.unit
            }
            NimbusButton {
                visible: receipt.canUndo
                ui: receipt.ui
                text: "Undo"; symbol: "undo"; fallback: "↺"
                selected: true; accent: receipt.ui.cyan
                implicitHeight: 32
                onClicked: {
                    receipt.pressed = true
                    receipt.ui.toClient({ cmd: "undo", undo_id: receipt.undoId })
                    receipt.restart()
                }
            }
        }
    }
}
