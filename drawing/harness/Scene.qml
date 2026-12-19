import QtQuick
import "file:///SHELL_DRAW"

// Harness scene: a screenshot with the drawings the engine produced rendered over it.
Rectangle {
    id: stage
    width: Math.round(sceneW * sceneScale); height: Math.round(sceneH * sceneScale)
    color: "#0d0e16"
    readonly property var payloads: JSON.parse(sceneJson)
    Image { anchors.fill: parent; source: bgUrl; fillMode: Image.Stretch }
    Repeater {
        model: stage.payloads
        delegate: DrawShape {
            required property var modelData
            d: modelData
            mon: ({ x: sceneX, y: sceneY, w: sceneW, h: sceneH, dpr: 1 / sceneScale })   // dpr maps layout points to this stage
            family: "DejaVu Sans"
            reduced: reduceMotion
        }
    }
}
