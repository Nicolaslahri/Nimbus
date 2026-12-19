// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// ArcFullView: the large round view (about 360 px) the user opens from the orb (middle-click).
// A dark round face with the full arc animation and the scene title underneath. Click to close.
import QtQuick

Item {
    id: full
    required property var controller            // ArcController
    property bool reducedMotion: false
    property real diameter: 360
    property bool forceImage: false             // software rendering (tests)
    signal closed()

    implicitWidth: diameter + 24
    implicitHeight: diameter + 24

    Rectangle {
        anchors.centerIn: parent
        width: full.diameter + 16; height: width; radius: width / 2
        color: "#f51b1d30"
        border.color: "#24ffffff"; border.width: 1
    }
    ArcView {
        id: view
        anchors.centerIn: parent
        width: full.diameter; height: full.diameter
        preset: "full"
        showFace: true
        forceImage: full.forceImage
        reducedMotion: full.reducedMotion
        scene: full.controller.scene
        seq: full.controller.seq
        micLevel: full.controller.micLevel
        speakLevel: full.controller.speakLevel
        aimX: full.controller.aimX; aimY: full.controller.aimY
        scrollDir: full.controller.scrollDir
        keyCount: full.controller.keyCount
        progress: full.controller.progress
        muted: full.controller.muted
    }
    TapHandler { onTapped: full.closed() }
}
