import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Folder access: the folders Nimbus may read and write, the switches for what it may do, and the activity log.
// Shared by the Linux and Windows bars. Opens on "show folder access"; talks to nimbusd with the "grants" command.
Rectangle {
    id: card
    required property var ui
    readonly property var g: ui.grants || ({})
    readonly property var caps: g.capabilities || ({})
    readonly property var folders: (g.folders || []).concat(g.always || [])
    readonly property var log: g.log || ({})
    readonly property var names: ({ files: "Files", browser: "Browser", mail: "Messages", shell: "Shell commands", screen: "Screen control" })

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 36
    visible: ui.expanded && ui.showGrants && ui.grants !== null && !ui.askConsent && ui.confirm === null
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.ui.cyan, 0.06)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(card.ui.cyan, 0.28)
    onVisibleChanged: if (visible) arrive.restart()
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }

    function send(o) { ui.toClient(Object.assign({ cmd: "grants" }, o)) }

    ColumnLayout {
        id: body
        x: 20; y: 18; width: parent.width - 40; spacing: 12
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true; text: "Folder access"
                font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
            }
            Text {
                text: "Close"; font.family: card.ui.sans; font.pixelSize: 13
                color: closeMa.containsMouse ? card.ui.ink : card.ui.dim
                MouseArea { id: closeMa; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true
                    cursorShape: Qt.PointingHandCursor; onClicked: card.ui.showGrants = false }
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; visible: (card.g.working || "") !== ""
            text: "Working folder for this task: " + card.g.working
            font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.cyan
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap
            text: "Nimbus reads and writes only in these folders. Anything else asks you first, and deleting for good always asks."
            font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
        }
        Repeater {
            model: card.folders
            delegate: RowLayout {
                required property string modelData
                Layout.fillWidth: true; spacing: 8
                Text {
                    Layout.fillWidth: true; elide: Text.ElideMiddle; text: modelData
                    font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
                }
                Text {
                    text: "Remove"; font.family: card.ui.sans; font.pixelSize: 13
                    color: rmMa.containsMouse ? card.ui.danger : card.ui.dim
                    MouseArea { id: rmMa; anchors.fill: parent; anchors.margins: -6; hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor; onClicked: card.send({ op: "remove", path: modelData }) }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 8
            Rectangle {
                Layout.fillWidth: true; implicitHeight: 34; radius: 12; color: Qt.rgba(1, 1, 1, 0.06)
                TextInput {
                    id: folderInput
                    anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; verticalAlignment: TextInput.AlignVCenter
                    font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink; clip: true
                    onAccepted: addBtn.clicked()
                    Text { visible: !parent.text; anchors.verticalCenter: parent.verticalCenter; text: "Add a folder, like ~/Projects"
                        font: parent.font; color: card.ui.dim }
                }
            }
            NimbusButton {
                id: addBtn
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 34; text: "Add"
                enabled: folderInput.text.trim() !== ""
                onClicked: { card.send({ op: "add", path: folderInput.text.trim() }); folderInput.text = "" }
            }
        }
        Flow {
            Layout.fillWidth: true; spacing: 8
            Repeater {
                model: Object.keys(card.names)
                delegate: NimbusButton {
                    required property string modelData
                    readonly property bool on: card.caps[modelData] !== false
                    ui: card.ui; implicitHeight: 32; accent: on ? card.ui.cyan : card.ui.ink; selected: on
                    text: card.names[modelData] + (on ? "  on" : "  off")
                    onClicked: card.send({ op: "toggle", name: modelData, on: !on })
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 8
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap
                text: (card.log.events || 0) + " things logged" + (card.log.intact === false ? ". The log was changed after it was written." : ". The log is intact.")
                font.family: card.ui.sans; font.pixelSize: 13; color: card.log.intact === false ? card.ui.danger : card.ui.dim
            }
            NimbusButton {
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 32; text: "Export log"
                onClicked: card.send({ op: "export" })
            }
        }
    }
}
