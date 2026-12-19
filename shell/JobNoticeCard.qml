pragma ComponentBehavior: Bound
// One-line notices from the scheduler: created, finished, held, missed. Buttons go out as card actions.
import QtQuick
import QtQuick.Layouts

RowLayout {
    id: n
    required property var ui
    required property var payload
    property color tone: ui.cyan
    signal action(string what, var arg)
    readonly property var p: payload || ({})
    readonly property string type: p.type || ""
    readonly property bool bad: type === "job_missed" || type === "job_held" || (type === "job_result" && !p.ok)
    readonly property color accent: bad ? (type === "job_result" ? ui.danger : "#ffca89") : tone
    readonly property string glyph: type === "job_scheduled" ? "event_available" : type === "job_held" ? "pause_circle"
        : type === "job_missed" ? "event_busy" : p.ok ? "task_alt" : "error"
    readonly property string headline: type === "job_scheduled" ? "Scheduled" : type === "job_held" ? "Waiting for you"
        : type === "job_missed" ? "Missed" + (p.count > 1 ? " ×" + p.count : "") : p.ok ? "Finished" : "Failed"
    readonly property string detail: type === "job_scheduled" ? [p.human, p.when].filter(x => x).join("  ·  ")
        : type === "job_missed" ? (p.late ? "It was due " + p.late + " ago. " : "") + (p.text || "") : p.text || ""
    spacing: 16

    Rectangle {
        implicitWidth: 60; implicitHeight: 60; radius: 20
        color: Qt.alpha(n.accent, 0.12); border.color: Qt.alpha(n.accent, 0.28)
        Text {
            anchors.centerIn: parent; text: n.glyph
            font.family: "Material Symbols Rounded"; font.pixelSize: 28; color: n.accent
        }
    }
    ColumnLayout {
        Layout.fillWidth: true; spacing: 3
        Text {
            text: n.headline; textFormat: Text.PlainText
            font.family: n.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold; color: n.accent
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            textFormat: Text.PlainText; text: n.p.name || ""
            font.family: n.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: n.ui.ink
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 4; elide: Text.ElideRight
            visible: text !== ""; textFormat: Text.PlainText; text: n.detail
            font.family: n.ui.sans; font.pixelSize: 13; color: n.ui.dim
        }
        Text {
            visible: n.type === "job_scheduled" && !!n.p.needs_confirm
            text: "You will be asked to confirm before it runs."
            font.family: n.ui.sans; font.pixelSize: 12; color: "#ffca89"
        }
    }
    ColumnLayout {
        spacing: 6
        NimbusButton {
            objectName: "primaryBtn"
            ui: n.ui; accent: n.accent; primary: true
            visible: n.type === "job_held" || n.type === "job_missed"
            text: "Run now"; symbol: "play_arrow"; fallback: "▶"
            onClicked: n.action("job_run_now", n.p.id)
        }
        NimbusButton {
            objectName: "undoBtn"
            ui: n.ui; accent: n.accent; selected: true; visible: n.type === "job_scheduled"
            text: "Undo"; symbol: "undo"; fallback: "↶"
            onClicked: n.action("job_undo", n.p.id)
        }
        NimbusButton {
            objectName: "editBtn"
            ui: n.ui; accent: n.accent; visible: n.type === "job_scheduled"
            text: "Edit"; symbol: "edit_calendar"; fallback: "✎"
            onClicked: n.action("job_edit", n.p.id)
        }
        NimbusButton {
            objectName: "dismissBtn"
            ui: n.ui; accent: n.accent; text: n.type === "job_held" || n.type === "job_missed" ? "Dismiss" : "OK"
            visible: n.type !== "job_scheduled"
            onClicked: n.action("job_dismiss", n.p.id)
        }
    }
}
