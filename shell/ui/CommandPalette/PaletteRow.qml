import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One selectable palette row. Not focusable: focus stays in the search field (combobox pattern),
// the palette sets `selected` and announces the row. kind "answer" is the inline calc/convert row.
Item {
    id: root
    property var entry: ({})
    property bool selected: false
    property int pos: 0               // 0-based among selectable rows
    property int count: 0
    property int quick: 0             // 1..9 = Ctrl+N quick-pick, 0 = none
    property bool showQuick: false    // true while Ctrl is held
    readonly property bool isAnswer: entry.t === "answer"
    signal activated()
    signal hovered()
    signal actionsRequested()

    implicitHeight: isAnswer ? Theme.rowH + 20 : Theme.rowH
    implicitWidth: 320
    Accessible.role: Accessible.ListItem
    Accessible.name: isAnswer ? qsTr("%1 equals %2").arg(entry.expr || "").arg(entry.result || "") : (entry.title || "")
    Accessible.description: ((entry.subtitle || "") !== "" ? entry.subtitle + ". " : "") + qsTr("%1 of %2").arg(pos + 1).arg(count)
    Accessible.selected: selected
    Accessible.onPressAction: activated()

    Rectangle {
        anchors.fill: parent
        anchors.leftMargin: 8; anchors.rightMargin: 8
        radius: Theme.r.sm
        color: root.selected ? Theme.surfaceRaised : Qt.alpha(Theme.text, mouse.pressed ? 0.08 : 0)
        border.width: Theme.hc && root.selected ? 1 : 0
        border.color: Theme.text
        Behavior on color { ColorAnimation { duration: Motion.fast } }
        Rectangle {
            visible: root.selected
            width: 3; height: 16; radius: 1.5
            x: LayoutMirroring.enabled ? parent.width - 3 : 0
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.accent
        }
    }

    // normal row
    RowLayout {
        visible: !root.isAnswer
        anchors.fill: parent
        anchors.leftMargin: 20; anchors.rightMargin: 16
        spacing: 12
        Icon {
            name: root.entry.icon || "bolt"; size: 20
            Layout.preferredWidth: 20; Layout.minimumWidth: 20
            color: root.selected ? Theme.accentText : Theme.textDim
        }
        Text {
            id: ttl
            text: root.entry.html || ""
            textFormat: Text.StyledText
            font: Type.font("body")
            color: Theme.text
            elide: Text.ElideRight
            maximumLineCount: 1
            wrapMode: Text.NoWrap
            lineHeightMode: Text.ProportionalHeight
            lineHeight: /[ऀ-ॿ]/.test(root.entry.title || "") ? 1.4 : Type.ratio("body")
            renderType: Text.NativeRendering
            Layout.fillWidth: (root.entry.subtitle || "") === ""
            Layout.fillHeight: true
            verticalAlignment: Text.AlignVCenter
            Layout.maximumWidth: (root.entry.subtitle || "") === "" ? 100000 : root.width * 0.62
            Accessible.ignored: true
        }
        Label {
            visible: (root.entry.subtitle || "") !== ""
            text: root.entry.subtitle || ""
            role: "caption"; dim: true
            wrapMode: Text.NoWrap; elide: Text.ElideRight
            Layout.fillWidth: true; Layout.fillHeight: true
            verticalAlignment: Text.AlignVCenter; lineHeight: 1.0
            Accessible.ignored: true
        }
        KeyCap {
            visible: !root.showQuick && root.entry.keys !== undefined && root.entry.keys.length > 0
            keys: root.entry.keys || []; dim: true
        }
        KeyCap {
            visible: root.showQuick && root.quick > 0
            keys: ["Ctrl", String(root.quick)]
        }
    }

    // inline answer row: expression small, result large, Copy hint
    RowLayout {
        visible: root.isAnswer
        anchors.fill: parent
        anchors.leftMargin: 20; anchors.rightMargin: 16
        spacing: 12
        Icon { name: root.entry.icon || "calculate"; size: 20; Layout.preferredWidth: 20; Layout.minimumWidth: 20; Layout.alignment: Qt.AlignVCenter; color: root.selected ? Theme.accentText : Theme.textDim }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0
            Label { Layout.fillWidth: true; text: root.entry.expr || ""; role: "caption"; dim: true
                wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
            Label { Layout.fillWidth: true; text: root.entry.result || ""; role: "subtitle"
                wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
        }
        Badge { text: qsTr("Answer"); tone: "accent"; visible: !root.showQuick }
        KeyCap { visible: root.showQuick && root.quick > 0; keys: ["Ctrl", String(root.quick)] }
    }

    MouseArea {
        id: mouse
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        cursorShape: Qt.PointingHandCursor
        property real lastX: -1
        property real lastY: -1
        onPositionChanged: function (m) {
            // only real pointer moves select; a scroll under a still pointer must not
            if (Math.abs(m.x - lastX) + Math.abs(m.y - lastY) > 1) root.hovered()
            lastX = m.x; lastY = m.y
        }
        onClicked: function (m) { if (m.button === Qt.RightButton) root.actionsRequested(); else root.activated() }
    }
}
