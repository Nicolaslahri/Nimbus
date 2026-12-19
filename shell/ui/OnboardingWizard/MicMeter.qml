import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Live mic level for the setup step: device name, waveform, plain-language band. level 0..1.
Rectangle {
    id: root
    property real level: 0
    property string device: ""
    property bool live: true               // false = daemon sends no levels
    readonly property string band: level < 0.03 ? "silent" : level < 0.15 ? "quiet" : level <= 0.85 ? "good" : "loud"
    readonly property string bandText: !live ? qsTr("No level yet") : band === "silent" ? qsTr("Say something to check the mic")
        : band === "quiet" ? qsTr("A bit quiet") : band === "good" ? qsTr("Sounds good") : qsTr("Too loud")
    readonly property string tone: !live || band === "silent" ? "neutral" : band === "good" ? "success" : "warning"
    implicitHeight: col.implicitHeight + Theme.sp.lg * 2
    implicitWidth: 400
    radius: Theme.r.sm
    color: Theme.surfaceInput
    border.width: 1
    border.color: Theme.hc ? Theme.text : Theme.stroke
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Microphone level")
    Accessible.description: bandText
    ColumnLayout {
        id: col
        anchors { fill: parent; margins: Theme.sp.lg }
        spacing: Theme.sp.sm
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Icon { name: "mic"; size: 20; color: Theme.textDim }
            Label { Layout.fillWidth: true; text: root.device !== "" ? root.device : qsTr("No microphone found"); role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight }
        }
        Waveform {
            Layout.fillWidth: true
            Layout.preferredHeight: 40
            bars: Math.max(12, Math.floor(width / 7))
            mode: root.live && root.band !== "silent" ? "hearing" : "idle"
            level: root.level
            color: root.band === "good" ? Theme.success : root.band === "silent" ? Theme.textFaint : Theme.warning
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Badge { text: root.band === "good" ? qsTr("Good") : root.band === "loud" ? qsTr("Loud") : root.band === "quiet" ? qsTr("Quiet") : qsTr("Silent"); tone: root.tone }
            Label { Layout.fillWidth: true; text: root.bandText; role: "caption" }
        }
    }
}
