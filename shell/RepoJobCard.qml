pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// The live card for "set up a repo": stage bars, what it is doing now, a retry badge, a log tail you can open, and
// once finished, what to do next (start, open folder, log, uninstall). Shown inside ResultCard like the video jobs.
// Reads the finished result and the installed app through ui.repo (RepoStack).
ColumnLayout {
    id: job
    required property var ui
    required property var payload
    signal action(string what, var arg)
    readonly property var j: payload || ({})
    readonly property var repo: ui.repo
    readonly property string key: j.id || ""
    readonly property bool finished: ["done", "error", "failed", "cancelled"].includes(j.state)
    readonly property bool ok: j.state === "done"
    readonly property var res: repo && finished ? repo.doneFor(key) : null
    readonly property var app: res && res.slug && repo ? repo.appBySlug(res.slug) : null
    readonly property color tint: j.state === "error" || j.state === "failed" ? ui.danger : ok ? "#80e3bc" : j.state === "cancelled" ? ui.dim : ui.cyan
    property bool showLog: false
    property bool confirming: false
    property bool purge: false
    readonly property var logLines: j.log || []
    onKeyChanged: { showLog = false; confirming = false; purge = false }
    onFinishedChanged: if (finished && !ok && j.state !== "cancelled") showLog = true
    Component.onCompleted: if (finished && !ok && j.state !== "cancelled") showLog = true
    spacing: 10

    component Caption: Text {
        color: job.ui.dim
        font.family: job.ui.sans
        font.pixelSize: 13
        textFormat: Text.PlainText
        elide: Text.ElideRight
    }
    component Act: NimbusButton {
        ui: job.ui
        accent: job.tint
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 12
        Rectangle {
            implicitWidth: 40; implicitHeight: 40; radius: 14
            color: Qt.alpha(job.tint, 0.14)
            Text {
                anchors.centerIn: parent; color: job.tint
                readonly property bool icons: Qt.fontFamilies().includes("Material Symbols Rounded")
                font.family: icons ? "Material Symbols Rounded" : job.ui.sans
                font.pixelSize: 23
                text: icons ? (job.ok ? "check_circle" : job.finished ? (job.j.state === "cancelled" ? "block" : "error") : "deployed_code")
                            : (job.ok ? "✓" : job.finished ? "×" : "◌")
            }
        }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 3
            Caption {
                Layout.fillWidth: true; color: job.ui.ink
                text: job.app ? job.app.name : job.j.label || "Set up from GitHub"
                font.pixelSize: 17; font.weight: Font.DemiBold
            }
            Caption {
                Layout.fillWidth: true
                text: job.j.detail || job.j.stage || ""
                wrapMode: Text.Wrap; elide: Text.ElideNone
                maximumLineCount: job.finished ? 4 : 2
            }
        }
        Caption {
            text: job.finished ? "" : job.j.percent ? job.j.percent + "%" : job.j.stage || ""
            color: job.tint; font.pixelSize: 16; font.weight: Font.DemiBold
        }
        Act {
            visible: job.finished
            fallback: "×"; symbol: "close"; hint: "Dismiss"
            onClicked: job.action("dismiss", job.key)
        }
    }

    // stage bars
    RowLayout {
        visible: !job.finished
        Layout.fillWidth: true
        Repeater {
            model: (job.j.stages || []).length
            ColumnLayout {
                id: segment
                required property int index
                Layout.fillWidth: true; Layout.preferredWidth: 1; spacing: 6
                Rectangle {
                    Layout.fillWidth: true; implicitHeight: 4; radius: 2; color: "#33455171"
                    Rectangle {
                        height: parent.height; radius: 2; color: job.tint
                        width: parent.width * (segment.index < job.j.index ? 1 : segment.index === job.j.index ? Math.max(0.06, (job.j.percent || 0) / 100) : 0)
                        Behavior on width { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }
                    }
                }
                Caption {
                    Layout.fillWidth: true
                    text: (segment.index < job.j.index ? "✓  " : "") + job.j.stages[segment.index]
                    color: segment.index === job.j.index ? job.tint : job.ui.dim
                    font.pixelSize: 12
                }
            }
        }
    }

    // what it is doing now, and the retry badge
    RowLayout {
        visible: !job.finished && (!!job.j.substep || job.j.attempt > 0)
        Layout.fillWidth: true; spacing: 10
        Rectangle {
            visible: job.j.attempt > 0
            implicitHeight: 24; implicitWidth: badge.implicitWidth + 20; radius: 12
            color: Qt.alpha(job.ui.violet, 0.16); border.color: Qt.alpha(job.ui.violet, 0.5)
            Caption {
                id: badge; anchors.centerIn: parent
                text: "retry " + job.j.attempt + " of 3"; color: job.ui.violet; font.pixelSize: 12
            }
        }
        Caption { Layout.fillWidth: true; text: job.j.substep || ""; color: job.ui.ink }
    }

    // failed or cancelled: what was tried
    ColumnLayout {
        visible: job.finished && !job.ok && !!job.res && (job.res.tried || []).length > 0
        Layout.fillWidth: true; spacing: 4
        Caption { text: "What I tried" }
        Repeater {
            model: job.res ? (job.res.tried || []).slice(0, 3) : []
            Caption {
                required property string modelData
                Layout.fillWidth: true; text: "·  " + modelData; color: job.ui.ink
            }
        }
    }

    // log tail
    Rectangle {
        id: logBox
        visible: job.showLog && job.logLines.length > 0
        Layout.fillWidth: true; implicitHeight: Math.min(172, logText.implicitHeight + 16)
        radius: 12; color: "#101220"; border.color: job.ui.hairline; clip: true
        Flickable {
            id: logFlick
            anchors.fill: parent; anchors.margins: 8
            contentHeight: logText.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds
            onContentHeightChanged: contentY = Math.max(0, contentHeight - height)
            Text {
                id: logText
                width: logFlick.width
                text: job.logLines.join("\n"); textFormat: Text.PlainText; wrapMode: Text.WrapAnywhere
                font.family: "monospace"; font.pixelSize: 12; color: job.ui.dim
            }
        }
    }

    // uninstall confirmation, in place (same pattern as deleting a video's output)
    ColumnLayout {
        visible: job.confirming && !!job.app
        Layout.fillWidth: true; spacing: 6
        Caption { Layout.fillWidth: true; color: job.ui.ink; text: "Remove " + (job.app ? job.app.name : "") + "? This deletes:" }
        Repeater {
            model: job.app ? job.app.removal.remove.slice(0, 5) : []
            Caption { required property string modelData; Layout.fillWidth: true; text: "·  " + modelData; elide: Text.ElideMiddle }
        }
        Caption {
            visible: job.app && job.app.removal.remove.length > 5
            text: "and " + (job.app ? job.app.removal.remove.length - 5 : 0) + " more"
        }
        Caption {
            visible: job.app && job.app.removal.data.length > 0
            Layout.fillWidth: true; wrapMode: Text.Wrap; elide: Text.ElideNone
            text: job.purge ? "Your data goes too: " + (job.app ? job.app.removal.data.join(", ") : "") : "Your data stays: " + (job.app ? job.app.removal.data.join(", ") : "")
        }
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 4
        Caption {
            Layout.fillWidth: true
            text: job.confirming ? "This cannot be undone" : job.finished ? "" : job.j.stage || ""
            visible: !job.finished || job.confirming
        }
        Item { Layout.fillWidth: true; visible: job.finished && !job.confirming }
        Act {
            visible: !job.finished && job.logLines.length > 0
            text: job.showLog ? "Hide details" : "Details"
            onClicked: job.showLog = !job.showLog
        }
        Act {
            visible: !job.finished
            text: "Cancel"; hint: "Stop setting this up"
            onClicked: job.action("cancel", job.key)
        }
        Act {
            visible: job.finished && !job.confirming && !!job.res && !!job.res.log_path
            text: "Log"; symbol: "description"; fallback: "▤"; hint: "Open the full setup log"
            onClicked: Qt.openUrlExternally(job.repo.fileUrl(job.res.log_path))
        }
        Act {
            visible: job.finished && !job.confirming && !!job.app && !!job.app.folder
            text: "Folder"; symbol: "folder"; fallback: "▸"; hint: "Open the project folder"
            onClicked: Qt.openUrlExternally(job.repo.fileUrl(job.app.folder))
        }
        Act {
            visible: job.confirming && !!job.app && job.app.removal.data.length > 0
            text: job.purge ? "Keep my data" : "Delete data too"; selected: job.purge
            onClicked: job.purge = !job.purge
        }
        Act {
            visible: job.finished && !!job.app && !job.confirming
            text: "Uninstall"; selected: true; accent: job.ui.danger
            onClicked: job.confirming = true
        }
        Act {
            visible: job.confirming
            text: "Keep"
            onClicked: { job.confirming = false; job.purge = false }
        }
        Act {
            visible: job.confirming
            text: "Remove"; accent: job.ui.danger; primary: true
            onClicked: { job.repo.appCmd("uninstall", job.app.slug, { purge_data: job.purge }); job.confirming = false; job.action("dismiss", job.key) }
        }
        Act {
            visible: job.finished && !!job.app && !job.confirming && job.app.can_start
            primary: !!job.app && !job.app.running
            text: job.app && job.app.running ? "Stop" : "Start"
            onClicked: job.repo.appCmd(job.app.running ? "stop" : "run", job.app.slug)
        }
        Act {
            visible: job.finished && !!job.app && !job.confirming && !!job.app.url && job.app.running
            primary: true; text: "Open"; hint: job.app ? job.app.url : ""
            onClicked: job.repo.openUrl(job.app.url)
        }
    }
}
