// The Linux adapter: Quickshell's shell root + the full-screen overlay window -> BloomHost. No Quickshell import needed: the
// window and the root are handed in, so this file also loads in the offscreen harness.
import QtQuick

BloomHost {
    id: h
    required property var ui          // shell.qml root
    property var win: null            // the PanelWindow

    screenW: win ? win.width : 1920
    screenH: win ? win.height : 1080
    dpr: win && win.screen && win.screen.devicePixelRatio ? win.screen.devicePixelRatio : 1
    origin: win && win.screen ? Qt.point(win.screen.x, win.screen.y) : Qt.point(0, 0)
    orbHome: Qt.point(ui.orbCX, ui.orbCY)
    fontFamily: ui.sans
    iconFont: ui.iconFont === true
    // the user's pointer is unknown to a layer-shell overlay (ui.px/py is Nimbus's own pointer): the eyes wander

    function orbMoved(cx, cy) { ui.orbCX = cx; ui.orbCY = cy; ui.saveSettings() }
    function openSettings(section) { ui.openFullSettings(section) }
    function intent(kind, data) { ui.bloomIntent(kind, data) }
    function copyText(text) { ui.copyText(text) }
    function openPath(path) { Qt.openUrlExternally("file://" + encodeURI(path)) }
    function openUrl(url) { Qt.openUrlExternally(url) }
}
