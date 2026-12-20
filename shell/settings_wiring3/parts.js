// Settings > System > Install missing parts wiring (SystemHealthPage.qml), for both hosts. Used as:
//   import "settings_wiring3/parts.js" as WParts ... else if (id === "system") { ...; WParts.attach(ui, p, Qt) }
//
// Host data: ui.obLive.parts_state (the daemon's parts_state event, kept by OnboardingWizard/Router.qml).
// Commands out: {cmd:"parts_state"} on attach and on Check again; {cmd:"parts_install", id} per Install button.
// Nothing here installs by itself: the page only asks for the state until the user presses an Install button.

function attach(ui, p, Qt) {
    p.parts = Qt.binding(function () { return (ui && ui.obLive && ui.obLive.parts_state) || ({}) })
    p.installPart.connect(function (id) { ui.toClient({ cmd: "parts_install", id: String(id) }) })
    p.refreshParts.connect(function () { ui.toClient({ cmd: "parts_state" }) })
    ui.toClient({ cmd: "parts_state" })
}
