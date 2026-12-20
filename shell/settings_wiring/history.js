// Wiring for shell/ui/HistoryPage.qml. Imported by SettingsAppBody as: import "settings_wiring/history.js" as WHistory
// then called as WHistory.attach(ui, p, Qt, win.open)   (the 4th argument is optional: it switches settings section).
//
// Daemon: event "history" lands in ui.history = {items[], q, total, privacy, days, error?, note?} and ui.historyNote.
// Command: {cmd:"history", what:"list|export|clear|set", q, format}  (nimbusd.history_command).

function attach(ui, p, Qt, goto) {
    const h = () => ui.history || ({})

    p.entries = Qt.binding(() => h().items || h().entries || [])
    p.privacy = Qt.binding(() => h().privacy || "full")
    p.days = Qt.binding(() => h().days !== undefined && h().days !== null ? Number(h().days) : 0)
    p.total = Qt.binding(() => h().total !== undefined && h().total !== null ? Number(h().total) : -1)

    // note, error and loading are dismissable / transient in the page, so they are set imperatively on each event
    const sync = function () {
        p.error = h().error ? String(h().error) : ""
        p.note = ui.historyNote && !h().error ? String(ui.historyNote) : ""
        p.loading = false
    }
    if (ui.historyChanged) ui.historyChanged.connect(sync)
    if (ui.historyNoteChanged) ui.historyNoteChanged.connect(sync)
    sync()

    const ask = function (m) { p.loading = true; ui.toClient(Object.assign({ cmd: "history" }, m)) }
    const q = function (v) { return String(v || "").trim().slice(0, 80) }

    p.history.connect(function (op, payload) {
        payload = payload || ({})
        if (op === "search") ask({ what: "list", q: q(payload.query) })
        else if (op === "export") ask({ what: "export", format: payload.format === "csv" || payload.format === "md" ? payload.format : "json", q: q(payload.query) })
        else if (op === "clear") ask({ what: "clear" })
        else if (op === "set") {   // retention and privacy mode: only the keys the page sent; the daemon checks the values
            var m = { what: "set", q: q(p.query) }
            if (payload.privacy === "full" || payload.privacy === "requests" || payload.privacy === "off") m.privacy = payload.privacy
            if (payload.days !== undefined && isFinite(Number(payload.days)) && Number(payload.days) >= 0) m.days = Math.round(Number(payload.days))
            ask(m)
        }
        else if (op === "run_again") {
            for (const e of (h().items || h().entries || []))
                if (String(e.id) === String(payload.id)) { if (e.request) ui.send(String(e.request)); return }
        }
    })
    p.openEntry.connect(function (id) { /* the page already holds the steps; nothing to fetch */ })
    p.openSettings.connect(function (page) {
        if (typeof goto === "function") goto(String(page))
        else if (ui.openFullSettings) ui.openFullSettings(String(page))
    })
    p.copied.connect(function (text) { ui.copyText(text) })

    ask({ what: "list", q: "" })
}
