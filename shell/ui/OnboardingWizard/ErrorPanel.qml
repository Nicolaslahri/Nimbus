import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T

// A failure, in the user's words. Give it an error code (nimbus_onboarding/errors.py) and it shows the title, one
// plain sentence, ONE fix button, a Details toggle (sanitised) and optionally Retry. Copy.qml owns every string.
//
//   ErrorPanel { code: ev.code; detail: ev.detail; onFix: (cmd) => host.run(cmd); onRetry: step.retry() }
//
// Danger red for failures, amber for caution (denied, conflicts, slower). Look tokens only.
Rectangle {
    id: root
    property string code: "unknown"
    property string detail: ""                // already sanitised by the daemon; redacted again here before it is shown
    property bool showRetry: false            // an extra quiet Retry next to the fix (when the fix is not itself a retry)
    property bool primaryFix: false           // promote the fix to the screen's one primary button
    property bool detailsOpen: false
    signal fix(string command)
    signal retry()

    readonly property var entry: Copy.error(code)
    readonly property bool caution: entry.tone === "caution"
    readonly property color tone: caution ? Look.amber : Look.danger
    readonly property string safeDetail: Copy.redact(detail)
    readonly property bool fixIsRetry: entry.fixCommand === "retry"

    implicitWidth: Look.cardWidth - 2 * Look.pad
    implicitHeight: col.implicitHeight + 28
    radius: Look.rTile + 1
    color: Qt.alpha(tone, 0.07)
    border.width: 1
    border.color: Qt.alpha(tone, 0.38)
    Accessible.role: Accessible.AlertMessage
    Accessible.name: entry.title
    Accessible.description: entry.body

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 12
            Rectangle {
                Layout.alignment: Qt.AlignTop
                implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                color: Qt.alpha(root.tone, 0.16)
                Glyph { anchors.centerIn: parent; name: root.entry.icon; size: 20; color: root.tone }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Txt { Layout.fillWidth: true; role: "step"; text: root.entry.title; Accessible.ignored: true }
                Txt { Layout.fillWidth: true; role: "detail"; text: root.entry.body; Accessible.ignored: true }
            }
        }

        // Details: the sanitised message from the system, behind a toggle. Selectable so it can be copied.
        Rectangle {
            Layout.fillWidth: true
            visible: root.detailsOpen && root.safeDetail !== ""
            implicitHeight: detailCol.implicitHeight + 20
            radius: Look.rInput
            color: Look.input
            border.width: 1
            border.color: Look.tileLine
            ColumnLayout {
                id: detailCol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 10 }
                spacing: 2
                Txt { Layout.fillWidth: true; role: "fine"; text: root.entry.detailsHint }
                T.TextArea {
                    Layout.fillWidth: true
                    padding: 0
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.Wrap
                    text: root.safeDetail
                    font.family: Look.sans; font.pixelSize: Look.sizeFine
                    color: Look.ink
                    background: null
                    Accessible.name: root.entry.detailsHint
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Look.gapSmall
            Btn {
                text: root.entry.fixLabel
                primary: root.primaryFix
                selected: !root.primaryFix
                accent: root.primaryFix ? Look.cyan : root.tone
                onClicked: root.fix(root.entry.fixCommand)
            }
            Btn {
                visible: root.showRetry && !root.fixIsRetry
                text: Copy.setup.retry
                iconName: "refresh"
                onClicked: root.retry()
            }
            Item { Layout.fillWidth: true }
            Btn {
                visible: root.safeDetail !== ""
                text: root.detailsOpen ? Copy.setup.hideDetails : Copy.setup.details
                iconName: root.detailsOpen ? "expand_less" : "expand_more"
                onClicked: root.detailsOpen = !root.detailsOpen
            }
        }
    }
}
