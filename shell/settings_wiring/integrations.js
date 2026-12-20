// Wiring for shell/ui/IntegrationsPage.qml (MCP servers, REST connectors).
// Use:  import "settings_wiring/integrations.js" as WIntegrations   ...   WIntegrations.attach(ui, p, Qt)
// Host (`ui`) properties read: mcp, mcpMsg, apis, apiMsg, and apiEvent when the host has it (see the lead notes).
// Services (Home Assistant, Jellyfin, Plex): ui.services / ui.serviceEvent in, service_set / service_test / service_remove out.
function attach(ui, p, Qt) {
    var lastApi = ""     // name of the last connector command, used only by the apiMsg fallback below

    function send(o) { ui.toClient(o) }
    function resetMcpMsg() { if (ui.mcpMsg !== undefined) ui.mcpMsg = "" }   // so an identical answer fires again

    // ---- in
    p.mcpServers = Qt.binding(function () { return ui.mcp || [] })
    p.apis = Qt.binding(function () { return ui.apis || [] })
    p.mcpMessage = Qt.binding(function () { return ui.mcpMsg || "" })
    if (ui.apiEvent !== undefined)
        p.apiEvent = Qt.binding(function () { return ui.apiEvent || ({}) })
    else   // host keeps only the text: no ok flag and the same text twice is silent, so add `apiEvent` to the host
        p.apiEvent = Qt.binding(function () {
            var m = ui.apiMsg || ""
            return m === "" ? ({}) : ({ ok: !/did not|could not|fail|error|not found|no such|unknown|invalid|refused/i.test(m), message: m, name: lastApi })
        })

    // ---- out: MCP
    p.mcp.connect(function (op, payload) {
        payload = payload || ({})
        resetMcpMsg()
        if (op === "add") send({ cmd: "mcp", action: "add", spec: payload })
        else send(Object.assign({}, payload, { cmd: "mcp", action: op }))
    })

    // ---- out: REST connectors
    p.apiAdd.connect(function (payload) { lastApi = String(payload && payload.name || ""); send(Object.assign({}, payload, { cmd: "api_add" })) })
    p.apiRemove.connect(function (name) { lastApi = name; send({ cmd: "api_remove", name: name }) })
    p.apiSecret.connect(function (name, auth, secret) { lastApi = name; send({ cmd: "api_secret", name: name, auth: auth, secret: secret || ({}) }) })
    p.apiTest.connect(function (name) { lastApi = name; send({ cmd: "api_test", name: name }) })
    p.refresh.connect(function () { send({ cmd: "mcp", action: "list" }); send({ cmd: "apis" }); send({ cmd: "services" }) })

    // ---- services: Home Assistant, Jellyfin, Plex (the token goes out once and is never read back)
    if (ui.services !== undefined) p.services = Qt.binding(function () { return ui.services || [] })
    if (ui.serviceEvent !== undefined) p.serviceEvent = Qt.binding(function () { return ui.serviceEvent || ({}) })
    p.serviceSet.connect(function (id, patch) { send({ cmd: "service_set", id: id, patch: patch || ({}) }) })
    p.serviceTest.connect(function (id) { send({ cmd: "service_test", id: id }) })
    p.serviceRemove.connect(function (id) { send({ cmd: "service_remove", id: id }) })

    // ---- browser extension pairing (local only: the daemon refuses bridge_pair / bridge_forget from a phone, MCP or API caller)
    p.bridgeConnected = Qt.binding(function () { return ui.bridgeUp === true })
    p.pairCode = Qt.binding(function () { return ui.bridgePair && ui.bridgePair.code ? String(ui.bridgePair.code) : "" })
    p.pairTtl = Qt.binding(function () { return ui.bridgePair && ui.bridgePair.ttl_s ? Number(ui.bridgePair.ttl_s) : 0 })
    p.pairRequested.connect(function () { send({ cmd: "bridge_pair" }) })
    p.pairForget.connect(function () { if (ui.bridgePair !== undefined) ui.bridgePair = null; send({ cmd: "bridge_forget" }) })
    p.copyText.connect(function (t) { if (typeof ui.copyText === "function") ui.copyText(t) })

    // ---- fresh data on attach
    send({ cmd: "mcp", action: "list" })
    send({ cmd: "apis" })
    send({ cmd: "services" })
}
