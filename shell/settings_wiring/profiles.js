// Wiring for shell/ui/ProfilesPage.qml. Imported by SettingsAppBody as: import "settings_wiring/profiles.js" as WProfiles
// then called as WProfiles.attach(ui, p, Qt). `ui` is the host (shell.qml or windows/bar.qml), `p` the page.
//
// Daemon: event "profile" (profiles.Manager.payload) lands in ui.profile:
//   {id, name, auto, pinned, ..., defs: [page-shaped profiles], profiles: [{id,name,icon,blurb}], error?: {what, error}}
// Commands: {cmd:"profile", op:"select|save|delete|duplicate", data:{...}} and the bar's {cmd:"profile", what:"auto", on}.

function attach(ui, p, Qt) {
    const pr = () => ui.profile || ({})

    p.profiles = Qt.binding(() => pr().defs || pr().profiles || [])
    p.active = Qt.binding(() => pr().id || "default")
    p.autoSwitch = Qt.binding(() => pr().auto === true)
    // the model picker offers what the bar offers: ui.models rows are [id, icon, name]
    p.models = Qt.binding(() => (ui.models || []).map(m => ({ value: String(m[0]), label: String(m[2] || m[0]) })))
    // no "profile" event yet = the daemon has not answered: show the skeleton, and the page disables itself
    p.loading = Qt.binding(() => ui.profile === null || ui.profile === undefined)
    p.connected = Qt.binding(() => ui.profile !== null && ui.profile !== undefined)

    // A refusal rides on the next "profile" event as `error`. Set imperatively so the page's own Dismiss sticks
    // until the daemon reports something new.
    let lastErr = null
    const syncError = function () {
        const e = pr().error || null
        if (e !== lastErr) { lastErr = e; p.error = e }
    }
    if (ui.profileChanged) ui.profileChanged.connect(syncError)
    syncError()

    p.profile.connect(function (op, data) {
        if (op !== "select" && op !== "save" && op !== "delete" && op !== "duplicate") return
        ui.toClient({ cmd: "profile", op: op, data: data || ({}) })
    })
    p.autoToggled.connect(function (on) { ui.toClient({ cmd: "profile", what: "auto", on: on === true }) })

    // fresh data when the page opens
    ui.toClient({ cmd: "profile", what: "list" })   // the daemon re-sends the "profile" event, silently
}
