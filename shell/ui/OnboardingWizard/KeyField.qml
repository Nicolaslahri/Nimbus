import QtQuick
import QtQuick.Controls.Basic as T

// Secret input for an API key. The key is masked; "reveal" only shows what was typed or pasted in this field.
// A key that is already saved is never put back here: the field is replaced by an "ending abcd" row (stored: true).
// Paste (or Enter) asks the host to check it with a real round trip; the host owns the timeout.
FocusScope {
    id: root

    property string placeholder: qsTr("Paste your API key")
    property bool stored: false           // a key is already saved for this provider
    property string last4: ""             // only ever the last four characters of a saved key
    property bool fromEnv: false           // the key comes from an environment variable and cannot be removed here
    property bool checking: false
    property bool failed: false           // the host shows the error text below the field
    property string okText: ""
    readonly property alias text: input.text
    property bool reveal: false

    signal pasted(string key)             // a whole key arrived at once
    signal submitted(string key)          // Enter on a typed key
    signal replace()
    signal remove()
    signal edited()

    function clear() { input.text = ""; input.before = 0; reveal = false }
    function focusInput() { input.forceActiveFocus() }

    implicitWidth: 400
    implicitHeight: col.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("API key")

    Column {
        id: col
        width: parent.width
        spacing: 6

        // Saved: never the key itself.
        Rectangle {
            visible: root.stored
            width: parent.width
            height: 44
            radius: Look.rInput
            color: Look.input
            border.width: 1
            border.color: root.failed ? Qt.alpha(Look.danger, 0.5) : Look.hairline
            Row {
                anchors { left: parent.left; leftMargin: 12; verticalCenter: parent.verticalCenter }
                spacing: 8
                Glyph { name: root.failed ? "error" : "check_circle"; size: 18; color: root.failed ? Look.danger : Look.cyan
                        anchors.verticalCenter: parent.verticalCenter }
                Txt {
                    anchors.verticalCenter: parent.verticalCenter
                    wrapMode: Text.NoWrap
                    text: root.fromEnv ? qsTr("Key set in an environment variable")
                        : root.last4 !== "" ? qsTr("Key saved ending %1").arg(root.last4) : qsTr("Key saved")
                }
            }
            Row {
                anchors { right: parent.right; rightMargin: 6; verticalCenter: parent.verticalCenter }
                spacing: 2
                Btn { text: qsTr("Replace"); onClicked: root.replace() }
                Btn { text: qsTr("Remove"); visible: !root.fromEnv; danger: true; selected: true; onClicked: root.remove() }
            }
        }

        // Entry.
        Rectangle {
            visible: !root.stored
            width: parent.width
            height: 44
            radius: Look.rInput
            color: Look.input
            border.width: 1
            border.color: root.failed ? Qt.alpha(Look.danger, 0.5) : input.activeFocus ? Look.cyan : Look.hairline
            Behavior on border.color { ColorAnimation { duration: Look.arrive } }

            T.TextField {
                id: input
                anchors { left: parent.left; right: tools.left; verticalCenter: parent.verticalCenter }
                background: null
                leftPadding: 12
                rightPadding: 6
                color: Look.ink
                placeholderText: root.placeholder
                placeholderTextColor: Look.dim
                selectionColor: Look.violet
                selectedTextColor: Look.onAccent
                font.pixelSize: Look.sizeDetail
                font.family: Look.sans
                echoMode: root.reveal ? TextInput.Normal : TextInput.Password
                passwordCharacter: "•"
                inputMethodHints: Qt.ImhNoPredictiveText | Qt.ImhSensitiveData | Qt.ImhNoAutoUppercase | Qt.ImhPreferLatin
                enabled: !root.checking
                persistentSelection: false
                property int before: 0
                Accessible.role: Accessible.EditableText
                Accessible.name: qsTr("API key")
                Accessible.description: qsTr("Hidden while you type. Paste the key to check it.")
                onTextEdited: {
                    root.edited()
                    // A whole key arriving at once is a paste: check it right away.
                    if (text.length - before >= 8 && text.trim().length >= 8)
                        root.pasted(text.trim())
                    before = text.length
                }
                onAccepted: if (text.trim().length >= 8) root.submitted(text.trim())
            }
            Row {
                id: tools
                anchors { right: parent.right; rightMargin: 6; verticalCenter: parent.verticalCenter }
                spacing: 4
                Glyph {
                    visible: root.checking
                    name: "progress_activity"; size: 18; color: Look.violet
                    anchors.verticalCenter: parent.verticalCenter
                    RotationAnimator on rotation { from: 0; to: 360; duration: 900; loops: Animation.Infinite
                        running: root.checking && !Look.reducedMotion }
                }
                Btn {
                    visible: !root.checking
                    iconName: root.reveal ? "visibility_off" : "visibility"
                    hint: root.reveal ? qsTr("Hide key") : qsTr("Show key")
                    implicitWidth: 32; implicitHeight: 32
                    Accessible.role: Accessible.CheckBox
                    Accessible.checkable: true
                    Accessible.checked: root.reveal
                    onClicked: root.reveal = !root.reveal
                }
            }
        }

        Row {
            visible: root.checking || root.okText !== ""
            spacing: 6
            width: parent.width
            Txt {
                width: parent.width
                role: "detail"
                text: root.checking ? qsTr("Checking…") : root.okText
                color: root.checking ? Look.violet : Look.cyan
            }
        }
    }
}
