import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Add an MCP server: local program (stdio) or web address (http). Emits submit(payload) -> mcp("add", payload).
ColumnLayout {
    id: root
    property var existingNames: []
    property string error: ""
    property bool busy: false
    property string transport: "stdio"
    signal submit(var payload)
    signal cancel()
    spacing: 16

    readonly property string nameTrim: name.text.trim().toLowerCase()
    readonly property string nameError: nameTrim === "" ? "" : !/^[a-z0-9][a-z0-9_-]*$/.test(nameTrim) ? qsTr("Use letters, numbers, dash or underscore.")
        : existingNames.indexOf(nameTrim) >= 0 ? qsTr("A server with this name already exists.") : ""
    readonly property bool valid: nameTrim !== "" && nameError === "" && (transport === "stdio" ? command.text.trim() !== "" : /^https?:\/\/\S+$/.test(url.text.trim()))
    function payload() {
        var o = { name: nameTrim, transport: transport, type: transport }
        if (transport === "stdio") {
            o.command = command.text.trim()
            o.args = args.text.trim() === "" ? [] : args.text.trim().split(/\s+/)
            var env = {}; env2.pairs().forEach(function (p) { env[p.name] = p.value }); o.env = env
        } else {
            o.url = url.text.trim()
            var h = {}; headers.pairs().forEach(function (p) { h[p.name] = p.value }); o.headers = h
        }
        return o
    }
    function focusFirst() { name.forceActiveFocus() }
    function send() { if (valid && !busy) submit(payload()) }

    Banner { visible: root.error !== ""; Layout.fillWidth: true; severity: "danger"; title: qsTr("Could not add this server"); text: root.error }

    ColumnLayout {
        Layout.fillWidth: true; spacing: 6
        Label { text: qsTr("How does it run?"); role: "bodyStrong" }
        ChipGroup {
            Layout.fillWidth: true
            label: qsTr("Transport")
            options: [{ id: "stdio", label: qsTr("Program on this PC"), icon: "terminal" }, { id: "http", label: qsTr("Web address"), icon: "language" }]
            current: root.transport
            onChanged: root.transport = current
        }
        Label { Layout.fillWidth: true; role: "caption"; dim: true
            text: root.transport === "stdio" ? qsTr("Nimbus starts the program and talks to it directly. Most MCP servers work this way.")
                                              : qsTr("Nimbus connects to a server that is already running somewhere.") }
    }

    TextField { id: name; Layout.fillWidth: true; label: qsTr("Name"); placeholder: "github"
        help: qsTr("Short name Nimbus uses for its tools."); error: root.nameError; onAccepted: root.send() }

    ColumnLayout {
        visible: root.transport === "stdio"
        Layout.fillWidth: true; spacing: 16
        TextField { id: command; Layout.fillWidth: true; label: qsTr("Command"); placeholder: "npx"; onAccepted: root.send() }
        TextField { id: args; Layout.fillWidth: true; label: qsTr("Arguments"); placeholder: "-y @modelcontextprotocol/server-github"
            help: qsTr("Separated by spaces."); onAccepted: root.send() }
        PairEditor { id: env2; Layout.fillWidth: true; title: qsTr("Environment variables"); nameLabel: qsTr("Variable"); addText: qsTr("Add variable")
            namePlaceholder: "GITHUB_TOKEN"; help: qsTr("Values are write-only. Nimbus keeps them privately and never shows them again.") }
    }
    ColumnLayout {
        visible: root.transport === "http"
        Layout.fillWidth: true; spacing: 16
        TextField { id: url; Layout.fillWidth: true; label: qsTr("Address"); placeholder: "https://example.com/mcp"
            error: url.text.trim() !== "" && !/^https?:\/\/\S+$/.test(url.text.trim()) ? qsTr("Start with http:// or https://") : ""; onAccepted: root.send() }
        PairEditor { id: headers; Layout.fillWidth: true; title: qsTr("Headers"); nameLabel: qsTr("Header"); addText: qsTr("Add header")
            namePlaceholder: "Authorization"; help: qsTr("For keys and tokens. Values are write-only.") }
    }

    RowLayout {
        Layout.fillWidth: true; spacing: 8
        Item { Layout.fillWidth: true }
        Button { text: qsTr("Cancel"); onClicked: root.cancel() }
        Button { text: qsTr("Add and test"); variant: "primary"; busy: root.busy; enabled: root.valid && !root.busy
            reason: qsTr("Fill in the name and the command or address first"); onClicked: root.send() }
    }
}
