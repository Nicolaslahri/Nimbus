import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Spend against a limit. The track runs 0 to 125 % of the limit so going over stays visible.
// Ticks mark 80 % and 100 %; each carries a text label, and the state is also spelled out in `status`.
Item {
    id: root
    property real spent: 0
    property real limit: 0                 // 0 = no limit set
    property string name: ""               // "Today", "This month"
    property string spentText: ""
    property string limitText: ""
    readonly property real span: 1.25
    readonly property real frac: limit > 0 ? spent / limit : 0
    // "none" | "ok" | "warn" | "over"
    readonly property string level: limit <= 0 ? "none" : frac >= 1 ? "over" : frac >= 0.8 ? "warn" : "ok"
    readonly property color ink: level === "over" ? Theme.danger : level === "warn" ? Theme.warning : Theme.accent
    readonly property real fill: Math.max(0, Math.min(1, frac / span))
    readonly property real x80: 0.8 / span
    readonly property real x100: 1 / span

    implicitHeight: col.implicitHeight
    implicitWidth: 240
    Accessible.role: Accessible.ProgressBar
    Accessible.name: qsTr("%1 usage").arg(name)
    Accessible.description: level === "none" ? qsTr("%1 spent, no limit set").arg(spentText)
        : qsTr("%1 of %2, %3 percent").arg(spentText).arg(limitText).arg(Math.round(frac * 100))
          + (level === "warn" ? qsTr(", warning, over 80 percent") : level === "over" ? qsTr(", over the limit") : "")

    ColumnLayout {
        id: col
        anchors.left: parent.left; anchors.right: parent.right
        spacing: 4
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: 14
            visible: root.level !== "none"
            Rectangle {
                id: track
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width; height: 6; radius: 3
                color: Theme.surfaceRaised
                border.width: Theme.hc ? 1 : 0; border.color: Theme.text
                clip: true
                Rectangle {
                    width: parent.width * root.fill; height: parent.height; radius: 3
                    color: root.ink
                    Behavior on width { NumberAnimation { duration: Motion.slow; easing.type: Motion.enter } }
                }
            }
            // tick marks: taller than the track so they read against the fill
            Repeater {
                model: [root.x80, root.x100]
                Rectangle {
                    required property real modelData
                    x: Math.round(track.width * modelData) - 1
                    anchors.verticalCenter: parent.verticalCenter
                    width: 2; height: 14; radius: 1
                    color: Theme.hc ? Theme.text : Theme.strokeStrong
                }
            }
        }
        // tick labels sit under their ticks
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: Type.line("caption")
            visible: root.level !== "none"
            Accessible.ignored: true
            Label {
                x: Math.min(parent.width - width, Math.max(0, parent.width * root.x80 - width / 2))
                text: "80%"; role: "caption"; faint: true; wrapMode: Text.NoWrap
            }
            Label {
                x: Math.min(parent.width - width, Math.max(0, parent.width * root.x100 - width / 2))
                text: "100%"; role: "caption"; faint: true; wrapMode: Text.NoWrap
            }
        }
    }
}
