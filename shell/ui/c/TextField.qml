import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."

// Labelled field with help/error line. `secret` = write-only: stored keys are never echoed,
// the field shows "Saved" and a Replace action; typed text can be revealed until committed.
ColumnLayout {
    id: root
    property string label: ""
    property string placeholder: ""
    property string help: ""
    property string error: ""
    property alias text: field.text
    property alias readOnly: field.readOnly
    property alias inputField: field
    property bool clearable: true
    property bool secret: false
    property bool stored: false           // a secret is already saved on the daemon
    property bool multiline: false
    property int lines: 4
    signal accepted()
    signal replaceRequested()
    signal removeRequested()
    property bool reveal: false
    property bool editing: !(secret && stored)
    spacing: 4
    implicitWidth: 280
    onActiveFocusChanged: if (activeFocus && editing) field.forceActiveFocus()
    Accessible.role: Accessible.EditableText
    Accessible.name: label !== "" ? label : placeholder
    Accessible.description: error !== "" ? error : (secret && stored && !editing ? qsTr("Saved") : help)

    Label { visible: root.label !== ""; text: root.label; role: "bodyStrong"; Layout.fillWidth: true }

    Rectangle {
        id: box
        Layout.fillWidth: true
        implicitHeight: root.multiline ? Math.max(Theme.hit, root.lines * Type.line("body") + 16) : Math.max(36, Theme.hit)
        radius: Theme.r.sm
        color: Theme.surfaceInput
        border.width: field.activeFocus || root.error !== "" ? 2 : 1
        border.color: root.error !== "" ? Theme.danger : field.activeFocus ? Theme.accent : Theme.strokeStrong
        opacity: root.enabled ? 1 : 0.38
        Behavior on border.color { ColorAnimation { duration: Motion.fast } }

        // stored secret: no echo
        RowLayout {
            visible: !root.editing
            anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 4
            // narrow boxes (large text scale): drop the badge so Replace and Remove never clip
            Badge { visible: box.width >= Math.round(260 * Math.max(1, Type.scale)); text: qsTr("Saved"); icon: "check"; tone: "success" }
            Item { Layout.fillWidth: true; Layout.minimumWidth: 0 }
            Button { text: qsTr("Replace"); variant: "subtle"; onClicked: { root.editing = true; root.replaceRequested(); field.forceActiveFocus() } }
            IconButton { iconName: "delete"; tip: qsTr("Remove saved key"); tone: "danger"; onClicked: root.removeRequested() }
        }
        RowLayout {
            visible: root.editing
            anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 4
            T.TextField {
                id: field
                Layout.fillWidth: true
                Layout.fillHeight: true
                visible: !root.multiline
                color: Theme.text
                placeholderText: root.placeholder
                placeholderTextColor: Theme.textFaint
                font: Type.font("body")
                selectionColor: Theme.accent
                selectedTextColor: Theme.textOnAccent
                verticalAlignment: Text.AlignVCenter
                echoMode: root.secret && !root.reveal ? TextInput.Password : TextInput.Normal
                background: null
                leftPadding: 0; rightPadding: 0
                inputMethodHints: root.secret ? Qt.ImhSensitiveData | Qt.ImhNoPredictiveText : Qt.ImhNone
                onAccepted: root.accepted()
                Accessible.name: root.label !== "" ? root.label : root.placeholder
            }
            T.TextArea {
                id: area
                Layout.fillWidth: true; Layout.fillHeight: true
                visible: root.multiline
                text: field.text
                onTextChanged: if (text !== field.text) field.text = text
                color: Theme.text
                placeholderText: root.placeholder
                placeholderTextColor: Theme.textFaint
                font: Type.font("body")
                wrapMode: TextEdit.Wrap
                selectionColor: Theme.accent
                selectedTextColor: Theme.textOnAccent
                background: null
                leftPadding: 0; topPadding: 8
                Accessible.name: root.label
            }
            IconButton {
                visible: root.clearable && field.text.length > 0 && !root.readOnly && !root.secret && !root.multiline
                iconName: "close"; tip: qsTr("Clear")
                onClicked: { field.text = ""; field.forceActiveFocus() }
            }
            IconButton {
                visible: root.secret && field.text.length > 0
                iconName: root.reveal ? "visibility_off" : "visibility"
                tip: root.reveal ? qsTr("Hide typed text") : qsTr("Show typed text")
                onClicked: root.reveal = !root.reveal
            }
        }
    }
    RowLayout {
        visible: root.error !== "" || root.help !== ""
        spacing: 4
        Icon { visible: root.error !== ""; name: "error"; size: 16; color: Theme.danger }
        Label { Layout.fillWidth: true; text: root.error !== "" ? root.error : root.help; role: "caption"
            color: root.error !== "" ? Theme.danger : Theme.textDim }
    }
}
