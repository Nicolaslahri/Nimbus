import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."

// TalkbackModeRow: the three-way choice Off / Short / Full, one line of explanation under each.
// Exclusive group. Left/Right/Up/Down move and select, Home/End jump, Tab leaves. The selected tile shows a check glyph and a cyan
// outline, so it never relies on fill alone. A disabled option (no voice engine) is dimmed and skipped by the arrow keys.
//
// Look tokens used: sans, ink, dim, cyan, hairline, tileFill, tileLine, hover. No hex literals here.
FocusScope {
    id: root
    property string mode: "off"                    // off | short | full
    property bool spokenEnabled: true              // false: Short and Full cannot be picked
    property bool reducedMotion: false
    property string sans: Look.sans
    signal picked(string mode)

    readonly property var options: [
        { id: "off",   label: qsTr("Off"),   hint: qsTr("Replies appear as text only.") },
        { id: "short", label: qsTr("Short"), hint: qsTr("One spoken sentence for quick answers.") },
        { id: "full",  label: qsTr("Full"),  hint: qsTr("Reads the whole reply.") }
    ]
    readonly property bool symbols: Qt.fontFamilies().includes("Material Symbols Rounded")
    function enabledAt(i) { return i === 0 || spokenEnabled }
    function indexOfMode(m) { for (let i = 0; i < options.length; ++i) if (options[i].id === m) return i; return 0 }
    function choose(i) {
        if (i < 0 || i >= options.length || !enabledAt(i)) return
        if (options[i].id !== mode) { mode = options[i].id; picked(mode) }
    }
    function step(delta) {
        let i = indexOfMode(mode)
        for (let n = 0; n < options.length; ++n) {
            i = (i + delta + options.length) % options.length
            if (enabledAt(i)) { choose(i); return }
        }
    }

    implicitWidth: 600
    implicitHeight: row.implicitHeight
    activeFocusOnTab: true
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Spoken replies")
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Right || e.key === Qt.Key_Down) { step(1); e.accepted = true }
        else if (e.key === Qt.Key_Left || e.key === Qt.Key_Up) { step(-1); e.accepted = true }
        else if (e.key === Qt.Key_Home) { choose(0); e.accepted = true }
        else if (e.key === Qt.Key_End) { choose(options.length - 1); e.accepted = true }
    }

    RowLayout {
        id: row
        width: parent.width
        spacing: 10
        uniformCellSizes: true
        Repeater {
            model: root.options
            Rectangle {
                id: tile
                required property var modelData
                required property int index
                readonly property bool on: root.mode === modelData.id
                readonly property bool usable: root.enabledAt(index)
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.preferredWidth: 100
                implicitHeight: col.implicitHeight + 28
                radius: 12
                color: on ? Qt.alpha(Look.cyan, 0.10) : hover.hovered && usable ? Look.hover : Look.tileFill
                border.width: on ? 2 : 1
                border.color: on ? Look.cyan : Look.tileLine
                opacity: usable ? 1 : 0.5
                Behavior on color { enabled: !root.reducedMotion; ColorAnimation { duration: 120 } }
                Behavior on border.color { enabled: !root.reducedMotion; ColorAnimation { duration: 120 } }
                Accessible.role: Accessible.RadioButton
                Accessible.name: modelData.label
                Accessible.description: modelData.hint
                Accessible.checked: on
                Accessible.selectable: usable
                Accessible.onPressAction: root.choose(index)

                // keyboard focus ring on the selected tile while the group has focus
                Rectangle {
                    anchors.fill: parent; anchors.margins: -4
                    radius: parent.radius + 4
                    color: "transparent"
                    border.width: 2; border.color: Look.ink
                    visible: tile.on && root.activeFocus
                }
                HoverHandler { id: hover; enabled: tile.usable; cursorShape: Qt.PointingHandCursor }
                TapHandler { enabled: tile.usable; onTapped: { root.forceActiveFocus(); root.choose(tile.index) } }

                ColumnLayout {
                    id: col
                    anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                    spacing: 6
                    RowLayout {
                        spacing: 6
                        Layout.preferredHeight: 22   // the tick appearing must not move the label or the line under it
                        Text {
                            id: tick
                            visible: tile.on
                            font.family: root.symbols ? "Material Symbols Rounded" : root.sans
                            font.pixelSize: Look.px(18)
                            color: Look.cyan
                            text: root.symbols ? "check" : "✓"
                            Accessible.ignored: true
                        }
                        Text {
                            Layout.fillWidth: true
                            text: tile.modelData.label
                            verticalAlignment: Text.AlignVCenter
                            textFormat: Text.PlainText
                            font.family: root.sans; font.pixelSize: Look.sizeBody; font.weight: Font.DemiBold
                            color: tile.on ? Look.cyan : Look.ink
                            elide: Text.ElideRight
                        }
                    }
                    Text {
                        Layout.fillWidth: true
                        text: tile.modelData.hint
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        font.family: root.sans; font.pixelSize: Look.sizeDetail
                        color: Look.dim
                    }
                }
            }
        }
    }
}
