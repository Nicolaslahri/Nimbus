// Wiring for Settings > Learned (LearnedPage.qml). Usage in SettingsAppBody.qml:
//   import "settings_wiring/learned.js" as WLearned
//   ... else if (id === "learned") WLearned.attach(ui, p, Qt)
// Host data used (all kept by shell/shell.qml and windows/bar.qml from daemon events):
//   ui.learnedItems   [{id, kind, status, trust 0..4, conf 0..1, text, source, ...}]   event "learned" op "list"
//   ui.learnedStats   {mode, incognito, pending_review, undo_depth, redo_depth, ...}   event "learned" op "stats"
//   ui.learnedMsg     error text or a note                                              (same event)
//   ui.learnedReview  [{id, draft:{kind,text,scope}, state, reason, provenance:{trust}}]   NEW, op "review"  (optional)
//   ui.learnedMacros  [{id, name, steps, request, lastRun}]                              NEW, event "macros" (optional)
// A missing optional property just means that part of the page stays empty.

function _arr(v) { return Array.isArray(v) ? v : [] }

// daemon item -> page item. Trust is 0..4 on the daemon and the page wants 0..1 (or 0..100).
function item(it) {
    return { id: it.id, kind: it.kind, status: it.status, trust: (Number(it.trust) || 0) / 4,
             confidence: Number(it.conf !== undefined ? it.conf : it.confidence) || 0, text: it.text || "", source: it.source || "",
             scope: it.scope || "", pinned: it.pinned === true }
}

// live items plus the drafts waiting in the review queue (shown as quarantined)
function items(ui) {
    var out = _arr(ui.learnedItems).map(item), seen = {}
    for (var i = 0; i < out.length; i++) seen[out[i].id] = true
    var q = _arr(ui.learnedReview)
    for (var j = 0; j < q.length; j++) {
        var r = q[j], d = r.draft || {}
        if (!r.id || seen[r.id]) continue
        out.push({ id: r.id, kind: d.kind || "note", status: "quarantine", trust: ((r.provenance && r.provenance.trust) || 0) / 4,
                   confidence: 0, text: d.text || "", source: r.reason || "", scope: d.scope || "", pinned: false })
    }
    return out
}

// learnedMsg is an error text, or one of the host's own notes
function errorOf(ui) {
    var m = ui.learnedError !== undefined ? String(ui.learnedError || "") : String(ui.learnedMsg || "")
    if (m === "" || m === "Undone." || m.indexOf("Nothing learned yet") === 0) return ""
    return m
}

function refresh(ui) {
    ui.toClient({ cmd: "learn", op: "list", limit: 200 })
    ui.toClient({ cmd: "learn", op: "stats" })
    ui.toClient({ cmd: "learn", op: "review" })
    ui.toClient({ cmd: "macro", op: "list" })
}

function attach(ui, p, Qt) {
    var st = function () { return ui.learnedStats || ({}) }
    p.items = Qt.binding(function () { return items(ui) })
    p.mode = Qt.binding(function () { return st().mode || "ask" })
    p.macros = Qt.binding(function () { return _arr(ui.learnedMacros) })
    p.undoDepth = Qt.binding(function () { return Number(st().undo_depth) || 0 })
    p.redoDepth = Qt.binding(function () { return Number(st().redo_depth) || 0 })
    p.error = Qt.binding(function () { return errorOf(ui) })

    p.learn.connect(function (action, args) {
        args = args || ({})
        var m = null
        if (action === "edit") m = { cmd: "learn", op: "edit", id: args.id, text: args.text }
        else if (action === "forget") m = { cmd: "learn", op: "forget", id: args.id }
        else if (action === "undo") m = { cmd: "learn", op: "undo", n: 1 }
        else if (action === "redo") m = { cmd: "learn", op: "redo" }
        else if (action === "review") m = { cmd: "learn", op: args.decision === "approve" ? "accept" : "reject", id: args.id }
        else if (action === "purge" && args.scope === "all") m = { cmd: "learn", op: "purge_all", confirmed: true }
        if (!m) return
        ui.toClient(m)
        ui.toClient({ cmd: "learn", op: "review" })     // the host refreshes list and stats itself; the queue it does not
    })
    p.macro.connect(function (action, args) {
        args = args || ({})
        if (action === "run") ui.send("run macro " + args.id)
        else if (action === "rename") ui.toClient({ cmd: "macro", op: "rename", id: args.id, name: args.name })
        else if (action === "delete") ui.toClient({ cmd: "macro", op: "delete", id: args.id })
    })
    p.setMode.connect(function (mode) { ui.toClient({ cmd: "learn", op: "mode", mode: mode }); ui.toClient({ cmd: "learn", op: "stats" }) })
    p.retry.connect(function () { refresh(ui) })
    refresh(ui)
}
