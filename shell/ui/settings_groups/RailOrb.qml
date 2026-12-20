import QtQuick
import "../../arc" as Arc

// The orb at the head of the settings rail. Its own file so a build without shell/arc beside shell/ui still opens the
// window: GroupNav loads this through a Loader and draws a flat ring when it cannot.
Item {
    id: root
    property string scene: "ready"
    property real orbD: 96
    property bool still: false          // offscreen stills: software canvas and a fixed time step
    property bool reduced: false
    property real level: 0
    readonly property color accent: view.accent
    implicitWidth: orbD
    implicitHeight: orbD
    Arc.ArcView {
        id: view
        anchors.centerIn: parent
        hero: true; orbD: root.orbD; showTitle: false; shade: 0; glow: 0.5
        scene: root.scene
        reducedMotion: root.reduced
        forceImage: root.still; fixedDt: root.still ? 1 / 30 : 0
        micLevel: root.level; speakLevel: root.level
    }
}
