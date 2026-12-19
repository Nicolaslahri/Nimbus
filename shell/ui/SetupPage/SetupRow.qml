import QtQuick
import QtQuick.Layouts
import "../OnboardingWizard"

// One step on Settings > Setup: icon, title, status badge (glyph plus words, never colour alone), one line of
// reason, and one button. Look tokens only.
//
//   status: ok | warn | fail | todo | skip | na | checking     (the daemon's step statuses)
Rectangle {
    id: root
    property string stepId: ""
    property string iconName: "settings"
    property string title: ""
    property string status: "todo"
    property string reason: ""
    property bool isRequired: false
    property bool isNew: false                // added in a later version: a small "New" tag, never a wizard replay
    property string tone: ""                  // "caution" paints Needs attention amber instead of red (denied, conflicts)
    property string buttonText: ""            // empty = no button (not applicable, or still checking)
    property bool divider: false

    signal activated()

    // Badge words and looks. todo is "Needs attention" only for the required step; an optional step nobody did is Skipped.
    readonly property string kind: status === "ok" ? "ready"
        : status === "na" ? "na"
        : status === "checking" ? "checking"
        : status === "skip" ? "skipped"
        : (status === "todo" && !isRequired) ? "skipped"
        : "needs"
    readonly property string badgeText: kind === "ready" ? Copy.setup.statusReady : kind === "needs" ? Copy.setup.statusNeeds
        : kind === "skipped" ? Copy.setup.statusSkipped : kind === "checking" ? Copy.setup.statusChecking : Copy.setup.statusNa
    readonly property string badgeGlyph: kind === "ready" ? "check_circle" : kind === "needs" ? (status === "fail" && tone !== "caution" ? "error" : "warning")
        : kind === "skipped" ? "skip_next" : kind === "checking" ? "sync" : "remove"
    readonly property color badgeInk: kind === "ready" ? Look.cyan : kind === "needs" ? (status === "fail" && tone !== "caution" ? Look.danger : Look.amber) : Look.dim

    function focusButton() { if (action.visible) action.forceActiveFocus() }

    implicitWidth: 560
    implicitHeight: Math.max(64, line.implicitHeight + 24)
    radius: Look.rTile
    color: Look.tile
    border.width: 1
    border.color: Look.tileLine
    Accessible.role: Accessible.ListItem
    Accessible.name: title + ", " + badgeText
    Accessible.description: reason

    RowLayout {
        id: line
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; leftMargin: 14; rightMargin: 14 }
        spacing: 12

        Rectangle {
            Layout.alignment: Qt.AlignTop
            implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
            color: root.kind === "ready" ? Qt.alpha(Look.cyan, 0.16) : Look.tile
            Glyph {
                anchors.centerIn: parent
                name: root.kind === "ready" ? "check" : root.iconName
                size: 20
                color: root.kind === "ready" ? Look.cyan : Look.ink
                opacity: root.kind === "na" ? 0.5 : 1
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 3
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Txt {
                    role: "step"
                    text: root.title
                    wrapMode: Text.NoWrap
                    elide: Text.ElideRight
                    Layout.maximumWidth: 260
                    color: root.kind === "na" ? Look.dim : Look.ink
                    Accessible.ignored: true
                }
                // Status badge
                Rectangle {
                    implicitHeight: 22
                    implicitWidth: badgeRow.implicitWidth + 14
                    radius: 8
                    color: root.kind === "ready" || root.kind === "needs" ? Qt.alpha(root.badgeInk, 0.14) : Look.tile
                    border.width: 1
                    border.color: root.kind === "ready" || root.kind === "needs" ? Qt.alpha(root.badgeInk, 0.4) : Look.tileLine
                    Accessible.ignored: true
                    Row {
                        id: badgeRow
                        anchors.centerIn: parent
                        spacing: 4
                        Glyph { name: root.badgeGlyph; size: 14; color: root.badgeInk; anchors.verticalCenter: parent.verticalCenter }
                        Txt {
                            text: root.badgeText
                            role: "fine"
                            wrapMode: Text.NoWrap
                            font.weight: Font.Medium
                            color: root.badgeInk
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }
                }
                Txt {
                    visible: root.isNew
                    role: "fine"
                    wrapMode: Text.NoWrap
                    font.weight: Font.Medium
                    text: Copy.setup.statusNew
                    color: Look.cyan
                    Accessible.ignored: true
                }
                Item { Layout.fillWidth: true }
            }
            Txt { Layout.fillWidth: true; visible: root.reason !== ""; role: "detail"; text: root.reason; Accessible.ignored: true }
        }

        Btn {
            id: action
            Layout.alignment: Qt.AlignVCenter
            visible: root.buttonText !== ""
            text: root.buttonText
            // Fix is the loud one; Set up and Re-run stay quiet. The page has no primary button of its own.
            selected: root.kind === "needs"
            onClicked: root.activated()
            Accessible.name: root.buttonText + " " + root.title
        }
    }
}
