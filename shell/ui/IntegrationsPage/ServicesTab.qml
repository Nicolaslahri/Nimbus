import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Home Assistant, Jellyfin, Plex. In: services [{id,name,kind,url,status,has_secret,detail}], results {id:{ok,message}}
// Not-yet-set-up services are always listed so the user can find them.
Item {
    id: root
    property var services: []
    property var results: ({})
    property bool loading: false
    property string loadError: ""
    property var openIds: []
    property var busyNames: []
    signal save(string id, var patch)         // {url, secret?} -> serviceSet
    signal test(string id)
    signal removeRequested(string id)
    signal toggleOpen(string id)
    signal dismissResult(string id)
    signal retry()
    readonly property var catalogue: [
        { id: "homeassistant", name: "Home Assistant", icon: "home", tokenLabel: qsTr("Long-lived access token"), urlHint: "http://homeassistant.local:8123",
          help: qsTr("Control lights, switches and scenes. Create the token in your Home Assistant profile.") },
        { id: "jellyfin", name: "Jellyfin", icon: "movie", tokenLabel: qsTr("API key"), urlHint: "http://192.168.0.62:8096",
          help: qsTr("Search and play from your library. Create the key under Dashboard, API keys.") },
        { id: "plex", name: "Plex", icon: "movie", tokenLabel: qsTr("Plex token"), urlHint: "http://192.168.0.62:32400",
          help: qsTr("Search and play from your Plex server.") }
    ]
    readonly property var merged: {
        var out = []
        for (var i = 0; i < catalogue.length; i++) {
            var c = catalogue[i], have = null
            for (var j = 0; j < services.length; j++) if ((services[j].id || services[j].kind) === c.id) have = services[j]
            var m = { id: c.id, name: c.name, icon: c.icon, tokenLabel: c.tokenLabel, urlHint: c.urlHint, help: c.help,
                      url: "", status: "idle", has_secret: false, detail: "", configured: false }
            if (have) { for (var k in have) m[k] = have[k]; m.configured = true }
            out.push(m)
        }
        return out
    }
    function _status(s) {
        if (busyNames.indexOf(s.id) >= 0) return "testing"
        if (!s.configured) return "idle"
        if (s.status && s.status !== "idle") return s.status
        return s.has_secret ? "idle" : "needs_secret"
    }

    TabScroll {
        id: scroll
        anchors.fill: parent
        Banner { visible: root.loadError !== ""; Layout.fillWidth: true; severity: "danger"; title: qsTr("Could not load services")
            text: root.loadError; actionText: qsTr("Retry"); onAction: root.retry() }
        SkeletonRows { visible: root.loading; rows: 3; Layout.fillWidth: true }
        Repeater {
            model: root.loading ? [] : root.merged
            IntegrationCard {
                id: card
                required property var modelData
                required property int index
                Layout.fillWidth: true
                readonly property var s: modelData
                readonly property var res: root.results[s.id]
                title: s.name
                subtitle: s.configured && s.url ? s.url : s.help
                icon: s.icon
                status: root._status(s)
                statusText: !s.configured ? qsTr("Not set up") : ""
                errorText: status === "error" && !res ? (s.detail || "") : ""
                expanded: root.openIds.indexOf("svc:" + s.id) >= 0
                pos: index; count: root.merged.length
                onToggleExpanded: root.toggleOpen("svc:" + s.id)

                Label { Layout.fillWidth: true; text: card.s.help; dim: true; role: "caption" }
                Banner {
                    visible: !!card.res; Layout.fillWidth: true; dismissible: true
                    severity: card.res && card.res.ok ? "success" : "danger"
                    title: card.res ? (card.res.ok ? qsTr("Connected") : qsTr("Could not connect")) : ""
                    text: card.res ? (card.res.message || "") : ""
                    onDismissed: root.dismissResult(card.s.id)
                }
                TextField { id: url; Layout.fillWidth: true; label: qsTr("Server address"); text: card.s.url || ""; placeholder: card.s.urlHint
                    onAccepted: root.save(card.s.id, { url: text.trim() }) }
                TextField { id: tok; Layout.fillWidth: true; label: card.s.tokenLabel; secret: true; stored: !!card.s.has_secret
                    help: card.s.has_secret ? "" : qsTr("Write-only. Nimbus stores it privately and never shows it again.")
                    onRemoveRequested: root.save(card.s.id, { clear_secret: true }) }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Button { text: card.s.configured ? qsTr("Save") : qsTr("Connect"); variant: "primary"
                        enabled: /^https?:\/\/\S+$/.test(url.text.trim()); reason: qsTr("Enter the server address first")
                        onClicked: { var p = { url: url.text.trim() }; if (tok.text !== "") p.secret = tok.text; root.save(card.s.id, p); tok.text = "" } }
                    Button { text: qsTr("Test"); iconName: "sync"; visible: card.s.configured; busy: card.status === "testing"
                        onClicked: root.test(card.s.id) }
                    Item { Layout.fillWidth: true }
                    Button { visible: card.s.configured; text: qsTr("Disconnect"); iconName: "delete"; variant: "danger"; onClicked: root.removeRequested(card.s.id) }
                }
            }
        }
    }
}
