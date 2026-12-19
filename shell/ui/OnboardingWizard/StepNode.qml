import QtQuick

// One dot of the progress row. 8 px. current = cyan fill, done = cyan outline with a check, todo and skipped = hairline.
Item {
    id: root
    property string status: "todo"        // ok | todo | warn | fail | skip | checking | na
    property bool current: false
    readonly property bool done: status === "ok"
    implicitWidth: 14
    implicitHeight: 14
    Accessible.ignored: true

    Rectangle {      // todo, skipped, current
        visible: !root.done
        anchors.centerIn: parent
        width: 8; height: 8; radius: 4
        color: root.current ? Look.cyan : "transparent"
        border.width: root.current ? 0 : 1
        border.color: root.status === "skip" ? Look.dim : Look.hairline
        Behavior on color { ColorAnimation { duration: Look.arrive } }
    }
    Rectangle {      // done
        visible: root.done
        anchors.centerIn: parent
        width: 14; height: 14; radius: 7
        color: root.current ? Qt.alpha(Look.cyan, 0.16) : "transparent"
        border.width: 1
        border.color: Look.cyan
        Glyph { anchors.centerIn: parent; name: "check"; size: 10; color: Look.cyan }
    }
}
