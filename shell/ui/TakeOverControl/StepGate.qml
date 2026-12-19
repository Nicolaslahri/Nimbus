import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Step-mode gate: shows the next action and waits. Continue / Skip / Stop.
// Dialog semantics: focus is trapped here while shown. Return = Continue only when `defaultContinue`.
FocusScope {
    id: root
    property string stepId: ""
    property string label: ""
    property var points: []
    property bool defaultContinue: true        // focus Continue first (true in step mode)
    property int index: 0                      // optional "n" for header; 0 = unknown
    signal continueClicked()
    signal skipClicked()
    signal stopClicked()

    readonly property int pointCount: points ? points.length : 0
    implicitHeight: col.implicitHeight + Theme.cardPad * 2
    implicitWidth: Theme.stackW
    Accessible.role: Accessible.Dialog
    Accessible.name: qsTr("Next action")
    Accessible.description: label !== "" ? label : qsTr("Nimbus is ready for the next action")

    function takeFocus() {
        if (defaultContinue) contBtn.forceActiveFocus(Qt.TabFocusReason)
        else root.forceActiveFocus(Qt.TabFocusReason)
    }
    onVisibleChanged: if (visible) Qt.callLater(takeFocus)
    Keys.onEscapePressed: root.stopClicked()
    Keys.onPressed: function (e) {
        if (e.modifiers === Qt.NoModifier && e.key === Qt.Key_S) { root.skipClicked(); e.accepted = true }
        else if (e.key === Qt.Key_Tab || e.key === Qt.Key_Backtab) {  // trap: cycle inside the gate
            var order = [contBtn, skipBtn, stopBtn]
            var i = order.indexOf(Window.window ? Window.window.activeFocusItem : null)
            var n = e.key === Qt.Key_Tab ? (i + 1) % 3 : (i <= 0 ? 2 : i - 1)
            order[n].forceActiveFocus(e.key === Qt.Key_Tab ? Qt.TabFocusReason : Qt.BacktabFocusReason)
            e.accepted = true
        }
    }

    Elevation { level: 2; radius: Theme.r.md; visible: Theme.shadows }
    Rectangle {
        anchors.fill: parent
        radius: Theme.r.md
        color: Theme.surface
        border.width: Theme.hc ? 2 : 1
        border.color: Theme.hc ? Theme.text : Theme.tint(Theme.accent, 0.5)
        Rectangle {   // start-edge bar, inset like PauseBanner's; status also carried by icon + text
            anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom
            anchors.topMargin: 10; anchors.bottomMargin: 10
            width: 3; radius: 1.5; color: Theme.accent
        }
    }
    ColumnLayout {
        id: col
        anchors.fill: parent
        anchors.margins: Theme.cardPad
        anchors.leftMargin: Theme.cardPad + 4
        spacing: 12

        RowLayout {
            spacing: 8
            Icon { name: "pan_tool"; size: 20; color: Theme.accentText; Layout.alignment: Qt.AlignVCenter }
            Label { text: qsTr("Next action"); role: "caption"; dim: true; Layout.fillWidth: true; Accessible.ignored: true }
            Badge { visible: root.pointCount > 0; text: root.pointCount === 1 ? qsTr("1 target on screen") : qsTr("%1 targets on screen").arg(root.pointCount); tone: "accent" }
        }
        Label {
            Layout.fillWidth: true
            text: root.label !== "" ? root.label : qsTr("Nimbus is ready for the next action")
            role: "bodyLg"
            maximumLineCount: 4
            elide: Text.ElideRight
            Accessible.ignored: true
        }
        Label {
            visible: root.pointCount === 0
            Layout.fillWidth: true
            text: qsTr("This action has no screen target.")
            role: "caption"; faint: true; Accessible.ignored: true
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.topMargin: 4
            spacing: 8
            Label { Layout.fillWidth: true; role: "caption"; faint: true; Accessible.ignored: true
                text: qsTr("Nothing happens until you choose.") }
            Button { id: stopBtn; variant: "subtle"; text: qsTr("Stop"); large: true; onClicked: root.stopClicked() }
            Button { id: skipBtn; variant: "secondary"; text: qsTr("Skip"); large: true; onClicked: root.skipClicked()
                Accessible.description: qsTr("Shortcut S") }
            Button {
                id: contBtn
                variant: "primary"; large: true
                text: qsTr("Continue"); iconName: "skip_next"
                onClicked: root.continueClicked()
                Accessible.description: qsTr("Shortcut Enter")
                Keys.onReturnPressed: root.continueClicked()
                Keys.onEnterPressed: root.continueClicked()
            }
            KeyCap { keys: ["Enter"]; dim: true; Layout.alignment: Qt.AlignVCenter; visible: root.defaultContinue }
        }
    }
}
