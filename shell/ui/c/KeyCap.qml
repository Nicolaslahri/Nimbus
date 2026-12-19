import QtQuick
import ".."

// Renders one key combination as caps. keys: ["Ctrl","K"]. Names are platform-aware.
Row {
    id: root
    property var keys: []
    property bool dim: false
    spacing: 4
    readonly property bool win: Qt.platform.os === "windows"
    function label(k) {
        var m = { "Super": win ? "Win" : "Super", "Meta": win ? "Win" : "Super", "Return": "Enter", "Escape": "Esc" }
        return m[k] !== undefined ? m[k] : k
    }
    function spoken(k) {
        var m = { "Ctrl": "Control", "Esc": "Escape", "Super": "Super", "Win": "Windows", "Alt": "Alt",
                  "Enter": "Enter", "Shift": "Shift", "Up": "Up arrow", "Down": "Down arrow" }
        return m[label(k)] !== undefined ? m[label(k)] : k
    }
    Accessible.role: Accessible.StaticText
    Accessible.name: keys.map(function (k) { return spoken(k) }).join(qsTr(" plus "))
    Repeater {
        model: root.keys
        Rectangle {
            required property var modelData
            implicitHeight: 20
            implicitWidth: Math.max(20, cap.implicitWidth + 10)
            radius: Theme.r.xs
            color: "transparent"
            border.width: 1
            border.color: root.dim ? Theme.stroke : Theme.strokeStrong
            Text {
                id: cap
                anchors.centerIn: parent
                text: root.label(parent.modelData)
                color: root.dim ? Theme.textFaint : Theme.textDim
                font: Type.font("mono")
                renderType: Text.NativeRendering
                Accessible.ignored: true
            }
        }
    }
}
