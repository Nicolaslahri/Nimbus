import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"
import "Money.js" as M

// One model: name, tokens and calls, share of the month, cost. One tab stop; read as a single sentence.
T.Control {
    id: root
    property string name: ""
    property real cost: 0
    property real tokenCount: 0
    property real callCount: 0
    property real share: 0                 // 0..1 of month cost
    property bool free: false              // local model
    property bool unpriced: false          // no price known, cost is not an estimate we can give
    property string currency: "USD"
    property int pos: 0
    property int count: 0
    readonly property string costText: free ? qsTr("Free") : unpriced && cost <= 0 ? qsTr("No price") : M.money(cost, currency)
    readonly property string detail: {
        var p = []
        if (tokenCount > 0) p.push(qsTr("%1 tokens").arg(M.tokens(tokenCount)))
        if (callCount > 0) p.push(callCount === 1 ? qsTr("1 call") : qsTr("%1 calls").arg(callCount))
        return p.join("  ·  ")
    }
    focusPolicy: Qt.StrongFocus
    topPadding: Theme.sp.sm; bottomPadding: Theme.sp.sm
    implicitHeight: Math.max(Theme.rowH + 8, contentItem.implicitHeight + topPadding + bottomPadding)
    implicitWidth: 480
    Accessible.role: Accessible.ListItem
    Accessible.name: name
    Accessible.description: costText + (detail !== "" ? ". " + detail : "")
        + (!free && !unpriced && share > 0 ? qsTr(". %1 percent of the month").arg(Math.round(share * 100)) : "")
        + ". " + qsTr("%1 of %2").arg(pos + 1).arg(count)

    background: Rectangle {
        radius: Theme.r.sm
        color: Qt.alpha(Theme.text, hv.hovered ? 0.05 : 0)
        border.width: Theme.hc && root.visualFocus ? 1 : 0; border.color: Theme.text
        Behavior on color { ColorAnimation { duration: Motion.fast } }
    }
    HoverHandler { id: hv }
    FocusRing { target: root; radius: Theme.r.sm }

    contentItem: RowLayout {
        spacing: Theme.sp.lg
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            Label { Layout.fillWidth: true; text: root.name; role: "bodyStrong"; wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
            Label { Layout.fillWidth: true; visible: text !== ""; text: root.detail; role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
        }
        // share of the month, drawn as a bar and written as a number
        RowLayout {
            visible: !root.free && !(root.unpriced && root.cost <= 0)
            spacing: Theme.sp.sm
            Accessible.ignored: true
            Rectangle {
                Layout.preferredWidth: 64; Layout.preferredHeight: 4; radius: 2
                color: Theme.surfaceRaised
                border.width: Theme.hc ? 1 : 0; border.color: Theme.text
                Rectangle { width: parent.width * Math.max(0, Math.min(1, root.share)); height: parent.height; radius: 2; color: Theme.accent }
            }
            Label { Layout.preferredWidth: 36; horizontalAlignment: Text.AlignRight; text: Math.round(root.share * 100) + "%"; role: "caption"; dim: true; wrapMode: Text.NoWrap }
        }
        Label {
            Layout.minimumWidth: 64
            horizontalAlignment: Text.AlignRight
            text: root.costText; role: "bodyStrong"; wrapMode: Text.NoWrap
            color: root.free || root.unpriced ? Theme.textDim : Theme.text
            Accessible.ignored: true
        }
    }
}
