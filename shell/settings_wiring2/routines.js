// Wiring for Settings > Routines (RoutinesPage.qml). Usage in SettingsAppBody.qml:
//   import "settings_wiring2/routines.js" as WRoutines
//   ... else if (id === "routines") WRoutines.attach(ui, p, Qt)
// Host data: ui.obLive.routines_state = payload of the daemon event "routines_state" (kept by the onboarding Router,
//   "routines_state" is in its known list):
//   {routines:[{name, phrases[], steps[], schedule, schedule_text, scheduled, created, sensitive}], can_schedule,
//    max_routines, max_steps, notice, error, saved}
// Commands out: {cmd:"routines", op: list|save|duplicate|delete|run, ...}  (see nimbusd.py and routines_ui.py)

function attach(ui, p, Qt) {
    var live = function () { return (ui && ui.obLive) || ({}) }
    p.st = Qt.binding(function () { return live().routines_state || ({ routines: [], can_schedule: false, notice: "", error: "", saved: "" }) })
    p.loading = Qt.binding(function () { return live().routines_state === undefined })
    p.routine.connect(function (m) { ui.toClient(Object.assign({ cmd: "routines" }, m)) })
    ui.toClient({ cmd: "routines", op: "list" })
}
