import QtQuick

// Live subtitles for the sound the PC is playing: the translation big, the original small above it. Sits at the
// bottom centre of a screen, never takes the mouse, fades out when no new line has come for a few seconds.
// Fed by "subtitle" events from the daemon: { text, original, src, dst, error } or { clear: true }.
Item {
    id: subs
    required property string family
    property string text: ""
    property string original: ""
    property bool failed: false
    property real bottomMargin: 72
    property real maxWidth: Math.min(parent ? parent.width * 0.7 : 1000, 1100)
    readonly property bool shown: text !== ""

    function show(d) {
        if (d.clear) { text = ""; original = ""; failed = false; return }
        text = d.text || ""
        original = d.original || ""
        failed = !!d.error
        fade.restart()
    }

    anchors.fill: parent
    visible: shown || box.opacity > 0.01
    Timer { id: fade; interval: Math.max(3500, Math.min(9000, subs.text.length * 90)); onTriggered: { subs.text = ""; subs.original = "" } }

    Rectangle {
        id: box
        opacity: subs.shown ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 220 } }
        width: Math.min(subs.maxWidth, Math.max(lineA.implicitWidth, lineB.implicitWidth) + 44)
        height: col.implicitHeight + 24
        x: (subs.width - width) / 2
        y: subs.height - height - subs.bottomMargin
        radius: 18
        color: "#ec141729"
        border.color: "#2affffff"
        Column {
            id: col
            anchors.centerIn: parent
            width: box.width - 44
            spacing: 2
            Text {
                id: lineB
                width: parent.width; visible: subs.original !== ""
                text: subs.original; horizontalAlignment: Text.AlignHCenter
                font.family: subs.family; font.pixelSize: 14; color: "#b0b4ce"
                wrapMode: Text.Wrap; maximumLineCount: 2; elide: Text.ElideRight
            }
            Text {
                id: lineA
                width: parent.width
                text: subs.text; horizontalAlignment: Text.AlignHCenter
                font.family: subs.family; font.pixelSize: 26; font.weight: Font.DemiBold
                color: subs.failed ? "#ff899c" : "#f5f5ff"
                wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
            }
        }
    }
}
