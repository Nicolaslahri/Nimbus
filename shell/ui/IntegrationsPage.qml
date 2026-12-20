import QtQuick
import QtQuick.Layouts
import "c"
import "IntegrationsPage"

// Settings > Integrations: MCP servers, REST connectors, services (Home Assistant, Jellyfin, Plex).
// Data in: bind from the daemon events `mcp`, `api`, `apis`. Data out: signals, one per command.
//   mcpServers  <- event mcp   {servers, msg}      mcpMessage <- event mcp .msg
//   apis        <- event apis  [...]                apiEvent   <- event api  {ok,message,name}
//   mcp(op,payload)  ops: add remove toggle test import tool tools_all
//   apiAdd(payload)  apiRemove(name)  apiSecret(name,auth,secret)  apiTest(name)
// Accessible tree: Page (Pane) > Heading, PageTabList, [Button cards > controls]; modal Dialog traps focus.
FocusScope {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})

    // ---- data in
    property var mcpServers: fx.mcpServers || []
    property var apis: fx.apis || []
    property var services: fx.services || []
    property bool loading: fx.loading === true
    property bool embedded: false                         // inside the Settings window: no own title, no outer margin
    property bool fillHeight: true                        // list scrolls inside the page: use the whole window height
    readonly property int pad: embedded ? 0 : Theme.pagePad
    property string loadError: fx.loadError || ""
    property string mcpMessage: fx.mcpMessage || ""
    property var apiEvent: fx.apiEvent || ({})            // {ok,message,name}
    property var serviceEvent: fx.serviceEvent || ({})    // {ok,message,id}
    property string tab: fx.tab || "mcp"                  // mcp | rest | services | browser
    property bool bridgeConnected: fx.bridgeConnected === true   // the browser extension is paired and connected
    property string pairCode: fx.pairCode || ""           // from the daemon event bridge_pair {code, ttl_s}
    property int pairTtl: fx.pairTtl || 0
    property bool pairForgotten: fx.pairForgotten === true
    property string view: fx.view || "list"              // list | addMcp | addApi
    // ---- data out
    signal mcp(string op, var payload)
    signal apiAdd(var payload)
    signal apiRemove(string name)
    signal apiSecret(string name, var auth, var secret)
    signal apiTest(string name)
    signal serviceSet(string id, var patch)
    signal serviceTest(string id)
    signal serviceRemove(string id)
    signal refresh()
    signal pairRequested()                                 // -> daemon bridge_pair (local only)
    signal pairForget()                                    // -> daemon bridge_forget (local only)
    signal copyText(string text)

    implicitWidth: 760
    implicitHeight: 640
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Integrations")

    // ---- local state
    property var openIds: fx.open || []
    property var apiResults: ({})
    property var svcResults: ({})
    property var busyApis: []
    property var busyServices: []
    property bool formBusy: false
    property string formError: fx.formError || ""
    property var pendingRemove: ({ kind: "", id: "" })

    function _toggleOpen(id) {
        var o = openIds.slice(), i = o.indexOf(id)
        if (i >= 0) o.splice(i, 1); else o.push(id)
        openIds = o
    }
    function _open(id) { if (openIds.indexOf(id) < 0) openIds = openIds.concat([id]) }
    function _without(list, v) { return list.filter(function (x) { return x !== v }) }
    function _set(map, k, v) { var m = Object.assign({}, map); if (v === undefined) delete m[k]; else m[k] = v; return m }
    function showList() { view = "list"; formBusy = false; formError = "" }
    function names(list, key) { return list.map(function (x) { return String(x[key] || x.id || x.name).toLowerCase() }) }
    readonly property var mcpMsgInfo: {
        var t = mcpMessage
        return t === "" ? ({}) : ({ text: t, severity: /did not|No server|Could not|not start|fail|error/i.test(t) ? "warning" : "success" })
    }
    readonly property var tabsModel: [
        mcpServers.length > 0 ? { id: "mcp", label: qsTr("MCP servers"), badge: String(mcpServers.length) } : { id: "mcp", label: qsTr("MCP servers") },
        apis.length > 0 ? { id: "rest", label: qsTr("REST connectors"), badge: String(apis.length) } : { id: "rest", label: qsTr("REST connectors") },
        { id: "services", label: qsTr("Services") },
        { id: "browser", label: qsTr("Browser") }
    ]

    onMcpMessageChanged: {
        if (mcpMessage === "") return
        ann.announce(mcpMessage, false)
        if (view === "addMcp" && formBusy) {
            formBusy = false
            if (/^Added/.test(mcpMessage)) showList(); else formError = mcpMessage
        }
    }
    onApiEventChanged: {
        var e = apiEvent
        if (!e || !e.name && !e.message) return
        ann.announce(e.message || (e.ok ? qsTr("Done") : qsTr("Failed")), e.ok === false)
        busyApis = _without(busyApis, e.name)
        if (view === "addApi" && formBusy) {
            formBusy = false
            if (e.ok) { showList(); tab = "rest"; _open("api:" + e.name) } else formError = e.message || qsTr("That did not work.")
            return
        }
        if (e.name) { apiResults = _set(apiResults, e.name, { ok: e.ok, message: e.message }); _open("api:" + e.name) }
    }
    onServiceEventChanged: {
        var e = serviceEvent
        if (!e || !e.id) return
        ann.announce(e.message || (e.ok ? qsTr("Connected") : qsTr("Could not connect")), e.ok === false)
        busyServices = _without(busyServices, e.id)
        svcResults = _set(svcResults, e.id, { ok: e.ok, message: e.message })
        _open("svc:" + e.id)
    }
    Component.onCompleted: {
        var r = fx.apiResults || {}; var s = fx.svcResults || {}
        apiResults = r; svcResults = s
    }

    Announcer { id: ann }

    Keys.onEscapePressed: function (e) { if (view !== "list") { showList(); e.accepted = true } else e.accepted = false }
    Shortcut { sequence: "Ctrl+N"; enabled: root.view === "list" && (root.tab === "mcp" || root.tab === "rest"); onActivated: root.view = root.tab === "mcp" ? "addMcp" : "addApi" }

    Item {
        id: content
        anchors.horizontalCenter: parent.horizontalCenter
        width: Math.min(parent.width - 2 * root.pad, 820)
        height: parent.height
        ColumnLayout {
            anchors.fill: parent
            anchors.topMargin: root.pad; anchors.bottomMargin: root.embedded ? 0 : Theme.sp.lg
            spacing: Theme.sp.lg

            // ---------- list header
            SectionHeader {
                visible: root.view === "list"
                Layout.fillWidth: true
                Layout.minimumHeight: Theme.hit          // same height on every tab, with or without the add button
                title: root.embedded ? "" : qsTr("Integrations")
                description: qsTr("Connect tools and services Nimbus can use for you.")
                Button {
                    visible: root.tab === "mcp" || root.tab === "rest"
                    text: root.tab === "mcp" ? qsTr("Add server") : qsTr("Add connector")
                    iconName: "add"; variant: "primary"
                    onClicked: root.view = root.tab === "mcp" ? "addMcp" : "addApi"
                }
            }
            Tabs {
                visible: root.view === "list"
                Layout.fillWidth: true
                tabs: root.tabsModel
                current: root.tab
                onChanged: function (id) { root.tab = id }
            }

            // ---------- list body
            StackLayout {
                visible: root.view === "list"
                Layout.fillWidth: true; Layout.fillHeight: true
                currentIndex: root.tab === "mcp" ? 0 : root.tab === "rest" ? 1 : root.tab === "services" ? 2 : 3
                McpTab {
                    servers: root.mcpServers; loading: root.loading; loadError: root.loadError; message: root.mcpMsgInfo; openIds: root.openIds
                    onAddRequested: root.view = "addMcp"
                    onOp: function (op, payload) { root.mcp(op, payload) }
                    onRemoveRequested: function (name) { root.pendingRemove = { kind: "mcp", id: name }; confirm.open() }
                    onToggleOpen: function (id) { root._toggleOpen(id) }
                    onRetry: root.refresh()
                    onDismissMessage: root.mcpMessage = ""
                }
                RestTab {
                    apis: root.apis; loading: root.loading; loadError: root.loadError; openIds: root.openIds; results: root.apiResults; busyNames: root.busyApis
                    onAddRequested: root.view = "addApi"
                    onTest: function (n) { root.busyApis = root.busyApis.concat([n]); root.apiResults = root._set(root.apiResults, n); root.apiTest(n) }
                    onSecret: function (n, a, s) { root.apiSecret(n, a, s) }
                    onRemoveSecret: function (n) { root.apiSecret(n, null, {}) }
                    onRemoveRequested: function (n) { root.pendingRemove = { kind: "api", id: n }; confirm.open() }
                    onToggleOpen: function (id) { root._toggleOpen(id) }
                    onDismissResult: function (n) { root.apiResults = root._set(root.apiResults, n) }
                    onRetry: root.refresh()
                }
                ServicesTab {
                    services: root.services; loading: root.loading; loadError: root.loadError; openIds: root.openIds; results: root.svcResults; busyNames: root.busyServices
                    onSave: function (id, patch) { root.serviceSet(id, patch) }
                    onTest: function (id) { root.busyServices = root.busyServices.concat([id]); root.svcResults = root._set(root.svcResults, id); root.serviceTest(id) }
                    onRemoveRequested: function (id) { root.pendingRemove = { kind: "svc", id: id }; confirm.open() }
                    onToggleOpen: function (id) { root._toggleOpen(id) }
                    onDismissResult: function (id) { root.svcResults = root._set(root.svcResults, id) }
                    onRetry: root.refresh()
                }
                BrowserTab {
                    connected: root.bridgeConnected; pairCode: root.pairCode; ttl: root.pairTtl; forgotten: root.pairForgotten
                    onPairRequested: root.pairRequested()
                    onForgetRequested: root.pairForget()
                    onCopyRequested: function (t) { root.copyText(t) }
                }
            }

            // ---------- add sub-pages
            RowLayout {
                visible: root.view !== "list"
                Layout.fillWidth: true; spacing: 8
                IconButton { iconName: "arrow_back"; tip: qsTr("Back to integrations"); onClicked: root.showList() }
                Label { Layout.fillWidth: true; role: "title"; Accessible.role: Accessible.Heading
                    text: root.view === "addMcp" ? qsTr("Add an MCP server") : qsTr("Add a REST connector") }
            }
            TabScroll {
                visible: root.view !== "list"
                Layout.fillWidth: true; Layout.fillHeight: true
                Loader {
                    Layout.fillWidth: true
                    active: root.view === "addMcp"
                    visible: active
                    sourceComponent: McpForm {
                        existingNames: root.names(root.mcpServers, "name")
                        error: root.formError; busy: root.formBusy
                        onCancel: root.showList()
                        onSubmit: function (p) { root.formError = ""; root.formBusy = true; root.mcp("add", p) }
                        Component.onCompleted: focusFirst()
                    }
                }
                Loader {
                    Layout.fillWidth: true
                    active: root.view === "addApi"
                    visible: active
                    sourceComponent: ApiForm {
                        existingNames: root.names(root.apis, "name")
                        error: root.formError; busy: root.formBusy
                        onCancel: root.showList()
                        onSubmit: function (p) { root.formError = ""; root.formBusy = true; root.apiAdd(p) }
                        Component.onCompleted: focusFirst()
                    }
                }
            }
        }
    }

    Dialog {
        id: confirm
        readonly property bool isSvc: root.pendingRemove.kind === "svc"
        title: isSvc ? qsTr("Disconnect %1?").arg(root.pendingRemove.id) : qsTr("Remove %1?").arg(root.pendingRemove.id)
        body: root.pendingRemove.kind === "mcp" ? qsTr("Its tools disappear from Nimbus. Saved secrets for this server are deleted.")
            : isSvc ? qsTr("Nimbus forgets the address and the saved token. You can set it up again later.")
            : qsTr("Nimbus can no longer call this API. Saved credentials are deleted.")
        confirmText: isSvc ? qsTr("Disconnect") : qsTr("Remove")
        destructive: true
        onAccepted: {
            var p = root.pendingRemove
            if (p.kind === "mcp") root.mcp("remove", { name: p.id })
            else if (p.kind === "api") { root.apiRemove(p.id); root.openIds = root._without(root.openIds, "api:" + p.id) }
            else root.serviceRemove(p.id)
        }
    }
}
