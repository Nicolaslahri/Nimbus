pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// The mode switcher: one row of buttons (Work, Gaming, Streaming, Focus, and your own) and an Auto toggle, with what
// the current mode does underneath. Shared by the Linux and Windows bars. The daemon sends the "profile" event that
// fills ui.profile; clicking sends {cmd: "profile"} back through ui.setProfile / ui.setAutoProfiles.
Rectangle {
    id: chip
    required property var ui
    readonly property var p: ui.profile || ({})
    readonly property var list: p.profiles || []

    Layout.fillWidth: true
    implicitHeight: col.implicitHeight + 20
    visible: ui.expanded && list.length > 1 && !ui.busy && !ui.askConsent && ui.confirm === null && !ui.showSettings
    radius: 14
    color: ui.glass
    border.color: ui.hairline
    onVisibleChanged: if (visible) arrive.restart()
    NumberAnimation { id: arrive; target: chip; property: "opacity"; from: 0; to: 1; duration: 140 }

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: 10 }
        spacing: 4
        RowLayout {
            Layout.fillWidth: true
            spacing: 2
            Repeater {
                model: chip.list
                delegate: NimbusButton {
                    required property var modelData
                    ui: chip.ui
                    symbol: modelData.icon || ""
                    fallback: ""
                    text: modelData.name
                    hint: modelData.blurb || ""
                    selected: chip.p.id === modelData.id
                    onClicked: chip.ui.setProfile(modelData.id)
                }
            }
            Item { Layout.fillWidth: true }
            NimbusButton {
                ui: chip.ui
                symbol: "autorenew"
                fallback: "↻"
                text: "Auto"
                hint: chip.p.auto ? "Modes follow the apps you run. Click to stop." : "Click to let modes follow the apps you run."
                selected: chip.p.auto === true
                onClicked: chip.ui.setAutoProfiles(!(chip.p.auto === true))
            }
        }
        Text {
            Layout.fillWidth: true
            Layout.leftMargin: 8
            text: chip.p.summary || ""
            textFormat: Text.PlainText
            elide: Text.ElideRight
            color: chip.ui.dim
            font.family: chip.ui.sans
            font.pixelSize: 12
        }
    }
}
