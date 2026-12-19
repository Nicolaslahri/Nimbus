import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// REST connectors. In: apis [{name|id,title,base_url,auth,has_secret,ops,writes,status}], results {name:{ok,message}}
Item {
    id: root
    property var apis: []
    property var results: ({})
    property bool loading: false
    property string loadError: ""
    property var openIds: []
    property var busyNames: []                // names with a test in flight
    signal addRequested()
    signal test(string name)
    signal secret(string name, var auth, var secret)
    signal removeSecret(string name)
    signal removeRequested(string name)
    signal toggleOpen(string id)
    signal dismissResult(string name)
    signal retry()
    readonly property var authNames: ({ "none": qsTr("No sign-in"), "api_key": qsTr("API key"), "bearer": qsTr("Bearer token"),
        "basic": qsTr("Username and password"), "oauth_cc": qsTr("OAuth client credentials"), "form": qsTr("Login form") })
    function _id(a) { return a.name || a.id }
    function _status(a) {
        if (busyNames.indexOf(_id(a)) >= 0) return "testing"
        var r = results[_id(a)]
        if (a.status) return a.status
        if (a.auth && a.auth !== "none" && !a.has_secret) return "needs_secret"
        if (r) return r.ok ? "ok" : "error"
        return "idle"
    }

    TabScroll {
        id: scroll
        anchors.fill: parent
        visible: !(root.apis.length === 0 && !root.loading && root.loadError === "")
        Banner { visible: root.loadError !== ""; Layout.fillWidth: true; severity: "danger"; title: qsTr("Could not load connectors")
            text: root.loadError; actionText: qsTr("Retry"); onAction: root.retry() }
        Label { visible: !root.loading && root.apis.length > 0; Layout.fillWidth: true; dim: true; role: "caption"
            text: qsTr("Nimbus can call these web APIs when you ask. Operations that change data always ask first.") }
        SkeletonRows { visible: root.loading; Layout.fillWidth: true }
        Repeater {
            model: root.loading ? [] : root.apis
            IntegrationCard {
                id: card
                required property var modelData
                required property int index
                Layout.fillWidth: true
                readonly property var a: modelData
                readonly property string aid: root._id(a)
                readonly property var res: root.results[aid]
                title: a.title || aid
                subtitle: (a.base_url || "") + (a.base_url ? "  ·  " : "") + (root.authNames[a.auth || "none"] || a.auth)
                icon: "language"
                status: root._status(a)
                errorText: status === "error" && !res ? (a.error || "") : ""
                expanded: root.openIds.indexOf("api:" + aid) >= 0
                pos: index; count: root.apis.length
                onToggleExpanded: root.toggleOpen("api:" + aid)
                headerExtras: [
                    Badge { visible: (card.a.writes || 0) > 0; text: qsTr("%1 can change data").arg(card.a.writes || 0); tone: "warning"; icon: "edit" },
                    Badge { visible: (card.a.ops || 0) > 0; text: card.a.ops === 1 ? qsTr("1 operation") : qsTr("%1 operations").arg(card.a.ops || 0) }
                ]

                Banner {
                    visible: !!card.res; Layout.fillWidth: true; dismissible: true
                    severity: card.res && card.res.ok ? "success" : "danger"
                    title: card.res ? (card.res.ok ? qsTr("Test passed") : qsTr("Test failed")) : ""
                    text: card.res ? (card.res.message || "") : ""
                    onDismissed: root.dismissResult(card.aid)
                }
                CredentialFields {
                    id: creds
                    Layout.fillWidth: true
                    authType: card.a.auth || "none"
                    stored: !!card.a.has_secret
                    onRemoveRequested: root.removeSecret(card.aid)
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Button { text: qsTr("Test"); iconName: "sync"; busy: card.status === "testing"; enabled: card.status !== "testing"
                        onClicked: root.test(card.aid) }
                    Button { visible: creds.needsSecret && (!card.a.has_secret || creds.replacing); text: qsTr("Save credentials"); variant: "primary"
                        enabled: creds.complete; reason: qsTr("Fill in every credential field"); onClicked: { root.secret(card.aid, creds.auth(), creds.secret()); creds.clear() } }
                    Item { Layout.fillWidth: true }
                    Button { text: qsTr("Remove"); iconName: "delete"; variant: "danger"; onClicked: root.removeRequested(card.aid) }
                }
            }
        }
    }

    EmptyState {
        visible: !scroll.visible
        anchors.centerIn: parent; anchors.verticalCenterOffset: -40; width: Math.min(360, parent.width - 48)
        icon: "language"; title: qsTr("No REST connectors yet")
        help: qsTr("Give Nimbus an OpenAPI spec and it can use that web service for you.")
        actionText: qsTr("Add a connector"); onAction: root.addRequested()
    }
}
