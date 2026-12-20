// Wiring for shell/ui/UsagePage.qml. Imported by SettingsAppBody as: import "settings_wiring/usage.js" as WUsage
// then called as WUsage.attach(ui, p, Qt).
//
// Daemon: event "usage" (usage.Tracker.summary(): today, month, providers[], days[], budget{daily,monthly}) lands in
// ui.usage; the page reads that shape as-is. Commands: {cmd:"usage"} and {cmd:"usage_budget", daily?, monthly?} (USD, 0 = off).
// "usage_alert" carries a sentence ("Nimbus usage: daily spend $x is over the $y budget"); hosts keep it in ui.usageAlert.

// The daemon's alert text (or an already structured object) as the page's {level, kind, text}.
function parseAlert(a) {
    if (!a) return ({})
    if (typeof a === "object") return a.level ? a : ({})
    const text = String(a)
    return { level: /\bover\b/.test(text) ? 100 : 80, kind: /monthly/i.test(text) ? "monthly" : "daily", text: text }
}

function attach(ui, p, Qt) {
    p.usage = Qt.binding(() => ui.usage || ({}))
    p.loading = Qt.binding(() => ui.usage === null || ui.usage === undefined)
    p.alert = Qt.binding(() => parseAlert(ui.usageAlert))   // needs the host property, see the lead's notes

    p.usageBudget.connect(function (patch) {
        const m = { cmd: "usage_budget" }
        patch = patch || ({})
        if (patch.daily !== undefined && isFinite(Number(patch.daily))) m.daily = Math.max(0, Number(patch.daily))
        if (patch.monthly !== undefined && isFinite(Number(patch.monthly))) m.monthly = Math.max(0, Number(patch.monthly))
        if (m.daily === undefined && m.monthly === undefined) return
        ui.toClient(m)
    })
    p.refresh.connect(function () { ui.toClient({ cmd: "usage" }) })
    p.dismissError.connect(function () { p.error = "" })
    // pillRequested({id, kind:"usage", label, progress, tone, quiet}) is for the Island; hosts have no pill slot yet.

    ui.toClient({ cmd: "usage" })
}
