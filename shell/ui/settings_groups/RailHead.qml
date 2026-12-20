import QtQuick
import ".."
import "../c"

// Head of the settings rail: the orb (it changes with the section) beside "Settings" and the section's name.
// Falls back to a flat ring when shell/arc is not beside this build (high contrast always uses the ring).
Item {
    id: root
    property string scene: "ready"
    property string name: ""
    property string title: qsTr("Settings")
    property real orbD: 84
    readonly property bool still: Qt.platform.pluginName === "offscreen"
    readonly property color tint: !Theme.hc && orbLoader.item ? orbLoader.item.accent : Theme.accent
    readonly property color tintText: Theme.ensure(tint, Theme.bg, 4.5)
    implicitHeight: orbD + 18
    implicitWidth: 260
    Accessible.role: Accessible.Graphic
    Accessible.name: qsTr("Nimbus orb, %1").arg(name)

    Item {
        x: 14; y: 10; width: root.orbD; height: root.orbD
        Loader {
            id: orbLoader
            anchors.centerIn: parent
            active: !Theme.hc
            source: "RailOrb.qml"
            onLoaded: {
                item.orbD = Qt.binding(function () { return root.orbD })
                item.scene = Qt.binding(function () { return root.scene })
                item.still = root.still
                item.reduced = Qt.binding(function () { return Motion.reduced })
                item.level = Qt.binding(function () { return 0.45 + 0.3 * Math.sin(clock.t * 7.3) * Math.sin(clock.t * 2.1) })
            }
        }
        Orb { visible: orbLoader.status !== Loader.Ready; anchors.centerIn: parent; size: Math.round(root.orbD * 0.6); status: "idle" }
    }
    QtObject { id: clock; property real t: 0 }
    FrameAnimation { running: root.visible && !Motion.reduced && !root.still && orbLoader.status === Loader.Ready; onTriggered: clock.t += Math.min(0.05, frameTime) }

    Column {
        x: root.orbD + 30
        anchors.verticalCenter: parent.verticalCenter
        width: parent.width - x
        spacing: 2
        Text {
            width: parent.width
            text: root.title
            color: Theme.text
            font: Qt.font({ families: Type.families, pixelSize: Math.round(24 * Type.scale), weight: Font.Light })
            elide: Text.ElideRight
            Accessible.ignored: true
        }
        Text {
            width: parent.width
            text: root.name.toUpperCase()
            color: root.tintText
            font: Qt.font({ families: Type.families, pixelSize: Math.max(11, Math.round(11 * Type.scale)), weight: Font.DemiBold, letterSpacing: 2 })
            elide: Text.ElideRight
            Accessible.ignored: true
        }
    }
}
