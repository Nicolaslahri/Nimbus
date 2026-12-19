import QtQuick
import QtQuick.Layouts
import "."

// The pairing code: monospace 28, groups of 4-4-4, and a Copy button. The code is a secret, so it is drawn only
// here (the Connect step, and the Show-button row in Settings > Setup). It is never logged and never put in a URL.
Rectangle {
    id: root
    property string code: ""              // "XXXX-XXXX-XXXX"
    property bool copied: false
    property bool masked: false           // Settings shows it behind a Show button; the wizard shows it plain
    signal copy()

    readonly property string spoken: code.split("-").join(", ")

    implicitWidth: Look.cardWidth - 2 * Look.pad
    implicitHeight: row.implicitHeight + 28
    radius: Look.rInput
    color: Look.input
    border.width: 1
    border.color: Look.tileLine
    Accessible.role: Accessible.StaticText
    Accessible.name: qsTr("Pairing code")
    Accessible.description: masked ? qsTr("Hidden") : spoken

    RowLayout {
        id: row
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 14 }
        spacing: 12
        Txt {
            Layout.fillWidth: true
            role: "code"
            wrapMode: Text.NoWrap
            elide: Text.ElideRight
            font.letterSpacing: 1.5
            text: root.code === "" ? "" : (root.masked ? "••••-••••-••••" : root.code)
            Accessible.ignored: true
        }
        Btn {
            text: root.copied ? qsTr("Copied") : qsTr("Copy")
            iconName: root.copied ? "check" : "content_copy"
            selected: root.copied
            enabled: root.code !== "" && !root.masked
            hint: root.copied ? qsTr("Pairing code copied") : qsTr("Copy pairing code")
            onClicked: root.copy()
        }
    }
}
