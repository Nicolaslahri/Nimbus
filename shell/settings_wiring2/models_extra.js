// Settings > Models and keys: the pieces SettingsAppBody's own "models" wiring does not cover. Call it right after that wiring:
//   import "settings_wiring2/models_extra.js" as WModelsExtra
//   ... else if (id === "models") { <existing wiring>; WModelsExtra.attach(ui, p, Qt) }
//
// Host data (both hosts): ui.obLive.provider and ui.obLive.fast_model = last payload of the daemon events "provider" and
//   "fast_model" (the onboarding Router's `live` map; both names must be in Router.known). ui.keyMsg / ui.connectMsg are kept
//   for the add-key and add-server messages the existing wiring shows.
// Commands out: {cmd:"provider_test", provider}, {cmd:"provider_detect"}, {cmd:"fast_model", model?, routing?} and the one
//   {cmd:"fast_model", query:true} on attach. The daemon answers with "provider" (test/detect result) and "fast_model".
// Secrets: keys never pass through here. A test result is copied field by field (action, provider, ok, message, local).

var GUARD_MS = 30000   // a test or search that never answers is shown as finished after this long

function providerResult(d) {
    if (!d) return null
    var act = d.action || "test", msg = ""
    if (act === "detect") {
        var loc = d.local || []
        msg = loc.length ? qsTr("On this PC: ") + loc.map(function (x) { return (x.name || "server") + " (" + ((x.models || []).length) + ")" }).join(", ")
                         : qsTr("No local model servers found. Start Ollama or LM Studio, then try again.")
    } else if (act === "test") {
        msg = d.ok ? qsTr("%1 works: %2 answered in %3 ms").arg(d.name || qsTr("Provider")).arg(d.model || "").arg(d.ms || 0) : (d.error || qsTr("The test failed."))
    } else {
        msg = d.ok ? qsTr("Added %1: %2 now in the list").arg(d.name || "").arg(Number(d.models) === 1 ? qsTr("1 model") : qsTr("%1 models").arg(Number(d.models) || 0)) : (d.error || qsTr("Could not add the provider."))
    }
    return { action: act, provider: d.provider || "", ok: d.ok === true, message: msg, local: act === "detect" ? (d.local || []) : undefined }
}

function attach(ui, p, Qt) {
    var live = function () { return (ui && ui.obLive) || ({}) }
    var send = function (m) { ui.toClient(m) }
    var fm = function () { return live().fast_model || null }
    var st = { latest: "" }

    // ---- fast model ----
    p.fastModel = Qt.binding(function () { var f = fm(); return f && f.model ? String(f.model) : "" })
    p.routingOn = Qt.binding(function () { var f = fm(); return !!(f && f.model && f.routing !== false) })
    p.fast_model.connect(function (id, on) {
        if (on === true) send({ cmd: "fast_model", model: String(id || ""), routing: true })
        else send({ cmd: "fast_model", routing: false })     // switched off: the choice is remembered
    })
    send({ cmd: "fast_model", query: true })

    // ---- test / find local ----
    var obs = Qt.createQmlObject('import QtQuick; QtObject { property var prov: null; property string km: ""; property string cm: ""; property int tick: 0 }', p)
    var guard = Qt.createQmlObject('import QtQuick; Timer { repeat: false }', p)
    guard.interval = GUARD_MS
    guard.triggered.connect(function () { p.testingId = ""; p.detecting = false })
    var compose = function () {
        obs.tick
        if (st.latest === "prov") return providerResult(obs.prov)
        if (st.latest === "key" && obs.km !== "")
            return { action: "add", provider: "", ok: !/^(Could|Not|Invalid|No )/.test(obs.km) && obs.km.indexOf("rror") < 0, message: obs.km }
        if (st.latest === "conn" && obs.cm !== "")
            return { action: "add", provider: "", ok: obs.cm.startsWith("Added"), message: obs.cm }
        return null
    }
    var rebind = function () { obs.tick++; p.result = Qt.binding(compose) }   // a dismissed banner unbinds `result`: bind it again
    obs.prov = Qt.binding(function () { return live().provider || null })
    obs.km = Qt.binding(function () { return ui.keyMsg || "" })
    obs.cm = Qt.binding(function () { return ui.connectMsg || "" })
    obs.provChanged.connect(function () {
        st.latest = "prov"
        var a = obs.prov && obs.prov.action
        if (a === "test" || !a) p.testingId = ""
        if (a === "detect") p.detecting = false
        guard.stop()
        rebind()
    })
    obs.kmChanged.connect(function () { if (obs.km !== "") st.latest = "key"; rebind() })
    obs.cmChanged.connect(function () { if (obs.cm !== "") st.latest = "conn"; rebind() })
    p.result = Qt.binding(compose)

    p.test.connect(function (id) {
        if (!id) return
        p.testingId = String(id)
        guard.restart()
        send({ cmd: "provider_test", provider: String(id) })
    })
    p.provider_detect.connect(function () {
        p.detecting = true
        guard.restart()
        send({ cmd: "provider_detect" })
    })
}
