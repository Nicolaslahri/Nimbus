import QtQuick
import QtQuick.Layouts
import "../c"
import ".."

// Label + thin bar + percent. The number is always shown, so the bar is never the only signal.
RowLayout {
    id: root
    property string label: ""
    property int percent: 0
    property string tone: "accent"
    spacing: Theme.sp.sm
    Accessible.role: Accessible.ProgressBar
    Accessible.name: label
    Accessible.description: qsTr("%1 percent").arg(percent)
    Label { text: root.label; role: "caption"; dim: true; wrapMode: Text.NoWrap; Layout.preferredWidth: Math.max(implicitWidth, 64) }
    Rectangle {
        Layout.preferredWidth: 72; Layout.preferredHeight: 4; radius: 2
        color: Theme.surfaceRaised
        border.width: Theme.hc ? 1 : 0; border.color: Theme.text
        Rectangle { width: parent.width * root.percent / 100; height: parent.height; radius: 2; color: Theme.tone(root.tone) }
    }
    Label { text: qsTr("%1%").arg(root.percent); role: "caption"; wrapMode: Text.NoWrap }
}
