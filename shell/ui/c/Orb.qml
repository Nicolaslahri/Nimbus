import QtQuick
import ".."

// The identity mark: a flat ring + state glyph. Swells with `level`. No gradient, no glow.
// state: idle listening hearing transcribing thinking acting awaiting speaking error offline
Item {
    id: root
    property string status: "idle"
    property real level: 0
    property int size: 36
    readonly property var glyphs: ({ idle: "mic", listening: "mic", hearing: "graphic_eq", transcribing: "hourglass_empty",
        thinking: "psychology", acting: "bolt", awaiting: "front_hand", speaking: "volume_up", error: "error", offline: "cloud_off" })
    readonly property var names: ({ idle: qsTr("ready"), listening: qsTr("listening"), hearing: qsTr("hearing you"), transcribing: qsTr("transcribing"),
        thinking: qsTr("thinking"), acting: qsTr("working"), awaiting: qsTr("waiting for you"), speaking: qsTr("speaking"),
        error: qsTr("error"), offline: qsTr("offline") })
    readonly property color ring: status === "idle" ? Theme.strokeStrong : status === "error" ? Theme.danger
        : status === "awaiting" ? Theme.warning : status === "offline" ? Theme.textFaint : Theme.accent
    implicitWidth: size
    implicitHeight: size
    Accessible.role: Accessible.Button
    Accessible.name: qsTr("Nimbus, %1").arg(names[status] || status)
    Rectangle {
        anchors.centerIn: parent
        width: root.size; height: root.size; radius: width / 2
        scale: 1 + (Motion.reduced ? 0 : 0.12 * Math.max(0, Math.min(1, root.level)))
        Behavior on scale { NumberAnimation { duration: 60 } }
        color: Theme.surfaceRaised
        border.width: root.status === "idle" ? 2 : 3
        border.color: root.ring
        Behavior on border.color { ColorAnimation { duration: Motion.base } }
        Icon { anchors.centerIn: parent; name: root.glyphs[root.status] || "mic"; size: root.size >= 40 ? 24 : 20
            color: root.status === "idle" ? Theme.textDim : root.ring === Theme.accent ? Theme.accentText : root.ring
            filled: root.status === "listening" || root.status === "hearing" }
    }
}
