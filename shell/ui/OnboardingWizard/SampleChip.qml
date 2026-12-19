import QtQuick

// A clickable sample command. It only reports a click: the Try step sends the command through the normal `run` path.
// A 36 px pill (tile fill, hairline); cyan once it worked, violet while it runs. Gate, do not grey out: while another
// command runs the look stays and clicks are ignored. Look tokens and Glyph only.
FocusScope {
    id: root

    property string text: ""
    property string iconName: ""
    property string phase: "idle"        // idle | running | done
    property bool blocked: false
    signal clicked()

    implicitHeight: Look.buttonH
    implicitWidth: row.implicitWidth + 28
    activeFocusOnTab: true
    Accessible.role: Accessible.Button
    Accessible.name: text
    Accessible.description: phase === "running" ? qsTr("Running") : phase === "done" ? qsTr("Worked") : ""
    Accessible.focusable: true
    Accessible.onPressAction: root.activate()

    function activate() { if (!blocked) clicked() }
    Keys.onReturnPressed: function (e) { activate(); e.accepted = true }
    Keys.onEnterPressed: function (e) { activate(); e.accepted = true }
    Keys.onSpacePressed: function (e) { activate(); e.accepted = true }

    readonly property color tone: phase === "running" ? Look.violet : phase === "done" ? Look.cyan : Look.dim

    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: root.phase === "done" ? Qt.alpha(Look.cyan, area.containsMouse ? 0.22 : 0.13)
             : root.phase === "running" ? Qt.alpha(Look.violet, 0.13)
             : area.containsMouse ? Look.hover : Look.tile
        border.width: 1
        border.color: root.visualFocus ? Look.ink
                    : root.phase === "done" ? Qt.alpha(Look.cyan, 0.5)
                    : root.phase === "running" ? Qt.alpha(Look.violet, 0.5) : Look.tileLine
        scale: area.pressed && !root.blocked ? Look.pressScale : 1
        Behavior on scale { NumberAnimation { duration: Look.press } }
        Behavior on color { ColorAnimation { duration: Look.hoverMs } }
        Behavior on border.color { ColorAnimation { duration: Look.arrive } }
    }
    Row {
        id: row
        anchors.centerIn: parent
        spacing: 8
        Glyph {
            visible: root.iconName !== "" || root.phase === "done"
            anchors.verticalCenter: parent.verticalCenter
            name: root.phase === "done" ? "check" : root.iconName
            size: 18
            color: root.tone
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            text: root.text
            font.family: Look.sans
            font.pixelSize: Look.sizeButton
            font.weight: Font.Medium
            color: root.phase === "running" ? Look.violet : Look.ink
            renderType: Text.NativeRendering
            Accessible.ignored: true
        }
    }
    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: root.blocked ? Qt.ArrowCursor : Qt.PointingHandCursor
        onClicked: { root.forceActiveFocus(); root.activate() }
    }
}
