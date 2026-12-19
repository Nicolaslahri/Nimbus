import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// system: {rows[{label,value,frac,icon?}]}. frac 0..1. >=0.85 warning "High", >=0.95 danger "Critical":
// icon + word + bar colour, never colour alone. Values stay Theme.text.
FocusScope {
    id: root
    property var payload: ({})
    signal copy(string text)
    readonly property var rows: payload.rows || []
    readonly property string copyText: rows.map(r => r.label + ": " + r.value).join("\n")
    function level(f) { return f >= 0.95 ? 2 : f >= 0.85 ? 1 : 0 }
    function levelWord(f) { var l = level(f); return l === 2 ? qsTr("Critical") : l === 1 ? qsTr("High") : "" }
    function levelColor(f) { var l = level(f); return l === 2 ? Theme.danger : l === 1 ? Theme.warning : Theme.accent }
    implicitWidth: 560
    implicitHeight: col.implicitHeight
    Accessible.role: Accessible.List
    Accessible.name: qsTr("System usage")

    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.md
        Repeater {
            model: root.rows
            RowLayout {
                id: r
                required property var modelData
                readonly property real f: Math.max(0, Math.min(1, modelData.frac === undefined ? 0 : modelData.frac))
                Layout.fillWidth: true
                spacing: Theme.sp.md
                Accessible.role: Accessible.ListItem
                Accessible.name: modelData.label + ", " + modelData.value + (root.levelWord(f) !== "" ? ", " + root.levelWord(f) : "")
                Icon { name: modelData.icon || ""; size: 20; color: Theme.textDim; Layout.preferredWidth: 20 }
                Label { Layout.preferredWidth: 96; text: modelData.label; wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
                Rectangle {
                    Layout.fillWidth: true
                    Layout.alignment: Qt.AlignVCenter
                    implicitHeight: 6
                    radius: 3
                    color: Theme.surfaceRaised
                    border.width: Theme.hc ? 1 : 0
                    border.color: Theme.text
                    Rectangle {
                        width: Math.max(parent.height, parent.width * r.f)
                        height: parent.height
                        radius: 3
                        color: root.levelColor(r.f)
                        Behavior on width { NumberAnimation { duration: Motion.slow; easing.type: Easing.OutCubic } }
                    }
                    Accessible.ignored: true
                }
                RowLayout {
                    Layout.preferredWidth: 176
                    Layout.minimumWidth: 176
                    Layout.maximumWidth: 176
                    Layout.fillWidth: false
                    spacing: Theme.sp.sm
                    Item { Layout.fillWidth: true }
                    Icon { visible: root.level(r.f) > 0; name: "warning"; size: 16; color: root.levelColor(r.f) }
                    Label { visible: root.level(r.f) > 0; text: root.levelWord(r.f); role: "caption"; color: root.levelColor(r.f); Accessible.ignored: true; wrapMode: Text.NoWrap }
                    Label {
                        text: modelData.value
                        role: "bodyStrong"
                        horizontalAlignment: Text.AlignRight
                        wrapMode: Text.NoWrap
                        elide: Text.ElideLeft
                        Layout.maximumWidth: 120

                        Accessible.ignored: true
                    }
                }
            }
        }
    }
}
