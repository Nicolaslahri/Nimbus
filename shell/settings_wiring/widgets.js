// Wiring for Settings > Widgets (WidgetsPage.qml). Usage in SettingsAppBody.qml:
//   import "settings_wiring/widgets.js" as WWidgets
//   ... else if (id === "widgets") WWidgets.attach(ui, p, Qt)
// Host data used:
//   ui.widgetList      [{id,name,kind,description,layer,visible,broken,errors,x,y,w,h,...}]   event "widgets"
//   ui.widgetConfirm   {token,id,kind,prompt} or null                                          event "widget_confirm"
//   ui.errorText       last error (event "widget_error")
//   ui.stickyNotes     [{id,title,text,color (7 colours),pinned,items:[{t,done}],pos}]   NEW, event "stickies" (optional)
//   ui.widgetLayerVisible  bool   host-local; both hosts hide / show the desktop widget windows from it and keep it in settings

function _arr(v) { return Array.isArray(v) ? v : [] }

function widget(w) {
    return { id: w.id, type: w.type || w.id, name: w.name || "", description: w.description || "", enabled: w.visible === true && w.broken !== true,
             pos: { x: w.x || 0, y: w.y || 0 }, size: { w: w.w || 260, h: w.h || 140 }, config: w.config || ({}), params: w.params,
             broken: w.broken === true, errors: w.errors || [], layer: w.layer || "bottom" }
}

// The page shows all seven daemon colours (stickies.PALETTE) under their own names. The page's older four tint names
// still map to a colour, so a host or fixture that sends them keeps working.
var COLORS = ["yellow", "orange", "pink", "purple", "blue", "green", "grey"]
var LEGACY_TINT = { neutral1: "grey", neutral2: "blue", neutral3: "purple", accent: "yellow" }
function colorOf(v) { var c = LEGACY_TINT[v] || String(v || ""); return COLORS.indexOf(c) >= 0 ? c : "" }

function sticky(n) {
    return { id: n.id, title: n.title || "", text: n.text || "", tint: colorOf(n.color) || "yellow", checklist: _arr(n.items), pinned: n.pinned === true, pos: n.pos || undefined }
}

function attach(ui, p, Qt) {
    p.widgets = Qt.binding(function () { return _arr(ui.widgetList).map(widget) })
    p.stickies = Qt.binding(function () { return _arr(ui.stickyNotes).map(sticky) })
    p.layerVisible = Qt.binding(function () { return ui.widgetLayerVisible !== false })
    p.error = Qt.binding(function () { return ui.errorText || "" })
    p.confirmAsk = Qt.binding(function () { var c = ui.widgetConfirm; return c && c.kind !== "action" ? c : null })

    p.widgetSet.connect(function (id, on) { ui.toClient({ cmd: on ? "widget_show" : "widget_hide", id: id }) })
    p.move.connect(function (id, pos) { ui.toClient({ cmd: "widget_move", id: id, x: Math.round(pos.x), y: Math.round(pos.y) }) })
    p.resize.connect(function (id, size) { ui.toClient({ cmd: "widget_resize", id: id, w: Math.round(size.w), h: Math.round(size.h) }) })
    p.answer.connect(function (token, ok) { ui.toClient({ cmd: "widget_answer", token: token, ok: ok === true }) })
    p.layerToggled.connect(function (on) {
        if (ui.widgetLayerVisible === undefined) return
        ui.widgetLayerVisible = on
        if (typeof ui.saveSettings === "function") ui.saveSettings()   // the host hides or shows the widget windows and remembers it
    })
    p.dismissError.connect(function () { ui.errorText = "" })
    p.sticky.connect(function (op) {
        op = op || ({})
        var m = { cmd: "sticky", op: op.op, id: op.id }
        if (op.op === "text") m.text = op.text
        else if (op.op === "tint") m.color = colorOf(op.tint) || "yellow"
        else if (op.op === "title") m.title = String(op.title || "").slice(0, 60)
        else if (op.op === "pin") m.pinned = op.pinned === true
        else if (op.op === "item") { m.index = op.index; m.done = op.done === true }
        else if (op.op === "add_item") m.text = op.text
        else if (op.op === "move") m.pos = op.pos
        else if (op.op !== "new" && op.op !== "delete") return
        ui.toClient(m)
    })
    // p.config (per-widget settings) and p.arrangeRequested have no daemon command or host mode yet; see the lead's notes.

    ui.toClient({ cmd: "widget_list" })
    ui.toClient({ cmd: "sticky", op: "list" })
}
