import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Browser extension pairing (local only). In: connected, pairCode, ttl. Out: pairRequested, forgetRequested, copyRequested.
// The code is asked for on demand (daemon command bridge_pair) and hidden again with "Hide"; Forget makes a new code
// and drops every paired browser (bridge_forget), so each one has to pair again.
Item {
    id: root
    property bool connected: false
    property string pairCode: ""
    property int ttl: 0                        // seconds the daemon says the code is offered for, 0 = unknown
    property bool forgotten: false
    property bool revealed: false
    signal pairRequested()
    signal forgetRequested()
    signal copyRequested(string text)

    onPairCodeChanged: if (pairCode !== "") revealed = true

    TabScroll {
        anchors.fill: parent
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: body.implicitHeight + 2 * Theme.cardPad
            radius: Theme.r.md; color: Theme.surface
            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
            Accessible.role: Accessible.Grouping
            Accessible.name: qsTr("Browser extension")
            ColumnLayout {
                id: body
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: Theme.cardPad
                spacing: 10
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Label { Layout.fillWidth: true; role: "title"; text: qsTr("Browser extension") }
                    Badge { text: root.connected ? qsTr("Connected") : qsTr("Not connected"); tone: root.connected ? "success" : "neutral" }
                }
                Label { Layout.fillWidth: true; dim: true; role: "caption"
                    text: qsTr("Pairs the Nimbus extension in your browser with this computer. The code stays on this computer and is never sent anywhere.") }
                Banner {
                    visible: root.forgotten && root.pairCode === ""
                    Layout.fillWidth: true; severity: "success"
                    title: qsTr("Pairing forgotten")
                    text: qsTr("Every browser has to pair again with a new code.")
                }
                RowLayout {
                    visible: root.pairCode !== "" && root.revealed
                    Layout.fillWidth: true; spacing: 8
                    Label { id: code; role: "mono"; text: root.pairCode; font.letterSpacing: 1.5
                        Accessible.name: qsTr("Pairing code %1").arg(root.pairCode.split("").join(" ")) }
                    Item { Layout.fillWidth: true }
                    Button { text: qsTr("Copy"); iconName: "content_copy"; onClicked: root.copyRequested(root.pairCode) }
                    Button { text: qsTr("Hide"); onClicked: root.revealed = false }
                }
                Label { visible: root.pairCode !== "" && root.revealed; Layout.fillWidth: true; dim: true; role: "caption"
                    text: qsTr("Type this code into the extension once.") }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Button { visible: root.pairCode === "" || !root.revealed; text: qsTr("Show pairing code"); iconName: "link"; variant: "primary"
                        onClicked: { root.forgotten = false; root.pairRequested(); root.revealed = true } }
                    Item { Layout.fillWidth: true }
                    Button { text: qsTr("Forget pairing"); iconName: "delete"; variant: "danger"; onClicked: forgetAsk.open() }
                }
            }
        }
    }

    Dialog {
        id: forgetAsk
        title: qsTr("Forget the browser pairing?")
        body: qsTr("Nimbus makes a new code and disconnects every paired browser. You can pair again any time.")
        confirmText: qsTr("Forget")
        destructive: true
        onAccepted: { root.revealed = false; root.forgotten = true; root.forgetRequested() }
    }
}
