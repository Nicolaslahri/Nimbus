pragma ComponentBehavior: Bound
// Desktop widgets on Linux: one layer-shell window per visible widget (layer "bottom" sits on the desktop under
// your windows, "overlay" floats above them). The daemon (widgets.py) owns the list, the data and the positions;
// this only draws, and sends move / resize / action / answer commands back. See docs/widgets.md.
import Quickshell
import Quickshell.Wayland
import QtQuick

Scope {
    id: wl
    required property var ui          // the shell root: palette, homeScreen, toClient()
    property var list: []             // summaries from the "widgets" event
    property var byId: ({})
    property var frames: ({})
    property var qmls: ({})
    property var datas: ({})
    property var confirm: null
    property string idsKey: ""
    property var shownIds: []         // the widgets the daemon says are visible
    readonly property var ids: wl.ui.widgetLayerVisible !== false ? wl.shownIds : []   // the Widgets page's layer switch hides them all
    signal runText(string text)

    function onEvent(ev, d) {
        if (ev === "widgets") {
            const map = {}
            for (const w of d.widgets) map[w.id] = w
            const visible = d.widgets.filter(w => w.visible).map(w => w.id).sort()
            wl.byId = map
            wl.list = d.widgets
            const key = visible.join("|")
            if (key !== wl.idsKey) { wl.idsKey = key; wl.shownIds = visible }   // windows are only rebuilt when this set changes
            ui.widgetList = d.widgets
            ui.widgetTemplates = d.templates || []
        } else if (ev === "widget_frame") {
            const f = Object.assign({}, wl.frames); f[d.id] = d.frame; wl.frames = f
        } else if (ev === "widget_qml") {
            const q = Object.assign({}, wl.qmls); q[d.id] = d; wl.qmls = q
        } else if (ev === "widget_data") {
            const x = Object.assign({}, wl.datas); x[d.id] = d; wl.datas = x
        } else if (ev === "widget_confirm") {
            wl.confirm = d.kind === "closed" ? null : d
            ui.widgetConfirm = wl.confirm
        } else if (ev === "widget_layer") {      // "hide widgets" / "show widgets" by voice: the orb menu's sixth bead, said aloud
            ui.widgetLayerVisible = d.visible !== false
            ui.saveSettings()
        } else if (ev === "widget_run") {
            ui.send(d.text)
        } else if (ev === "widget_error") {
            ui.errorText = d.error
        }
    }
    function ask(message) { ui.toClient(message) }
    // Widgets sit on any monitor: the daemon keeps the screen's name next to x and y (widgets.py move)
    function screenFor(name) {
        const l = Quickshell.screens
        for (let i = 0; i < l.length; i++) if (l[i].name === name) return l[i]
        return wl.ui.homeScreen
    }
    function screenAt(gx, gy, except) {
        const l = Quickshell.screens
        for (let i = 0; i < l.length; i++) {
            const s = l[i]
            if (s !== except && gx >= s.x && gx < s.x + s.width && gy >= s.y && gy < s.y + s.height) return s
        }
        return null
    }

    Variants {
        model: wl.ids
        PanelWindow {
            id: win
            required property string modelData
            readonly property var info: wl.byId[modelData] || ({})
            property real dragX: 0     // accumulated while dragging; the daemon is told once, on release
            property real dragY: 0
            property real sizeW: 0
            property real sizeH: 0
            property bool moving: false
            property bool sizing: false
            readonly property real curX: moving ? dragX : (info.x !== undefined ? info.x : 60)
            readonly property real curY: moving ? dragY : (info.y !== undefined ? info.y : 60)
            readonly property real curW: sizing ? sizeW : (info.w !== undefined ? info.w : 260)
            readonly property real curH: sizing ? sizeH : (info.h !== undefined ? info.h : 140)

            screen: wl.screenFor(info.screen || "")
            anchors { left: true; top: true }
            margins { left: Math.max(0, Math.min(curX, (screen ? screen.width : 1920) - 40)); top: Math.max(0, Math.min(curY, (screen ? screen.height : 1080) - 40)) }
            implicitWidth: curW
            implicitHeight: curH
            color: "transparent"
            exclusionMode: ExclusionMode.Ignore
            WlrLayershell.layer: info.layer === "overlay" ? WlrLayer.Overlay : WlrLayer.Bottom
            WlrLayershell.namespace: "nimbus-widget-" + modelData
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.None

            // Dragged past the edge of its monitor: the widget moves on to the neighbour that is there (no grid, no slots).
            // A layer-shell window cannot leave its output, so the move is committed to the other one at the same spot.
            function hop() {
                const s = win.screen
                if (!s || s.x === undefined) return
                const gx = s.x + win.dragX + win.curW / 2, gy = s.y + win.dragY + win.curH / 2
                if (gx >= s.x && gx < s.x + s.width && gy >= s.y && gy < s.y + s.height) return
                const t = wl.screenAt(gx, gy, s)
                if (!t) return
                const nx = Math.max(0, Math.min(t.width - 40, s.x + win.dragX - t.x))
                const ny = Math.max(0, Math.min(t.height - 40, s.y + win.dragY - t.y))
                win.moving = false
                wl.ask({ cmd: "widget_move", id: win.modelData, x: Math.round(nx), y: Math.round(ny), screen: t.name })
            }

            WidgetView {
                anchors.fill: parent
                ui: wl.ui
                widgetId: win.modelData
                title: win.info.name || ""
                frame: wl.frames[win.modelData] || null
                qmlSource: wl.qmls[win.modelData] ? wl.qmls[win.modelData].source : ""
                qmlStyle: wl.qmls[win.modelData] && wl.qmls[win.modelData].style ? wl.qmls[win.modelData].style : ({ background: "glass", radius: 22, padding: 14 })
                qmlData: wl.datas[win.modelData] || ({})
                confirm: wl.confirm
                draggable: win.info.draggable !== false
                resizable: win.info.resizable !== false
                onAct: (name, args) => wl.ask({ cmd: "widget_action", id: win.modelData, action: name, args: args })
                onAnswer: (token, ok) => wl.ask({ cmd: "widget_answer", token: token, ok: ok })
                onHideRequested: wl.ask({ cmd: "widget_hide", id: win.modelData })
                // A layer-shell window cannot learn where the pointer is on screen, only where it is inside the window,
                // so a drag moves the window by how far the pointer has strayed from where it was grabbed.
                onMoveBegin: { win.dragX = win.curX; win.dragY = win.curY; win.moving = true }
                onMoveBy: (dx, dy) => { if (win.moving) { win.dragX += dx; win.dragY += dy; win.hop() } }
                onMoveEnd: {
                    if (!win.moving) return
                    win.moving = false
                    wl.ask({ cmd: "widget_move", id: win.modelData, x: Math.round(win.dragX), y: Math.round(win.dragY),
                                screen: win.screen ? win.screen.name : "" })
                }
                onResizeBegin: { win.sizeW = win.curW; win.sizeH = win.curH; win.sizing = true }
                onResizeBy: (dx, dy) => {
                    if (!win.sizing) return
                    win.sizeW = Math.max(win.info.min_w || 100, win.sizeW + dx)
                    win.sizeH = Math.max(win.info.min_h || 60, win.sizeH + dy)
                }
                onResizeEnd: {
                    if (!win.sizing) return
                    win.sizing = false
                    wl.ask({ cmd: "widget_resize", id: win.modelData, w: Math.round(win.sizeW), h: Math.round(win.sizeH) })
                }
            }
        }
    }
}
