pragma ComponentBehavior: Bound
// "Scheduled" panel: upcoming jobs (next run, recurrence), pause/resume, run now, edit time, cancel, history with results.
// Pure view: it reads `jobs` (rows from scheduler/ui.py) and emits `job(op, id, when)`; the host forwards that as
// {cmd:"job", op, id, when}. Shared by the Linux bar and windows/bar.qml.
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as Controls

Rectangle {
    id: panel
    required property var ui
    property var jobs: []                 // rows, sorted by the daemon
    property bool open: false
    property real nowTs: Date.now() / 1000
    property string openId: ""            // row whose history is shown
    property string editId: ""            // row whose time is being edited
    readonly property int liveCount: jobs.filter(j => ["active", "paused", "running", "held"].includes(j.state)).length
    readonly property int pausedCount: jobs.filter(j => j.state === "paused").length
    readonly property int activeCount: jobs.filter(j => j.state === "active").length
    signal job(string op, string id, string when)
    signal closeRequested()

    Layout.fillWidth: true
    implicitWidth: 640
    implicitHeight: 86 + Math.min(list.contentHeight, 400) + (list.count ? 0 : 52)
    radius: 24
    visible: open
    clip: true
    gradient: Gradient {
        GradientStop { position: 0; color: "#22243a" }
        GradientStop { position: 1; color: "#171927" }
    }
    border.color: ui.hairline
    Keys.onEscapePressed: panel.closeRequested()
    Timer { running: panel.visible; interval: 1000; repeat: true; onTriggered: panel.nowTs = Date.now() / 1000 }

    function fmtTime(ts) { return ts ? Qt.formatDateTime(new Date(ts * 1000), "MMM d, h:mm AP") : "" }
    function untilText(r) {
        if (r.state !== "active" || !r.next_run) return ""
        let s = Math.max(0, Math.round(r.next_run - panel.nowTs))
        if (s < 90) return "in " + s + " s"
        const m = Math.round(s / 60)
        if (m < 90) return "in " + m + " min"
        const h = Math.floor(m / 60)
        if (h < 48) return "in " + h + " h" + (m % 60 ? " " + (m % 60) + " min" : "")
        return "in " + Math.floor(h / 24) + " days"
    }
    function chip(state) {
        return ({ active: "Scheduled", paused: "Paused", running: "Running", held: "Held", done: "Done",
                  missed: "Missed", cancelled: "Cancelled", failed: "Failed" })[state] || state
    }
    function tint(state) {
        return ({ active: ui.cyan, running: ui.cyan, paused: "#ffca89", held: "#ffca89", done: "#80e3bc",
                  missed: ui.danger, failed: ui.danger, cancelled: ui.dim })[state] || ui.dim
    }
    function pauseAll() {
        for (const j of jobs) if (j.state === "active") panel.job("pause", j.id, "")
    }
    function resumeAll() {
        for (const j of jobs) if (j.state === "paused") panel.job("resume", j.id, "")
    }

    component Caption: Text {
        font.family: panel.ui.sans; font.pixelSize: 13; color: panel.ui.dim
        textFormat: Text.PlainText; elide: Text.ElideRight
    }
    component Action: NimbusButton { ui: panel.ui; implicitHeight: 30 }

    ColumnLayout {
        anchors.fill: parent; anchors.margins: 18; spacing: 10
        RowLayout {
            Layout.fillWidth: true; spacing: 8
            Text {
                text: "schedule"; font.family: "Material Symbols Rounded"; font.pixelSize: 20; color: panel.ui.cyan
                visible: panel.ui.iconFont === true   // asked once by the root
            }
            Caption {
                text: "Scheduled"; color: panel.ui.ink; font.pixelSize: 17; font.weight: Font.DemiBold
            }
            Caption {
                Layout.fillWidth: true
                text: panel.liveCount === 0 ? "nothing yet" : panel.liveCount + (panel.liveCount === 1 ? " job" : " jobs")
            }
            Action {
                objectName: "pauseAll"
                visible: panel.activeCount > 0
                symbol: "pause"; fallback: "‖"; text: "Pause all"; hint: "Pause every scheduled job"
                onClicked: panel.pauseAll()
            }
            Action {
                objectName: "resumeAll"
                visible: panel.activeCount === 0 && panel.pausedCount > 0
                symbol: "play_arrow"; fallback: "▶"; text: "Resume all"; hint: "Resume paused jobs"
                onClicked: panel.resumeAll()
            }
            Action {
                symbol: "close"; fallback: "×"; hint: "Close"
                onClicked: panel.closeRequested()
            }
        }
        Caption {
            visible: list.count === 0
            Layout.fillWidth: true; Layout.topMargin: 8
            text: "Say “remind me in an hour to…” or “every weekday at 9 open my work layout”."
            wrapMode: Text.Wrap
        }
        ListView {
            id: list
            objectName: "jobList"
            Layout.fillWidth: true; Layout.fillHeight: true
            visible: count > 0
            clip: true; spacing: 6; model: panel.jobs
            Controls.ScrollBar.vertical: Controls.ScrollBar {}
            delegate: Rectangle {
                id: row
                required property var modelData
                required property int index
                readonly property var r: modelData
                readonly property bool isLive: ["active", "paused", "running", "held"].includes(r.state)
                readonly property bool showHist: panel.openId === r.id
                readonly property bool editing: panel.editId === r.id
                width: list.width - 10
                implicitHeight: head.implicitHeight + (showHist ? histCol.implicitHeight + 8 : 0)
                                + (editing ? 44 : 0) + 22
                height: implicitHeight
                radius: 14; color: Qt.rgba(1, 1, 1, 0.06); border.color: Qt.rgba(1, 1, 1, 0.07)
                opacity: isLive || showHist ? 1 : 0.7
                MouseArea {
                    anchors.fill: parent; anchors.bottomMargin: row.editing ? 44 : 0
                    onClicked: panel.openId = row.showHist ? "" : row.r.id
                }
                RowLayout {
                    id: head
                    x: 12; y: 11; width: parent.width - 24; spacing: 10
                    Rectangle {
                        implicitWidth: chipText.implicitWidth + 16; implicitHeight: 22; radius: 11
                        color: Qt.alpha(panel.tint(row.r.state), 0.15)
                        Text {
                            id: chipText; anchors.centerIn: parent; text: panel.chip(row.r.state)
                            font.family: panel.ui.sans; font.pixelSize: 11; font.weight: Font.DemiBold
                            color: panel.tint(row.r.state)
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 2
                        Caption {
                            Layout.fillWidth: true; text: row.r.name; color: panel.ui.ink
                            font.pixelSize: 15; font.weight: Font.DemiBold
                        }
                        Caption {
                            Layout.fillWidth: true
                            text: [row.r.when, row.r.human && row.r.human !== "once" ? row.r.human : "", panel.untilText(row.r)]
                                  .filter(x => x).join("  ·  ") || (row.r.last_result ? "Last: " + row.r.last_result : "")
                        }
                    }
                    Action {
                        objectName: "toggle_" + row.r.id
                        visible: row.r.state === "active" || row.r.state === "paused"
                        symbol: row.r.state === "paused" ? "play_arrow" : "pause"
                        fallback: row.r.state === "paused" ? "▶" : "‖"
                        hint: row.r.state === "paused" ? "Resume" : "Pause"
                        onClicked: panel.job(row.r.state === "paused" ? "resume" : "pause", row.r.id, "")
                    }
                    Action {
                        objectName: "run_" + row.r.id
                        visible: row.isLive && row.r.state !== "running"
                        symbol: "play_circle"; fallback: "▷"; hint: "Run now"
                        onClicked: panel.job("run_now", row.r.id, "")
                    }
                    Action {
                        objectName: "edit_" + row.r.id
                        visible: row.isLive && row.r.trigger_kind !== "event"
                        symbol: "edit_calendar"; fallback: "✎"; hint: "Change time"
                        selected: row.editing
                        onClicked: panel.editId = row.editing ? "" : row.r.id
                    }
                    Action {
                        objectName: "cancel_" + row.r.id
                        visible: row.isLive
                        accent: panel.ui.danger
                        symbol: "close"; fallback: "×"; hint: "Cancel job"
                        onClicked: panel.job("cancel", row.r.id, "")
                    }
                    Action {
                        objectName: "restore_" + row.r.id
                        visible: row.r.state === "cancelled"
                        symbol: "undo"; fallback: "↶"; text: "Restore"; hint: "Bring it back"
                        onClicked: panel.job("restore", row.r.id, "")
                    }
                    Action {
                        objectName: "delete_" + row.r.id
                        visible: !row.isLive
                        symbol: "delete"; fallback: "🗑"; hint: "Remove from the list"
                        onClicked: panel.job("delete", row.r.id, "")
                    }
                }
                Loader {
                    active: row.editing
                    x: 12; y: head.implicitHeight + 16; width: parent.width - 24; height: 32
                    sourceComponent: RowLayout {
                        spacing: 8
                        Component.onCompleted: whenField.forceActiveFocus()
                        Rectangle {
                            Layout.fillWidth: true; Layout.fillHeight: true; radius: 9
                            color: "#101220"; border.color: whenField.activeFocus ? panel.ui.cyan : panel.ui.hairline
                            Controls.TextField {
                                id: whenField
                                objectName: "whenField"
                                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10
                                background: null; padding: 0; verticalAlignment: TextInput.AlignVCenter
                                font.family: panel.ui.sans; font.pixelSize: 14; color: panel.ui.ink
                                placeholderText: "e.g. 10 am, tomorrow 6pm, in 2 hours"
                                placeholderTextColor: panel.ui.dim
                                onAccepted: apply.clicked()
                                Keys.onEscapePressed: panel.editId = ""
                            }
                        }
                        Action {
                            id: apply
                            objectName: "applyWhen"
                            primary: true; text: "Move"; enabled: whenField.text.trim() !== ""
                            onClicked: { panel.job("move", row.r.id, whenField.text.trim()); panel.editId = "" }
                        }
                    }
                }
                ColumnLayout {
                    id: histCol
                    visible: row.showHist
                    x: 12; y: head.implicitHeight + 16 + (row.editing ? 44 : 0); width: parent.width - 24; spacing: 4
                    Caption {
                        Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 3
                        text: row.r.request; color: panel.ui.ink; font.pixelSize: 13
                    }
                    Caption {
                        visible: !row.r.history || row.r.history.length === 0
                        text: "Has not run yet"
                    }
                    Repeater {
                        model: row.r.history || []
                        RowLayout {
                            id: hrow
                            required property var modelData
                            Layout.fillWidth: true; spacing: 8
                            Rectangle {
                                implicitWidth: 8; implicitHeight: 8; radius: 4
                                color: hrow.modelData.ok ? "#80e3bc" : ["failed", "missed"].includes(hrow.modelData.outcome) ? panel.ui.danger : panel.ui.dim
                            }
                            Caption { text: panel.fmtTime(hrow.modelData.ts); Layout.preferredWidth: 130 }
                            Caption {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 3
                                text: hrow.modelData.outcome + (hrow.modelData.text ? " — " + hrow.modelData.text : "")
                                color: panel.ui.ink
                            }
                        }
                    }
                }
            }
        }
    }
}
