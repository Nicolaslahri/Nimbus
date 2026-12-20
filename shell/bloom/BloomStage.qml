// STUB (commit 1): the orb alone and an empty pill, with the final API v1 surface so hosts can build against it.
import QtQuick
import "../arc" as Arc

Item {
    id: stage
    required property var ui
    required property BloomHost host
    property bool active: host.visible && !host.screenLocked
    property int idleFps: 30
    property bool offscreen: false
    property real fixedDt: 0
    property var beatOverride: null
    readonly property var beat: beatOverride || ({ id: "resting", label: "" })
    readonly property string beatId: beat ? beat.id : "resting"
    readonly property real orbD: host.orbPx(ui.orbSize)
    readonly property point orbCenter: Qt.point(host.orbHome.x < 0 ? width / 2 : host.orbHome.x, host.orbHome.y < 0 ? height - orbD / 2 - 96 : host.orbHome.y)
    readonly property string pillSide: "right"
    readonly property bool menuOpen: false
    readonly property bool typing: false
    readonly property var hitItems: host.hitItems
    readonly property string hitRects: host.hitRects
    readonly property real clock: 0
    function openTyping() {}
    function openMenu(on) {}
    function closeAll() {}
    function snapshotBeats() { return ["resting"] }
    signal intent(string kind, var data)
    signal beatChanged(string id)
    signal settingsRequested(string section)
    signal orbDragged(real cx, real cy)
    signal orbDropped(real cx, real cy)

    Arc.ArcView {
        x: stage.orbCenter.x - width / 2; y: stage.orbCenter.y - height / 2
        hero: true; orbD: stage.orbD; showTitle: false; shade: 0; glow: 0.55
        forceImage: stage.offscreen
        animate: stage.active
        scene: "ready"
    }
}
