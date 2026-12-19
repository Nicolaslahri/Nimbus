import Quickshell
import Quickshell.Wayland
import QtQuick

// Voice click badges and the mouse grid ("show numbers", "show grid"): one transparent, click-through layer-shell
// window per monitor. Feed it the daemon's legacy "draw" events with handle(d); each carries the monitor it belongs to
// (points relative to that monitor). The window never takes input, so a click always reaches the app below.
Scope {
    id: vc
    property string family: "sans-serif"
    property var items: []            // [{ did, monitor, json }]
    property int rev: 0

    function handle(d) {
        if (d.clear) { items = []; rev++; return }
        const next = items.slice()
        next.push({ did: d.id, monitor: d.monitor || "", json: JSON.stringify(d) })
        items = next; rev++
    }
    function drop(id) { items = items.filter(i => i.did !== id); rev++ }

    Variants {
        model: Quickshell.screens
        PanelWindow {
            id: win
            required property var modelData
            screen: modelData
            readonly property var mine: { vc.rev; return vc.items.filter(i => !i.monitor || i.monitor === modelData.name) }
            anchors { top: true; bottom: true; left: true; right: true }
            color: "transparent"
            exclusionMode: ExclusionMode.Ignore
            WlrLayershell.layer: WlrLayer.Overlay
            WlrLayershell.namespace: "nimbus-voiceclick"
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
            mask: Region {}
            visible: mine.length > 0
            Repeater {
                model: win.mine
                delegate: Annotation {
                    required property var modelData
                    d: JSON.parse(modelData.json)
                    family: vc.family
                    onExpired: vc.drop(modelData.did)
                }
            }
        }
    }
}
