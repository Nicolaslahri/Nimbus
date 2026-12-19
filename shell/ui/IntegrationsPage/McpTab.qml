import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// MCP servers. In: servers [{name,transport|type,what,enabled,status|state,error,secrets[],tools: [{name,description,enabled,read_only}] | count}]
Item {
    id: root
    property var servers: []
    property bool loading: false
    property string loadError: ""
    property var message: ({})               // {text, severity} from the last mcp event
    property var openIds: []
    signal addRequested()
    signal op(string op, var payload)         // -> mcp(op, payload)
    signal removeRequested(string name)
    signal toggleOpen(string id)
    signal retry()
    signal dismissMessage()
    function _toolCount(s) { return typeof s.tools === "number" ? s.tools : (s.tools ? s.tools.length : 0) }
    function _status(s) { return s.enabled === false ? "off" : (s.status || s.state || "idle") }
    function _transport(s) { return (s.transport || s.type) === "http" ? qsTr("Web address") : qsTr("Program") }

    TabScroll {
        id: scroll
        anchors.fill: parent
        visible: !(root.servers.length === 0 && !root.loading && root.loadError === "")
        Banner { visible: root.loadError !== ""; Layout.fillWidth: true; severity: "danger"; title: qsTr("Could not load MCP servers")
            text: root.loadError; actionText: qsTr("Retry"); onAction: root.retry() }
        Banner { visible: !!root.message.text; Layout.fillWidth: true; severity: root.message.severity || "info"; title: root.message.text || ""
            dismissible: true; onDismissed: root.dismissMessage() }
        RowLayout {
            visible: !root.loading && root.servers.length > 0
            Layout.fillWidth: true
            Label { Layout.fillWidth: true; dim: true; role: "caption"; text: qsTr("Nimbus can use every tool below. Switch one off to hide it.") }
            Button { text: qsTr("Import from Claude"); iconName: "download"; variant: "subtle"; onClicked: root.op("import", {}) }
        }
        SkeletonRows { visible: root.loading; Layout.fillWidth: true }
        Repeater {
            model: root.loading ? [] : root.servers
            IntegrationCard {
                id: card
                required property var modelData
                required property int index
                Layout.fillWidth: true
                readonly property var s: modelData
                readonly property var toolList: typeof s.tools === "number" || !s.tools ? [] : s.tools
                readonly property int nTools: root._toolCount(s)
                title: s.name
                subtitle: root._transport(s) + "  ·  " + (s.what || "")
                icon: (s.transport || s.type) === "http" ? "language" : "terminal"
                status: root._status(s)
                errorText: s.enabled === false ? "" : (s.error || "")
                expanded: root.openIds.indexOf("mcp:" + s.name) >= 0
                pos: index; count: root.servers.length
                onToggleExpanded: root.toggleOpen("mcp:" + s.name)
                headerExtras: [ Badge { visible: card.nTools > 0; text: card.nTools === 1 ? qsTr("1 tool") : qsTr("%1 tools").arg(card.nTools); icon: "extension" } ]
                trailing: [ Toggle { implicitWidth: 40; checked: card.s.enabled !== false; Accessible.name: qsTr("Enable %1").arg(card.s.name)
                    onToggled: root.op("toggle", { name: card.s.name, on: checked }) } ]

                Label { visible: (card.s.secrets || []).length > 0; Layout.fillWidth: true; role: "caption"; dim: true
                    text: qsTr("Secrets kept privately: %1").arg((card.s.secrets || []).join(", ")) }

                // tools
                RowLayout {
                    visible: card.toolList.length > 1
                    Layout.fillWidth: true
                    Label { Layout.fillWidth: true; text: qsTr("Tools"); role: "bodyStrong" }
                    Button { text: qsTr("Enable all"); variant: "subtle"; onClicked: root.op("tools_all", { name: card.s.name, on: true }) }
                    Button { text: qsTr("Disable all"); variant: "subtle"; onClicked: root.op("tools_all", { name: card.s.name, on: false }) }
                }
                Repeater {
                    model: card.toolList
                    ColumnLayout {
                        id: trow
                        required property var modelData
                        readonly property bool compact: scroll.width < 560      // narrow window: the description wraps under the name
                        Layout.fillWidth: true; spacing: 2
                        RowLayout {
                            Layout.fillWidth: true; spacing: 12
                            Toggle { checked: trow.modelData.enabled !== false; label: trow.modelData.name
                                Layout.fillWidth: trow.compact
                                Layout.preferredWidth: trow.compact ? -1 : 230; Layout.minimumWidth: trow.compact ? 120 : 230
                                Accessible.description: trow.modelData.description || ""
                                onToggled: root.op("tool", { name: card.s.name, tool: trow.modelData.name, on: checked }) }
                            Label { visible: !trow.compact; Layout.fillWidth: true; text: trow.modelData.description || ""; role: "caption"; dim: true
                                wrapMode: Text.NoWrap; elide: Text.ElideRight }
                            Badge { text: trow.modelData.read_only ? qsTr("Read only") : qsTr("Can change things")
                                tone: trow.modelData.read_only ? "neutral" : "warning"; icon: trow.modelData.read_only ? "visibility" : "edit" }
                        }
                        Label { visible: trow.compact && text !== ""; Layout.fillWidth: true; Layout.leftMargin: 52
                            text: trow.modelData.description || ""; role: "caption"; dim: true; wrapMode: Text.WordWrap }
                    }
                }
                Label { visible: card.toolList.length === 0 && card.nTools > 0; Layout.fillWidth: true; dim: true; role: "caption"
                    text: (card.nTools === 1 ? qsTr("1 tool") : qsTr("%1 tools").arg(card.nTools)) + qsTr(" available. Run Test to refresh the list.") }
                Label { visible: card.toolList.length === 0 && card.nTools === 0 && card.status === "ready"; Layout.fillWidth: true; dim: true
                    text: qsTr("This server did not offer any tools.") }
                Label { visible: card.toolList.length === 0 && card.nTools === 0 && card.status !== "ready"; Layout.fillWidth: true; dim: true
                    text: card.status === "off" ? qsTr("Turn the server on to see its tools.") : qsTr("Tools show up once the server is connected.") }

                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Button { text: qsTr("Test"); iconName: "sync"; busy: card.status === "starting"; enabled: card.status !== "off"
                        reason: qsTr("Turn the server on first"); onClicked: root.op("test", { name: card.s.name }) }
                    Item { Layout.fillWidth: true }
                    Button { text: qsTr("Remove"); iconName: "delete"; variant: "danger"; onClicked: root.removeRequested(card.s.name) }
                }
            }
        }
    }

    ColumnLayout {
        visible: !scroll.visible
        anchors.centerIn: parent; anchors.verticalCenterOffset: -40
        width: Math.min(360, parent.width - 48)
        spacing: 4
        EmptyState {
            Layout.fillWidth: true
            icon: "extension"; title: qsTr("No MCP servers yet")
            help: qsTr("MCP servers give Nimbus new tools, like GitHub, your files or a database.")
            actionText: qsTr("Add a server"); onAction: root.addRequested()
        }
        Button { text: qsTr("Import from Claude"); iconName: "download"; variant: "subtle"; Layout.alignment: Qt.AlignHCenter
            onClicked: root.op("import", {}) }
    }
}
