pragma ComponentBehavior: Bound
// qmllint disable missing-property
import QtQuick
import QtQuick.Layouts

// Native secure field for a CVV, a master password or a re-authentication. Rules:
//  - dots only, no "show" toggle (shoulder surfing), no suggestions, no input-method learning
//  - no clipboard: paste, copy, cut and middle-click paste are swallowed
//  - the typed text goes to `sink.submit(kind, task, text)` and nowhere else: not to ui.send, not to toClient, not
//    to the model, not to a log. `sink` is the wallet service channel, a different object from the daemon client.
//  - the field is emptied the moment it is submitted, cancelled, hidden or the window loses focus
// (QML strings are immutable, so the copy handed to the sink cannot be zeroed from here; it is dropped at once.)
Item {
    id: root
    required property var ui
    property string kind: "cvv"             // cvv | master | master_new | master_confirm | reauth
    property string task: ""                // what the secret is for (task id or handle), passed to the sink
    property string label: kind === "cvv" ? "CVV" : "Master password"
    property string actionText: "Continue"
    property var sink: null                 // { submit(kind, task, text) -> bool }
    property int minLength: kind === "cvv" ? 3 : (kind === "master_new" ? 12 : 1)
    property int maxLength: kind === "cvv" ? 4 : 128
    property bool digitsOnly: kind === "cvv"
    property string problem: ""
    readonly property int length: field.length
    readonly property bool ready: field.length >= minLength
    readonly property alias input: field
    signal submitted(string kind, bool accepted)
    signal cancelled()

    implicitHeight: outer.implicitHeight
    implicitWidth: outer.implicitWidth
    Accessible.role: Accessible.EditableText
    Accessible.name: label

    function clear() { field.clear(); }
    function focusField() { field.forceActiveFocus(); }
    function submit() {
        if (!ready || sink === null || typeof sink.submit !== "function") { problem = "Not ready"; return false; }
        let ok = false;
        try { ok = sink.submit(kind, task, field.text) === true; } catch (e) { ok = false; }
        field.clear();
        problem = ok ? "" : "Not accepted";
        submitted(kind, ok);
        return ok;
    }
    onVisibleChanged: if (!visible) field.clear()
    Connections {
        target: Qt.application
        function onStateChanged() { if (Qt.application.state !== Qt.ApplicationActive) field.clear(); }
    }

    ColumnLayout {
        id: outer
        anchors.fill: parent
        spacing: 4
        RowLayout {
            id: row
            Layout.fillWidth: true
            spacing: 10
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 42; radius: 12
                color: Qt.rgba(1, 1, 1, 0.06)
                border.width: 1
                border.color: root.problem !== "" ? root.ui.danger : field.activeFocus ? root.ui.cyan : root.ui.hairline
                Text {
                    visible: field.length === 0
                    anchors.verticalCenter: parent.verticalCenter; x: 14
                    text: root.label; font.family: root.ui.sans; font.pixelSize: 14; color: root.ui.dim
                }
                TextInput {
                    id: field
                    objectName: "secureField"
                    anchors.fill: parent; anchors.leftMargin: 14; anchors.rightMargin: 14
                    verticalAlignment: TextInput.AlignVCenter
                    echoMode: TextInput.Password
                    passwordCharacter: "•"
                    passwordMaskDelay: 0
                    maximumLength: root.maxLength
                    validator: root.digitsOnly ? digitsOnlyValidator : null
                    inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase | Qt.ImhHiddenText
                    selectByMouse: false
                    persistentSelection: false
                    font.family: root.ui.sans; font.pixelSize: 18; font.letterSpacing: 2
                    color: root.ui.ink
                    selectionColor: "transparent"
                    activeFocusOnTab: true
                    Accessible.passwordEdit: true
                    Accessible.name: root.label
                    onTextChanged: if (root.problem !== "") root.problem = ""
                    Keys.onPressed: event => {
                        if (event.matches(StandardKey.Paste) || event.matches(StandardKey.Copy) || event.matches(StandardKey.Cut)
                            || (event.key === Qt.Key_Insert && (event.modifiers & (Qt.ShiftModifier | Qt.ControlModifier)))
                            || (event.key === Qt.Key_Delete && (event.modifiers & Qt.ShiftModifier))) {
                            event.accepted = true
                        }
                    }
                    Keys.onReturnPressed: root.submit()
                    Keys.onEnterPressed: root.submit()
                    Keys.onEscapePressed: { field.clear(); root.cancelled() }
                    // Middle-click paste (X11 selection) and the right-click menu are consumed.
                    MouseArea {
                        anchors.fill: parent
                        acceptedButtons: Qt.MiddleButton | Qt.RightButton
                        onPressed: mouse => mouse.accepted = true
                    }
                }
                RegularExpressionValidator { id: digitsOnlyValidator; regularExpression: /^[0-9]*$/ }
            }
            NimbusButton {
                ui: root.ui; primary: true; accent: root.ui.cyan; implicitHeight: 42
                text: root.actionText
                enabled: root.ready
                opacity: enabled ? 1 : 0.45
                onClicked: root.submit()
            }
        }
        Text {
            objectName: "secureProblem"
            visible: root.problem !== ""
            Layout.fillWidth: true; textFormat: Text.PlainText
            font.family: root.ui.sans; font.pixelSize: 12; color: root.ui.danger
            text: root.problem
        }
    }
}
