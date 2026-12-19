import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"
import "HistoryUtil.js" as U

// Right-hand drawer: one past task. Enter = Run again (first focus), Esc = close.
// entry is a normalized entry (see HistoryUtil.norm). stored = false when privacy keeps requests only.
FocusScope {
    id: root
    property var entry: null
    property bool stored: true
    property real now: 0
    signal closeRequested()
    signal runAgain(string id)
    signal copyRequest(string text)

    readonly property bool has: entry !== null && entry !== undefined
    readonly property var steps: has ? entry.steps : []
    function focusPrimary() { runBtn.forceActiveFocus(Qt.TabFocusReason) }

    Accessible.role: Accessible.Pane
    Accessible.name: has ? qsTr("Details: %1").arg(entry.request) : qsTr("Details")
    Keys.onEscapePressed: root.closeRequested()

    Elevation { level: 2; radius: Theme.r.lg; visible: Theme.shadows }
    Rectangle {
        anchors.fill: parent
        radius: Theme.r.lg
        color: Theme.surfaceBase
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: Theme.sp.lg
        spacing: Theme.sp.md

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Label { text: qsTr("Task"); role: "caption"; dim: true; Layout.fillWidth: true; Accessible.role: Accessible.Heading }
            IconButton { iconName: "close"; tip: qsTr("Close details"); onClicked: root.closeRequested() }
        }

        Flickable {
            id: flick
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: width
            contentHeight: body.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            interactive: contentHeight > height
            T.ScrollBar.vertical: Scroller {}

            ColumnLayout {
                id: body
                width: flick.width - (flick.interactive ? 10 : 0)
                spacing: Theme.sp.lg
                visible: root.has

                Label { Layout.fillWidth: true; text: root.has ? root.entry.request : ""; role: "subtitle"
                    maximumLineCount: 4; elide: Text.ElideRight; textFormat: Text.PlainText }

                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Badge { text: root.has && root.entry.ok ? qsTr("Done") : qsTr("Failed")
                        icon: root.has && root.entry.ok ? "check" : "error"
                        tone: root.has && root.entry.ok ? "success" : "danger" }
                    Badge { visible: root.has && root.entry.duration >= 0; text: root.has ? U.durationLabel(root.entry.duration) : ""; icon: "schedule" }
                    Badge { visible: root.has && root.entry.model !== ""; text: root.has ? root.entry.model : ""; icon: "psychology" }
                    Badge { visible: root.has && root.entry.mode !== ""; text: root.has ? root.entry.mode : "" }
                }
                Label { Layout.fillWidth: true; role: "caption"; faint: true
                    text: root.has ? U.fullWhen(root.entry.ts, Qt.locale()) : "" }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.xs
                    Label { text: qsTr("Result"); role: "bodyStrong"; Accessible.role: Accessible.Heading }
                    Label {
                        Layout.fillWidth: true
                        readonly property string said: !root.has ? "" : root.entry.ok ? (root.entry.said !== "" ? root.entry.said : root.entry.result)
                            : root.entry.result.replace(/^(failed|error):\s*/i, "")
                        text: !root.stored ? qsTr("Not saved. Your privacy setting keeps only the request.")
                            : said !== "" ? said : qsTr("No result recorded.")
                        dim: !root.stored || said === ""
                        maximumLineCount: 12; elide: Text.ElideRight; textFormat: Text.PlainText
                    }
                }

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.xs
                    Label { text: root.steps.length > 0 ? qsTr("Steps (%1)").arg(root.steps.length) : qsTr("Steps"); role: "bodyStrong"; Accessible.role: Accessible.Heading }
                    Label {
                        visible: root.steps.length === 0
                        Layout.fillWidth: true; dim: true
                        text: root.stored ? qsTr("No steps were recorded for this task.") : qsTr("Not saved. Your privacy setting keeps only the request.")
                    }
                    Repeater {
                        model: root.steps
                        delegate: RowLayout {
                            id: stepRow
                            required property var modelData
                            required property int index
                            Layout.fillWidth: true
                            spacing: Theme.sp.sm
                            Accessible.role: Accessible.ListItem
                            Accessible.name: qsTr("Step %1: %2, %3").arg(index + 1).arg(modelData.label).arg(modelData.ok ? qsTr("done") : qsTr("failed"))
                            Icon { name: stepRow.modelData.ok ? "check" : "error"; size: 20
                                color: stepRow.modelData.ok ? Theme.textDim : Theme.danger
                                Layout.alignment: Qt.AlignTop; Accessible.ignored: true }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 0
                                Label { Layout.fillWidth: true; text: stepRow.modelData.label; textFormat: Text.PlainText; Accessible.ignored: true }
                                Label { visible: stepRow.modelData.error !== ""; Layout.fillWidth: true; text: stepRow.modelData.error
                                    role: "caption"; textFormat: Text.PlainText; color: Theme.danger; Accessible.ignored: true }
                            }
                        }
                    }
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Button {
                id: runBtn
                Layout.fillWidth: true
                text: qsTr("Run again")
                variant: "primary"
                iconName: "replay"
                enabled: root.has
                focus: true
                KeyNavigation.tab: copyBtn
                onClicked: root.runAgain(root.entry.id)
                Keys.onReturnPressed: if (enabled) clicked()
                Keys.onEnterPressed: if (enabled) clicked()
                Accessible.description: qsTr("Sends this request to Nimbus again. Risky requests still ask first.")
            }
            IconButton {
                id: copyBtn
                iconName: "content_copy"; tip: qsTr("Copy request")
                enabled: root.has
                onClicked: root.copyRequest(root.entry.request)
            }
        }
    }
}
