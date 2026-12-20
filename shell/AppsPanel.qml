pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// "My apps": everything Nimbus installed from GitHub, with start, stop, open, folder, update and uninstall.
// Uninstall asks first and lists what it removes; your own data is only deleted if you tick it.
RepoCard {
    id: card
    required property var stack
    readonly property var list: stack.apps || []
    property string confirming: ""     // slug waiting for "Remove"
    property bool purge: false
    visible: stack.showApps && !stack.bloom      // the bloom pill lists the apps (bloom/screen_beats.js "my-apps")
    pad: 18
    onVisibleChanged: if (!visible) { confirming = ""; purge = false }

    function ago(t) {
        if (!t) return ""
        const d = Math.max(0, Math.floor((Date.now() / 1000 - t) / 86400))
        return d < 1 ? "today" : d === 1 ? "yesterday" : d < 60 ? d + " days ago" : Math.round(d / 30) + " months ago"
    }
    function stateText(a) {
        if (a.running) return a.url ? "Running at " + a.url : "Running"
        return a.status === "verified" ? "Stopped" : a.status === "broken" ? "Needs attention" : "Installed, not checked"
    }

    RowLayout {
        Layout.fillWidth: true; spacing: 12
        Text {
            Layout.fillWidth: true
            text: "My apps"; color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold
        }
        Text {
            visible: card.list.length > 0
            text: card.list.length + (card.list.length === 1 ? " app" : " apps")
            color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
        }
        NimbusButton {
            ui: card.ui; symbol: "close"; fallback: "×"; hint: "Close"
            onClicked: card.stack.showApps = false
        }
    }
    Text {
        visible: card.list.length === 0
        Layout.fillWidth: true; wrapMode: Text.Wrap
        text: "Nothing installed from GitHub yet. Say “set up” and the name of a repo."
        color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 15
    }
    Flickable {
        id: flick
        visible: card.list.length > 0
        Layout.fillWidth: true
        implicitHeight: Math.min(236, rows.implicitHeight)
        contentHeight: rows.implicitHeight; clip: true; boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar {}
        ColumnLayout {
            id: rows
            width: flick.width - (flick.contentHeight > flick.height ? 12 : 0); spacing: 8
            Repeater {
                model: card.list
                Rectangle {
                    id: item
                    required property var modelData
                    readonly property bool asking: card.confirming === modelData.slug
                    Layout.fillWidth: true; implicitHeight: col.implicitHeight + 24; radius: 14
                    color: Qt.rgba(1, 1, 1, 0.06); border.color: asking ? Qt.alpha(card.ui.danger, 0.5) : Qt.rgba(1, 1, 1, 0.07)
                    ColumnLayout {
                        id: col
                        x: 14; y: 12; width: parent.width - 28; spacing: 8
                        RowLayout {
                            Layout.fillWidth: true; spacing: 10
                            Rectangle {
                                implicitWidth: 10; implicitHeight: 10; radius: 5
                                color: item.modelData.running ? card.ui.cyan : item.modelData.status === "broken" ? card.ui.danger : "#77789f"
                            }
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 2
                                Text {
                                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                                    text: item.modelData.name; color: card.ui.ink
                                    font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold
                                }
                                Text {
                                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                                    text: [card.stateText(item.modelData), item.modelData.commit ? "commit " + item.modelData.commit : "",
                                           card.ago(item.modelData.updated_at) ? "updated " + card.ago(item.modelData.updated_at) : ""].filter(Boolean).join("  ·  ")
                                    color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 12
                                }
                            }
                            NimbusButton {
                                visible: !item.asking && item.modelData.can_start
                                ui: card.ui; primary: !item.modelData.running; accent: card.ui.cyan; implicitHeight: 32
                                text: item.modelData.running ? "Stop" : "Start"
                                onClicked: card.stack.appCmd(item.modelData.running ? "stop" : "run", item.modelData.slug)
                            }
                            NimbusButton {
                                visible: !item.asking && item.modelData.running && !!item.modelData.url
                                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 32; text: "Open"
                                hint: item.modelData.url
                                onClicked: card.stack.openUrl(item.modelData.url)
                            }
                        }
                        RowLayout {
                            visible: !item.asking
                            Layout.fillWidth: true; spacing: 4
                            Item { Layout.fillWidth: true }
                            NimbusButton {
                                visible: !!item.modelData.folder
                                ui: card.ui; text: "Folder"; symbol: "folder"; fallback: "▸"; hint: "Open the project folder"
                                onClicked: Qt.openUrlExternally(card.stack.fileUrl(item.modelData.folder))
                            }
                            NimbusButton {
                                visible: !!item.modelData.log
                                ui: card.ui; text: "Log"; symbol: "description"; fallback: "▤"; hint: "Open the setup log"
                                onClicked: Qt.openUrlExternally(card.stack.fileUrl(item.modelData.log))
                            }
                            NimbusButton {
                                ui: card.ui; text: "Update"; symbol: "system_update_alt"; fallback: "↑"
                                hint: "Pull the newest version and rebuild; shows what changed first"
                                onClicked: card.stack.appCmd("update", item.modelData.slug)
                            }
                            NimbusButton {
                                ui: card.ui; text: "Uninstall"; selected: true; accent: card.ui.danger
                                onClicked: { card.purge = false; card.confirming = item.modelData.slug }
                            }
                        }
                        // uninstall confirmation: exactly what goes
                        ColumnLayout {
                            visible: item.asking
                            Layout.fillWidth: true; spacing: 6
                            Text {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                                text: "Remove " + item.modelData.name + "? This deletes:"
                                color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 14
                            }
                            Repeater {
                                model: item.modelData.removal.remove.slice(0, 6)
                                Text {
                                    required property string modelData
                                    Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                                    text: "·  " + modelData; color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
                                }
                            }
                            Text {
                                visible: item.modelData.removal.system.length > 0
                                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                                text: "Left in place, you remove these yourself: " + item.modelData.removal.system.join(", ")
                                color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
                            }
                            Text {
                                visible: item.modelData.removal.data.length > 0
                                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                                text: (card.purge ? "Your data goes too: " : "Your data stays: ") + item.modelData.removal.data.join(", ")
                                color: card.purge ? card.ui.danger : card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
                            }
                            RowLayout {
                                Layout.fillWidth: true; spacing: 4
                                Item { Layout.fillWidth: true }
                                NimbusButton {
                                    visible: item.modelData.removal.data.length > 0
                                    ui: card.ui; selected: card.purge; accent: card.ui.danger
                                    text: card.purge ? "Keep my data" : "Delete data too"
                                    onClicked: card.purge = !card.purge
                                }
                                NimbusButton { ui: card.ui; text: "Keep"; onClicked: card.confirming = "" }
                                NimbusButton {
                                    ui: card.ui; primary: true; accent: card.ui.danger; text: "Remove"
                                    onClicked: { card.stack.appCmd("uninstall", item.modelData.slug, { purge_data: card.purge }); card.confirming = "" }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
