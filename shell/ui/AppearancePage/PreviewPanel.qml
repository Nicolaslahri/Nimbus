import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Live sample built from the real components, so every Theme change shows here at once.
// It is a picture, not a control: not focusable, hidden from assistive technology, clicks swallowed.
Rectangle {
    id: root
    property string name: "Nimbus"
    property string avatar: ""
    property string persona: ""
    implicitWidth: 336
    implicitHeight: col.implicitHeight + Theme.sp.lg * 2
    radius: Theme.r.md
    color: Theme.bg
    border.width: 1
    border.color: Theme.hc ? Theme.text : Theme.stroke
    Accessible.ignored: true

    readonly property string shownName: name !== "" ? name : "Nimbus"

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.lg }
        spacing: Theme.sp.md

        RowLayout {
            Layout.fillWidth: true
            Label { Layout.fillWidth: true; text: qsTr("Preview"); role: "caption"; faint: true; Accessible.ignored: true }
            Label { text: qsTr("Sample only"); role: "caption"; faint: true; Accessible.ignored: true }
        }

        // assistant surface
        Rectangle {
            Layout.fillWidth: true
            implicitHeight: card.implicitHeight + Theme.sp.lg * 2
            radius: Theme.r.md
            color: Theme.surface
            border.width: 1
            border.color: Theme.hc ? Theme.text : Theme.stroke
            Elevation { level: 2; radius: Theme.r.md }

            ColumnLayout {
                id: card
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.lg }
                spacing: Theme.sp.md

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.md
                    Rectangle {
                        implicitWidth: 40; implicitHeight: 40; radius: Theme.r.sm
                        color: Theme.surfaceRaised
                        border.width: 1; border.color: Theme.stroke
                        Image {
                            id: img
                            anchors.fill: parent; anchors.margins: 1
                            source: root.avatar; fillMode: Image.PreserveAspectCrop
                            visible: status === Image.Ready
                            asynchronous: true
                        }
                        Label {
                            anchors.centerIn: parent; visible: !img.visible
                            text: root.shownName.charAt(0).toUpperCase(); role: "subtitle"; Accessible.ignored: true
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 0
                        Label { Layout.fillWidth: true; text: root.shownName; role: "bodyStrong"; elide: Text.ElideRight; maximumLineCount: 1; Accessible.ignored: true }
                        Label { Layout.fillWidth: true; text: qsTr("Listening"); role: "caption"; dim: true; Accessible.ignored: true }
                    }
                    Orb { status: "listening"; level: 0.4; size: 36; Accessible.ignored: true }
                }

                Label {
                    Layout.fillWidth: true; Layout.preferredWidth: 1
                    text: qsTr("I renamed 14 clips and moved them to the Edit folder.")
                    Accessible.ignored: true
                }
                Label {
                    Layout.fillWidth: true
                    text: "नमस्ते, मैं आपकी मदद के लिए तैयार हूँ।"
                    dim: true
                    Accessible.ignored: true
                }

                Progress { Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; step: 3; steps: 4; value: 0.75; label: qsTr("Step 3 of 4"); Accessible.ignored: true }

                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Badge { text: qsTr("Done"); icon: "check"; tone: "success"; Accessible.ignored: true }
                    Badge { text: qsTr("Running"); icon: "bolt"; tone: "warning"; Accessible.ignored: true }
                    Badge { text: qsTr("Failed"); icon: "error"; tone: "danger"; Accessible.ignored: true }
                    Badge { text: qsTr("Live"); tone: "accent"; Accessible.ignored: true }
                }

                Flow {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Chip { text: qsTr("Spotify"); checked: true; focusPolicy: Qt.NoFocus; Accessible.ignored: true }
                    Chip { text: qsTr("Premiere"); focusPolicy: Qt.NoFocus; Accessible.ignored: true }
                }

                RowLayout {
                    Layout.fillWidth: true
                    spacing: Theme.sp.sm
                    Button { text: qsTr("Approve"); variant: "primary"; focusPolicy: Qt.NoFocus; Accessible.ignored: true }
                    Button { text: qsTr("Cancel"); focusPolicy: Qt.NoFocus; Accessible.ignored: true }
                    Item { Layout.fillWidth: true }
                    Toggle { checked: true; focusPolicy: Qt.NoFocus; Accessible.ignored: true }
                }

                Slider { Layout.fillWidth: true; Layout.minimumWidth: 0; Layout.preferredWidth: 1; from: 0; to: 1; value: 0.6; focusPolicy: Qt.NoFocus; Accessible.ignored: true }
            }
        }

        // a quiet line on persona so the name/persona edits feel connected
        Label {
            visible: root.persona !== ""
            Layout.fillWidth: true
            text: root.persona
            role: "caption"; dim: true; maximumLineCount: 2; elide: Text.ElideRight
            Accessible.ignored: true
        }
    }

    // swallow input: the sample must never act
    MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons; z: 10; hoverEnabled: false; preventStealing: true
        onPressed: function (m) { m.accepted = true } }
}
