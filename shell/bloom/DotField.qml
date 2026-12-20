// A field of round dots drawn by the GPU. The owner calls begin(), put() for every dot in drawing order (later ones go over
// earlier ones), then commit(). The dots travel in a small data texture (4096 x 3 bytes) and one fragment shader
// (shaders/dots.frag) paints them all, so the cost of a frame is a few thousand byte writes plus one draw, not a
// canvas stroke per bead. `ready` is false where the shader cannot run (the software renderer, a missing .qsb): the owner
// then draws with the 2D canvas as before.
import QtQuick

Item {
    id: field
    property color c1: "#8fe5ff"           // the colour of kind 1 (and 4)
    property color c2: "#b9a8ff"           // kind 2
    readonly property int capacity: 4096
    readonly property bool ready: fx.status !== ShaderEffect.Error && GraphicsInfo.api !== GraphicsInfo.Unknown && GraphicsInfo.api !== GraphicsInfo.Software && GraphicsInfo.api !== GraphicsInfo.Null
    property int count: 0
    property int _n: 0
    property var _im: null
    property var _d: null

    // kinds: 0 white, 1 c1, 2 c2, 3 grey, 4 soft light (linear fall-off to the rim, c1)
    function begin() { _n = 0 }
    function put(x, y, r, a, kind) {
        const d = _d
        if (_n >= capacity || a < 0.004 || !d) return
        const n = _n++, cap = capacity
        const xi = Math.max(0, Math.min(65535, Math.round(x * 32))), yi = Math.max(0, Math.min(65535, Math.round(y * 32)))
        const rb = Math.max(0, Math.min(255, Math.round(Math.sqrt(Math.max(0, r) / 64) * 255)))
        d[n * 4] = xi >> 8; d[n * 4 + 1] = xi & 255; d[n * 4 + 2] = rb
        const o1 = (cap + n) * 4
        d[o1] = yi >> 8; d[o1 + 1] = yi & 255; d[o1 + 2] = Math.max(0, Math.min(255, Math.round(a * 255)))
        d[(2 * cap + n) * 4] = kind
    }
    function commit() { count = _n; if (ready) cv.requestPaint() }
    function clear() { count = 0 }

    // the data texture. It must stay in the tree and visible to be repainted; the 1 px clip parked off-screen keeps it out of sight.
    Item {
        x: -4; y: -4; width: 1; height: 1; clip: true
        Canvas {
            id: cv
            width: field.capacity; height: 3
            smooth: false                                   // nearest: every byte is read back exactly
            renderTarget: Canvas.Image
            renderStrategy: Canvas.Cooperative
            onAvailableChanged: if (available && field._im === null) {
                const g = getContext("2d")
                const im = g.createImageData(field.capacity, 3), d = im.data
                for (let i = 3; i < d.length; i += 4) d[i] = 255      // opaque: the canvas keeps premultiplied pixels, any alpha would alter the bytes
                field._im = im; field._d = d
            }
            onPaint: {
                if (field._im === null) return
                const g = getContext("2d")
                g.putImageData(field._im, 0, 0, 0, 0, field.capacity, 3)
            }
        }
    }
    ShaderEffect {
        id: fx
        anchors.fill: parent
        visible: field.count > 0 && field.visible
        property var dsrc: cv
        property vector2d size: Qt.vector2d(width, height)
        property real count: field.count
        property real capacity: field.capacity
        property color c1: field.c1
        property color c2: field.c2
        blending: true
        fragmentShader: Qt.resolvedUrl("shaders/dots.frag.qsb")
    }
}
