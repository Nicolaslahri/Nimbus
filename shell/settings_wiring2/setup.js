// Settings > Setup wiring (SetupPage.qml), for both hosts. Used as:
//   import "settings_wiring2/setup.js" as WSetup ... else if (id === "setup") WSetup.attach(ui, p, Qt)
//
// Host data: ui.obLive.onboarding (the daemon's `onboarding` event; bar.qml also has ui.ob, used when obLive has none yet).
// Host function: ui.openWizard(step)   "" = the full wizard where it was left, "all" = every step again, a step id = that screen only.
//   (bar.qml has it already; shell.qml gets a small one, see the integration notes.)
// Commands out: {cmd:"onboarding"} on attach, setup_fix {id}, and the fix verbs below. Same mapping as windows/bar.py fix_command().

function _ob(ui) { var l = (ui && ui.obLive) || ({}); return l.onboarding || (ui && ui.ob) || ({}) }
function _brain(ob) {
    var a = ob && ob.steps ? ob.steps : []
    for (var i = 0; i < a.length; i++) if (a[i].id === "brain") return a[i]
    return ({})
}
function _first(ob) { var b = _brain(ob); return b.via && b.via.length ? b.via[0] : "" }

// "verb" or "verb:argument" (OnboardingWizard/Copy.qml fixCommand) as a daemon message, or null when it needs no message.
function fixMessage(cmd) {
    var s = String(cmd || ""), i = s.indexOf(":")
    var verb = i < 0 ? s : s.substring(0, i), arg = i < 0 ? "" : s.substring(i + 1)
    if ((verb === "setup_fix" || verb === "perm_open_settings" || verb === "rescan") && arg) {
        var m = { cmd: verb }
        if (verb === "rescan") m.ids = [arg]; else m.id = arg
        return m
    }
    if (verb === "tts_set") return { cmd: "tts_set", mode: arg || "off" }
    if (verb === "signin" || verb === "local_scan" || verb === "pair_rotate") return { cmd: verb }
    if (verb === "restart_daemon") return { cmd: "quit", restart: true }     // the host restarts the daemon when it exits
    return null
}

function attach(ui, p, Qt) {
    p.ob = Qt.binding(function () { return _ob(ui) })
    p.osName = (Qt.platform && Qt.platform.os === "windows") ? "windows" : "linux"
    p.providerName = Qt.binding(function () {
        var f = _first(_ob(ui))
        return f === "claude" ? "Claude" : f === "key" ? "your API provider" : f === "server" ? "your model server" : ""
    })
    p.localOnly = Qt.binding(function () { return _first(_ob(ui)) === "local" })

    p.setupFix.connect(function (id) { ui.toClient({ cmd: "setup_fix", id: id }) })
    p.openWizard.connect(function (step, mode) { ui.openWizard(mode === "full" ? "all" : step) })
    p.runFullSetup.connect(function () { ui.openWizard("all") })
    p.command.connect(function (cmd) {
        var s = String(cmd || ""), i = s.indexOf(":")
        var verb = i < 0 ? s : s.substring(0, i), arg = i < 0 ? "" : s.substring(i + 1)
        if (verb === "open_url") { if (/^https?:\/\//.test(arg)) Qt.openUrlExternally(arg) }
        else if (verb === "wizard" && arg) ui.openWizard(arg)
        else { var m = fixMessage(s); if (m) ui.toClient(m) }
    })
    ui.toClient({ cmd: "onboarding" })
}
