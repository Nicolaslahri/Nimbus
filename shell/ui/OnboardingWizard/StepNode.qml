import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One stop on the stepper: status glyph (or step number) in a ring, caption under it.
T.AbstractButton {
    id: root
    property int index: 0
    property int total: 1
    property string stepId: ""
    property string status: "todo"       // ok | todo | warn | fail | skip | checking
    property bool current: false
    property bool compact: false         // narrow window: only the current step shows its label
    readonly property string glyph: status === "ok" ? "check" : status === "fail" ? "error" : status === "warn" ? "warning"
        : status === "skip" ? "remove" : ""
    readonly property color ink: status === "ok" ? Theme.success : status === "fail" ? Theme.danger
        : status === "warn" ? Theme.warning : current ? Theme.accentText : Theme.textDim
    readonly property string statusWord: status === "ok" ? qsTr("done") : status === "fail" ? qsTr("needs attention")
        : status === "warn" ? qsTr("needs a look") : status === "skip" ? qsTr("skipped for now") : status === "checking" ? qsTr("checking") : qsTr("not done")
    implicitWidth: compact ? 44 : 84
    implicitHeight: compact ? 28 : 28 + 6 + cap.implicitHeight
    focusPolicy: Qt.StrongFocus
    hoverEnabled: true
    Accessible.role: Accessible.PageTab
    Accessible.name: qsTr("Step %1 of %2: %3, %4").arg(index + 1).arg(total).arg(text).arg(statusWord)
    Accessible.selected: current

    contentItem: Item {
        Rectangle {
            id: ring
            width: 28; height: 28; radius: 14
            anchors.horizontalCenter: parent.horizontalCenter
            color: root.current ? Theme.tint(Theme.accent, 0.16) : root.status === "ok" ? Theme.tint(Theme.success, 0.14) : "transparent"
            border.width: root.current ? 2 : 1
            border.color: Theme.hc ? Theme.text : root.current ? Theme.accent : root.status === "todo" || root.status === "skip" ? Theme.strokeStrong : root.ink
            Behavior on color { ColorAnimation { duration: Motion.base } }
            Icon { anchors.centerIn: parent; visible: root.glyph !== ""; name: root.glyph; size: 16; color: root.ink }
            Label { anchors.centerIn: parent; visible: root.glyph === "" && root.status !== "checking"; text: root.index + 1; role: "caption"; color: root.ink; wrapMode: Text.NoWrap; Accessible.ignored: true }
            Spinner { anchors.centerIn: parent; visible: root.status === "checking"; size: 16 }
        }
        Label {
            id: cap
            anchors { top: ring.bottom; topMargin: 6; horizontalCenter: parent.horizontalCenter }
            width: Math.min(implicitWidth, root.width)
            text: root.text
            role: "caption"
            color: root.current ? Theme.text : Theme.textDim
            font.weight: root.current ? Font.DemiBold : Font.Normal
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.NoWrap
            elide: Text.ElideRight
            visible: !root.compact
            Accessible.ignored: true
        }
    }
    background: Rectangle {
        radius: Theme.r.sm
        color: Qt.alpha(Theme.text, root.down ? 0.08 : root.hovered ? 0.05 : 0)
    }
    FocusRing { target: root; visible: root.visualFocus }
}
