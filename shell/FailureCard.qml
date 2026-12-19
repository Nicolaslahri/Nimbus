pragma ComponentBehavior: Bound
// Plain-words failure card: what stopped (source named), what to do, one fix button.
// Never shows raw error text. Data comes from the daemon `fail` event:
//   {run, step, source, reason, fix: {id, label}|null, partial: [{id, label, state}]}
// It does not fade on its own while a fix button is shown (see `sticky`); the host clears it
// on `dismissed`, `fixed`, or the next request. A calm "Stopped" is a different card.
import QtQuick
import QtQuick.Layouts

Item {
    id: card
    required property var ui      // the shell root: palette, fonts, toClient()
    property var fail: null       // the fail event
    signal dismissed()
    signal fixed(string id)

    readonly property string fallbackReason: "Nimbus stopped and could not say why. Try again."
    readonly property string reason: {
        const r = fail && typeof fail.reason === "string" ? fail.reason.trim() : ""
        return r !== "" ? r : fallbackReason
    }
    readonly property bool reasonKnown: reason !== fallbackReason
    // Fixes the shell knows how to run, with their default labels. Anything else is ignored.
    readonly property var fixLabels: ({
        retry: "Try again", reconnect_browser: "Reconnect browser", open_settings: "Open settings",
        take_over: "Take over", show_log: "Show log"
    })
    readonly property string fixId: {
        const f = fail ? fail.fix : null
        if (f && f.id && card.fixLabels[f.id] !== undefined) return f.id
        return reasonKnown ? "" : "retry"      // empty reason: always offer a way forward
    }
    readonly property string fixText: {
        const f = fail ? fail.fix : null
        return f && f.id === fixId && f.label ? f.label : (fixId ? card.fixLabels[fixId] : "")
    }
    readonly property bool sticky: fixId !== ""        // host: never auto-fade while true
    readonly property var partial: fail && fail.partial ? fail.partial : []
    readonly property bool symbols: Qt.fontFamilies().includes("Material Symbols Rounded")

    implicitWidth: 640
    implicitHeight: body.implicitHeight + 36
    // The pop-in runs when the failure is a new one, not when the host rebuilds the same data (no flicker).
    readonly property string sig: fail ? (fail.run || "") + "|" + (fail.step || "") + "|" + reason + "|" + fixId : ""
    onSigChanged: if (sig !== "") appear.restart()
    onVisibleChanged: if (visible && fail) appear.restart()
    ParallelAnimation {
        id: appear
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: 0.95; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }

    Rectangle {
        anchors.fill: parent; radius: 22
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(card.ui.danger, 0.13)) }
            GradientStop { position: 1; color: "#141623" }
        }
        border.color: Qt.alpha(card.ui.danger, 0.5)
    }

    ColumnLayout {
        id: body
        x: 18; y: 18; width: parent.width - 36; spacing: 10

        RowLayout {
            Layout.fillWidth: true; spacing: 7
            Text {
                text: card.symbols ? "error" : "!"
                font.family: card.symbols ? "Material Symbols Rounded" : card.ui.sans
                font.pixelSize: 18; color: card.ui.danger
            }
            Text {
                Layout.fillWidth: true; text: "Something went wrong"; textFormat: Text.PlainText
                elide: Text.ElideRight; color: card.ui.danger
                font.family: card.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold
            }
        }

        Text {
            Layout.fillWidth: true; text: card.reason; textFormat: Text.PlainText
            wrapMode: Text.Wrap; maximumLineCount: 4; elide: Text.ElideRight; lineHeight: 1.2
            color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15
        }

        ColumnLayout {
            visible: card.partial.length > 0
            Layout.fillWidth: true; spacing: 5
            Repeater {
                model: card.partial
                delegate: RowLayout {
                    id: row
                    required property var modelData
                    readonly property string st: modelData.state || ""
                    Layout.fillWidth: true; spacing: 10
                    Text {
                        Layout.preferredWidth: 16; horizontalAlignment: Text.AlignHCenter
                        text: row.st === "ok" ? "✓" : row.st === "fail" ? "×" : "–"
                        color: row.st === "fail" ? card.ui.danger : row.st === "ok" ? card.ui.cyan : card.ui.dim
                        font.pixelSize: 16; font.weight: Font.Bold
                    }
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        text: row.modelData.label || ""
                        color: row.st === "ok" || row.st === "fail" ? card.ui.ink : card.ui.dim
                        font.family: card.ui.sans; font.pixelSize: 13
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true; Layout.topMargin: 2; spacing: 8
            Item { Layout.fillWidth: true }
            NimbusButton {
                ui: card.ui; text: "Dismiss"; hint: "Dismiss"
                implicitHeight: 36
                onClicked: card.dismissed()
            }
            NimbusButton {
                visible: card.fixId !== ""
                ui: card.ui; text: card.fixText; primary: true
                implicitHeight: 36
                onClicked: {
                    card.ui.toClient({cmd: "fix", id: card.fixId, run: card.fail && card.fail.run ? card.fail.run : ""})
                    card.fixed(card.fixId)
                }
            }
        }
    }
}
