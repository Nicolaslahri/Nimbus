import QtQuick

// The small pill at the top of pen mode: what the mode is, a ring that fills during the 1.2 s pause, Undo / Done.
// Glass pill, hairline border, cyan accent (design language). It only draws and reports clicks; InkLayer decides.
Rectangle {
    id: bar
    property int strokeCount: 0
    property real pauseProgress: 0        // 0..1 while the pause timer runs
    property string family: "Inter"
    signal undo()
    signal done()
    signal cancel()

    implicitWidth: row.implicitWidth + 28
    implicitHeight: 40
    radius: height / 2
    color: DrawTokens.glass
    border.width: 1; border.color: DrawTokens.hairline

    Row {
        id: row
        anchors.centerIn: parent
        spacing: 10
        // pause ring: cyan arc that closes when the pen has rested long enough to count as finished
        Item {
            width: 18; height: 18; anchors.verticalCenter: parent.verticalCenter
            Rectangle { anchors.fill: parent; radius: 9; color: "transparent"; border.width: 2; border.color: DrawTokens.hairline }
            Canvas {
                anchors.fill: parent
                property real p: bar.pauseProgress
                onPChanged: requestPaint()
                onPaint: {
                    const c = getContext("2d"); c.reset()
                    if (p <= 0) return
                    c.lineWidth = 2.4; c.lineCap = "round"; c.strokeStyle = DrawTokens.cyan
                    c.beginPath(); c.arc(9, 9, 8, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * p); c.stroke()
                }
            }
            Rectangle { anchors.centerIn: parent; width: 6; height: 6; radius: 3; color: DrawTokens.cyan }
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            font.family: bar.family; font.pixelSize: 14; color: DrawTokens.dim
            text: bar.strokeCount === 0 ? "Draw on the screen" : "Pause or press Enter when done"
        }
        Repeater {
            model: [
                { label: "Undo", key: "Ctrl+Z", act: "undo", show: bar.strokeCount > 0, accent: false },
                { label: "Done", key: "Enter", act: "done", show: bar.strokeCount > 0, accent: true },
                { label: "Cancel", key: "Esc", act: "cancel", show: true, accent: false }
            ]
            delegate: Rectangle {
                id: btn
                required property var modelData
                visible: modelData.show
                anchors.verticalCenter: parent.verticalCenter
                width: lbl.implicitWidth + 22; height: 28; radius: 14
                color: modelData.accent ? Qt.alpha(DrawTokens.cyan, ma.containsMouse ? 0.34 : 0.22)
                                        : Qt.alpha(DrawTokens.ink, ma.containsMouse ? 0.14 : 0.07)
                border.width: 1; border.color: modelData.accent ? Qt.alpha(DrawTokens.cyan, 0.5) : DrawTokens.hairline
                Behavior on color { ColorAnimation { duration: DrawTokens.reducedMotion ? 0 : 150 } }
                Text {
                    id: lbl; anchors.centerIn: parent
                    font.family: bar.family; font.pixelSize: 13; font.weight: Font.Medium
                    color: modelData.accent ? DrawTokens.cyan : DrawTokens.ink
                    text: modelData.label
                }
                MouseArea {
                    id: ma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onClicked: bar[modelData.act]()
                }
            }
        }
    }
}
