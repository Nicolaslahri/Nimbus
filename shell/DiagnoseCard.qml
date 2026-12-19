import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// "Test my setup": every check Nimbus ran, worst first, each with a plain reason and, where one exists, a button that
// fixes it. Shared by the Linux and Windows bars. ui.diagnose is {checks, summary, running} from nimbusd's "diagnose" event.
Rectangle {
    id: card
    required property var ui
    readonly property var res: ui.diagnose || ({})
    readonly property var checks: res.checks || []
    readonly property var sum: res.summary || ({})
    readonly property bool running: res.running === true
    readonly property bool icons: ui.iconFont   // asked once by the root: Qt.fontFamilies() lists every font

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 36
    visible: ui.expanded && ui.diagnose !== null && !ui.busy && !ui.askConsent && ui.confirm === null && !ui.showSettings
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.ui.cyan, 0.06)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(!running && (sum.fail || 0) > 0 ? card.ui.danger : card.ui.cyan, 0.3)
    onVisibleChanged: if (visible) arrive.restart()
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
    Connections { target: card.ui; function onBusyChanged() { if (card.ui.busy && !card.running) card.ui.diagnose = null } }

    function run() {
        ui.diagnose = { running: true, checks: [], summary: { head: "Checking…" } }
        ui.toClient({ cmd: "diagnose" })
    }
    function fix(f) {
        if (f.do === "signin") { ui.toClient({ cmd: "signin" }); ui.status = "Sign in in the window that opened…" }
        else if (f.do === "settings") { ui.page = 1; ui.showSettings = true }
        else if (f.do === "extension") ui.send("install your browser extension")
        else if (f.do === "rescan") ui.toClient({ cmd: "rescan" })
    }
    function tone(s) { return s === "ok" ? ui.cyan : s === "fail" ? ui.danger : s === "warn" ? "#ffca89" : ui.dim }
    function glyph(s) { return icons ? (s === "ok" ? "check" : s === "fail" ? "close" : s === "warn" ? "priority_high" : "remove")
                                     : (s === "ok" ? "✓" : s === "fail" ? "×" : s === "warn" ? "!" : "–") }

    ColumnLayout {
        id: body
        x: 20; y: 18; width: parent.width - 40; spacing: 12
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true; text: card.sum.head || ""
                font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
            }
            Text {
                visible: !card.running
                text: (card.sum.ok || 0) + " ok" + ((card.sum.warn || 0) + (card.sum.fail || 0) > 0
                      ? " · " + ((card.sum.warn || 0) + (card.sum.fail || 0)) + " to look at" : "")
                font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
            }
        }
        Flickable {
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(rows.implicitHeight, 330)
            contentHeight: rows.implicitHeight; clip: true
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar {}
            ColumnLayout {
                id: rows
                width: parent.width - 10; spacing: 10
                Repeater {
                    model: card.checks
                    delegate: RowLayout {
                        required property var modelData
                        Layout.fillWidth: true; spacing: 12
                        opacity: modelData.status === "off" ? 0.6 : 1
                        Rectangle {
                            implicitWidth: 28; implicitHeight: 28; radius: 10
                            color: Qt.alpha(card.tone(modelData.status), modelData.status === "off" ? 0.08 : 0.16)
                            Text {
                                anchors.centerIn: parent
                                font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                                font.pixelSize: 17; color: card.tone(modelData.status)
                                text: card.glyph(modelData.status)
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 1
                            Text { text: modelData.title; font.family: card.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold; color: card.ui.ink }
                            Text {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; text: modelData.detail
                                font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
                            }
                        }
                        NimbusButton {
                            visible: modelData.fix !== null && modelData.fix !== undefined
                            ui: card.ui; primary: modelData.status === "fail"; selected: modelData.status !== "fail"
                            accent: modelData.status === "fail" ? card.ui.cyan : card.ui.ink; implicitHeight: 30
                            text: modelData.fix ? modelData.fix.label : ""
                            onClicked: card.fix(modelData.fix)
                        }
                    }
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 8
            NimbusButton {
                ui: card.ui; primary: true; accent: card.ui.cyan; implicitHeight: 32; text: "Test again"; enabled: !card.running
                onClicked: card.run()
            }
            NimbusButton {
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 32; text: "Save debug report"
                visible: !card.running && ((card.sum.fail || 0) + (card.sum.warn || 0) > 0)
                onClicked: card.ui.toClient({ cmd: "debug" })
            }
            Item { Layout.fillWidth: true }
            NimbusButton { ui: card.ui; implicitHeight: 32; text: "Close"; onClicked: card.ui.diagnose = null }
        }
    }
}
