import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One output device: pick as Nimbus's speaker (radio row) and a volume slider.
// Two tab stops: the row (Enter or Space picks it), then the slider.
Item {
    id: root
    property string deviceId: ""
    property string name: ""
    property bool current: false
    property bool bluetooth: false
    property real volume: 0.5             // 0..1
    property int pos: 0
    property int count: 0
    property bool compact: false
    signal picked()
    signal volumePicked(real v)
    implicitWidth: 480
    implicitHeight: compact ? Math.max(Theme.rowH + 28, 72) : Theme.rowH + 8

    Rectangle {
        anchors.fill: parent
        radius: Theme.r.sm
        color: root.current ? Theme.surfaceRaised : Qt.alpha(Theme.text, hover.hovered ? 0.05 : 0)
        border.width: Theme.hc && root.current ? 1 : 0
        border.color: Theme.text
        Rectangle { visible: root.current; width: 3; height: 16; radius: 1.5
            x: LayoutMirroring.enabled ? parent.width - 3 : 0; anchors.verticalCenter: parent.verticalCenter; color: Theme.accent }
    }
    GridLayout {
        anchors.fill: parent
        anchors.leftMargin: 12; anchors.rightMargin: 12
        columns: root.compact ? 1 : 2
        columnSpacing: Theme.sp.lg; rowSpacing: 0

        T.Control {
            id: pick
            Layout.fillWidth: true
            Layout.preferredHeight: root.compact ? Theme.rowH : root.height
            focusPolicy: Qt.StrongFocus
            Accessible.role: Accessible.RadioButton
            Accessible.name: root.name
            Accessible.checked: root.current
            Accessible.description: (root.bluetooth ? qsTr("Bluetooth. ") : "") + (root.current ? qsTr("Selected output. ") : "")
                + (root.count > 0 ? qsTr("%1 of %2").arg(root.pos + 1).arg(root.count) : "")
            Accessible.onPressAction: root.picked()
            Keys.onReturnPressed: root.picked()
            Keys.onEnterPressed: root.picked()
            Keys.onSpacePressed: root.picked()
            RowLayout {
                anchors.fill: parent
                spacing: Theme.sp.md
                // radio mark: ring, filled dot when current
                Rectangle {
                    Layout.preferredWidth: 20; Layout.preferredHeight: 20; radius: 10
                    color: "transparent"
                    border.width: 2; border.color: root.current ? Theme.accentFill : Theme.strokeStrong
                    Rectangle { anchors.centerIn: parent; width: root.current ? 10 : 0; height: width; radius: width / 2; color: Theme.accentFill
                        Behavior on width { NumberAnimation { duration: Motion.fast } } }
                }
                Icon { name: "volume_up"; size: 20; color: root.current ? Theme.accentText : Theme.textDim }
                Label { text: root.name; Layout.fillWidth: true; Layout.alignment: Qt.AlignVCenter; wrapMode: Text.NoWrap; elide: Text.ElideRight }
                Badge { visible: root.bluetooth; text: qsTr("Bluetooth") }
            }
            FocusRing { target: pick; radius: Theme.r.sm; gap: 0 }
            HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: { pick.forceActiveFocus(); root.picked() } }
        }
        RowLayout {
            Layout.preferredWidth: root.compact ? -1 : 220
            Layout.fillWidth: root.compact
            spacing: Theme.sp.sm
            Icon { name: "volume_up"; size: 20; color: Theme.textDim }
            Slider {
                id: vol
                Layout.fillWidth: true
                from: 0; to: 100; stepSize: 5
                unit: "%"
                label: qsTr("%1 volume").arg(root.name)
                Binding on value { value: Math.round(root.volume * 100); when: !vol.pressed }
                onMoved: root.volumeChanged(value / 100)
            }
            Label { text: Math.round(vol.value) + "%"; role: "caption"; dim: true; Layout.preferredWidth: 36
                horizontalAlignment: Text.AlignRight; wrapMode: Text.NoWrap }
        }
    }
}
