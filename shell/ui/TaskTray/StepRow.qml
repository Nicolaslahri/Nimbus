import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One step of a running task: status glyph + label + status text, optional detail panel,
// and the plain-sentence failure block with Retry / Edit / Skip. Used by TaskTray only.
// step: {id,label,status,elapsed,detail,error}; detail is a string (output) or {command,args,output,screenshot}.
Item {
    id: row
    property var step: ({})
    property int pos: 0               // 1-based position, for the spoken "n of m"
    property int count: 0
    property bool current: false      // keyboard cursor is on this row
    property bool trayFocused: false
    property bool tailLine: true      // connector down to the next row
    property bool open: false         // detail panel expanded
    property bool chevron: false      // show the expand chevron even without detail (collapsed tray)
    property int inset: 8
    property int gutter: 28
    property int gap: 12
    signal toggled()
    signal retry()
    signal edit()
    signal skip()

    readonly property string st: step.status || "queued"
    readonly property var meta: ({
        "queued":   ["radio_button_unchecked", qsTr("Queued"),    "faint"],
        "running":  ["",                       qsTr("Running"),   "accent"],
        "waiting":  ["hourglass_empty",        qsTr("Waiting"),   "warning"],
        "done":     ["check",                  qsTr("Done"),      "success"],
        "skipped":  ["skip_next",              qsTr("Skipped"),   "faint"],
        "failed":   ["error",                  qsTr("Failed"),    "danger"],
        "noeffect": ["block",                  qsTr("No effect"), "warning"],
        "verified": ["check_circle",           qsTr("Verified"),  "success"]
    })
    readonly property var m: meta[st] || meta["queued"]
    readonly property color toneColor: m[2] === "success" ? Theme.success : m[2] === "danger" ? Theme.danger
        : m[2] === "warning" ? Theme.warning : m[2] === "accent" ? Theme.accentText : Theme.textFaint
    readonly property bool failed: st === "failed"
    readonly property bool finished: st === "done" || st === "verified" || st === "skipped" || st === "noeffect"
    readonly property var d: (step.detail !== null && typeof step.detail === "object") ? step.detail
        : (step.detail ? ({ "output": String(step.detail) }) : ({}))
    readonly property string argsText: (d.args && typeof d.args !== "string" && d.args.length !== undefined) ? Array.prototype.join.call(d.args, " ") : (d.args ? String(d.args) : "")
    readonly property string shotUrl: !d.screenshot ? "" : (String(d.screenshot).indexOf("://") > 0 ? d.screenshot : "file://" + d.screenshot)
    readonly property bool hasDetail: !!(d.command || argsText !== "" || d.output || d.screenshot)
    readonly property string elapsedText: (step.elapsed !== undefined && step.elapsed !== null && st !== "queued") ? fmt(step.elapsed) : ""
    readonly property string statusLine: m[1] + (elapsedText !== "" ? " · " + elapsedText : "")

    function fmt(s) {
        s = Number(s)
        if (isNaN(s) || s <= 0) return ""
        if (s < 10) return s.toFixed(1) + " s"
        if (s < 60) return Math.round(s) + " s"
        var mm = Math.floor(s / 60), ss = Math.round(s % 60)
        return mm + " m " + (ss < 10 ? "0" : "") + ss + " s"
    }

    implicitHeight: Math.max(Theme.rowH - 4, body.implicitHeight + 16)
    implicitWidth: 320
    Accessible.role: Accessible.ListItem
    Accessible.name: step.label || ""
    Accessible.description: statusLine + (failed && step.error ? ". " + step.error : "")
        + (pos > 0 && count > 0 ? ". " + qsTr("%1 of %2").arg(pos).arg(count) : "")
    Accessible.selected: current
    Accessible.onPressAction: toggled()

    Rectangle {
        anchors.fill: parent
        radius: Theme.r.sm
        color: row.current && row.trayFocused ? Theme.surfaceRaised
            : Qt.alpha(Theme.text, hover.hovered ? 0.05 : 0)
        border.width: row.current && row.trayFocused ? Theme.focusW : 0
        border.color: Theme.focusRing
        Behavior on color { ColorAnimation { duration: Motion.fast } }
    }

    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: row.inset; anchors.rightMargin: row.inset
        spacing: row.gap

        Item {
            Layout.preferredWidth: row.gutter
            Layout.fillHeight: true
            Layout.alignment: Qt.AlignTop
            Item {
                id: glyphBox
                y: 8
                width: parent.width; height: Type.line("body")
                Spinner { visible: row.st === "running"; anchors.centerIn: parent; size: 18; color: row.toneColor }
                Icon {
                    visible: row.st !== "running"
                    anchors.centerIn: parent
                    name: row.m[0]; size: 20; color: row.toneColor
                    filled: row.st === "verified" || row.st === "failed"
                }
            }
            Rectangle {
                visible: row.tailLine
                x: (parent.width - width) / 2
                y: glyphBox.y + glyphBox.height + 2
                width: Theme.hc ? 2 : 1
                height: Math.max(0, parent.height - y)
                color: Theme.hc ? Theme.textDim : Theme.stroke
            }
        }

        ColumnLayout {
            id: body
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            Layout.topMargin: 8
            Layout.bottomMargin: 8
            spacing: 8

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: row.step.label || ""
                    role: row.st === "running" || row.failed ? "bodyStrong" : "body"
                    dim: row.st === "queued" || row.st === "skipped"
                    Accessible.ignored: true
                }
                Label {
                    Layout.alignment: Qt.AlignTop
                    text: row.statusLine
                    role: "caption"
                    color: row.toneColor
                    wrapMode: Text.NoWrap
                    Accessible.ignored: true
                }
                Icon {
                    visible: row.hasDetail || row.chevron
                    Layout.alignment: Qt.AlignTop
                    name: row.open ? "expand_less" : "expand_more"
                    size: 20
                    color: Theme.textDim
                }
            }

            // failure: one plain sentence, then the three ways out
            ColumnLayout {
                visible: row.failed
                Layout.fillWidth: true
                spacing: 8
                Label {
                    Layout.fillWidth: true
                    text: row.step.error || qsTr("This step did not work.")
                    Accessible.ignored: true
                }
                RowLayout {
                    spacing: 8
                    Button { text: qsTr("Retry"); variant: "primary"; iconName: "replay"; onClicked: row.retry()
                        Accessible.description: qsTr("Shortcut R") }
                    Button { text: qsTr("Edit"); variant: "subtle"; iconName: "edit"; onClicked: row.edit()
                        Accessible.description: qsTr("Shortcut E") }
                    Button { text: qsTr("Skip"); variant: "subtle"; iconName: "skip_next"; onClicked: row.skip()
                        Accessible.description: qsTr("Shortcut S") }
                }
            }

            // detail: command, args, output, screenshot
            Rectangle {
                visible: row.open && row.hasDetail
                Layout.fillWidth: true
                implicitHeight: detailCol.implicitHeight + 20
                radius: Theme.r.sm
                color: Theme.surfaceInput
                border.width: 1
                border.color: Theme.hc ? Theme.text : Theme.stroke
                Accessible.role: Accessible.Grouping
                Accessible.name: qsTr("Details")
                ColumnLayout {
                    id: detailCol
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 8
                    ColumnLayout {
                        visible: !!row.d.command
                        Layout.fillWidth: true; spacing: 2
                        Label { text: qsTr("Command"); role: "caption"; dim: true }
                        Label { Layout.fillWidth: true; text: row.d.command || ""; role: "mono"; wrapMode: Text.WrapAnywhere }
                    }
                    ColumnLayout {
                        visible: row.argsText !== ""
                        Layout.fillWidth: true; spacing: 2
                        Label { text: qsTr("Arguments"); role: "caption"; dim: true }
                        Label { Layout.fillWidth: true; text: row.argsText; role: "mono"; wrapMode: Text.WrapAnywhere }
                    }
                    ColumnLayout {
                        visible: !!row.d.output
                        Layout.fillWidth: true; spacing: 2
                        Label { text: qsTr("Output"); role: "caption"; dim: true }
                        Label {
                            Layout.fillWidth: true
                            text: row.d.output || ""
                            role: "mono"
                            wrapMode: Text.WrapAnywhere
                            maximumLineCount: 8
                            elide: Text.ElideRight
                        }
                    }
                    ColumnLayout {
                        visible: shot.status === Image.Ready
                        Layout.fillWidth: true; spacing: 4
                        Label { text: qsTr("Screenshot"); role: "caption"; dim: true }
                        Rectangle {
                            Layout.preferredWidth: Math.min(shot.paintedWidth, 360) + 2
                            Layout.preferredHeight: shot.paintedHeight + 2
                            color: "transparent"
                            clip: true
                            radius: Theme.r.xs
                            border.width: 1
                            border.color: Theme.stroke
                            Image {
                                id: shot
                                anchors.centerIn: parent
                                width: 360; height: 150
                                source: row.shotUrl
                                fillMode: Image.PreserveAspectFit
                                asynchronous: true
                                Accessible.role: Accessible.Graphic
                                Accessible.name: qsTr("Screenshot of this step")
                            }
                        }
                    }
                }
            }
        }
    }

    HoverHandler { id: hover }
    TapHandler { onTapped: row.toggled() }
}
